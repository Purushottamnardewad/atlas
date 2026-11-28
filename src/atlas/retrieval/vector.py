"""Vector search over chunk embeddings with pgvector."""

import psycopg
from psycopg import sql

from atlas.embedding.base import Embedder, EmbedderError
from atlas.embedding.store import dimensions_of, vector_literal
from atlas.retrieval.base import Hit
from atlas.retrieval.keyword import TEST_WEIGHT

# chunks fetched per symbol wanted. several chunks can belong to one symbol,
# and test chunks get pushed down after the fetch
_OVERFETCH = 4

_QUERY = """
select c.symbol_id, c.is_test, 1 - nearest.distance as similarity
from (
    select chunk_id, embedding::vector({dimensions}) <=> %(query)s::vector({dimensions}) as distance
    from embeddings
    where model = %(model)s and repo_id = %(repo)s
    order by embedding::vector({dimensions}) <=> %(query)s::vector({dimensions})
    limit %(limit)s
) nearest
join chunks c on c.id = nearest.chunk_id
"""


class VectorRetriever:
    def __init__(
        self,
        conn: psycopg.Connection,
        repo_id: int,
        embedder: Embedder,
        test_weight: float = TEST_WEIGHT,
        exact: bool = False,
        name: str = "vector",
    ) -> None:
        self.name = name
        self._conn = conn
        self._repo_id = repo_id
        self._embedder = embedder
        self._test_weight = test_weight
        self._exact = exact
        dimensions = dimensions_of(conn, repo_id, embedder.name)
        if dimensions is None:
            raise EmbedderError(
                f"this repo has no embeddings from {embedder.name}, run `atlas embed` first"
            )
        self._query = sql.SQL(_QUERY).format(dimensions=sql.Literal(dimensions))

    def search(self, query: str, k: int) -> list[Hit]:
        limit = k * _OVERFETCH
        params = {
            "query": vector_literal(self._embedder.embed_query(query)),
            "model": self._embedder.name,
            "repo": self._repo_id,
            "limit": limit,
        }
        with self._conn.transaction():
            if self._exact:
                self._conn.execute("set local enable_indexscan = off")
                self._conn.execute("set local enable_bitmapscan = off")
            else:
                # the index returns ef_search candidates at most, and has to keep
                # going when rows of another repo or model get filtered out
                self._conn.execute(
                    sql.SQL("set local hnsw.ef_search = {}").format(
                        sql.Literal(min(max(limit, 40), 1000))
                    )
                )
                self._conn.execute("set local hnsw.iterative_scan = relaxed_order")
            rows = self._conn.execute(self._query, params).fetchall()

        best: dict[int, float] = {}
        for symbol_id, is_test, similarity in rows:
            score = max(similarity, 0.0) * (self._test_weight if is_test else 1.0)
            if score > best.get(symbol_id, -1.0):
                best[symbol_id] = score
        ranked = sorted(best.items(), key=lambda item: (-item[1], item[0]))
        return [Hit(symbol_id, score) for symbol_id, score in ranked[:k]]
