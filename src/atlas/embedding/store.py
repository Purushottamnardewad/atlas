"""Getting vectors for a repo's chunks into Postgres."""

import hashlib
from collections.abc import Callable

import psycopg
from psycopg import sql

from atlas.embedding.base import Embedder

# chunks sent to the embedder per round. each round is committed, so stopping
# halfway loses at most this many
ROUND = 512


def embedding_text(path: str, kind: str, qualified_name: str, text: str) -> str:
    """What gets embedded for a chunk: where it is and what it is, then the code."""
    return f"{path}\n{kind} {qualified_name}\n\n{text}"


def content_hash(path: str, kind: str, qualified_name: str, text: str) -> str:
    """Identifies what was embedded. Same hash, same vector, whatever the chunk id."""
    return hashlib.md5(embedding_text(path, kind, qualified_name, text).encode()).hexdigest()


def vector_literal(vector: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


def dimensions_of(conn: psycopg.Connection, repo_id: int, model: str) -> int | None:
    row = conn.execute(
        "select vector_dims(embedding) from embeddings where repo_id = %s and model = %s limit 1",
        (repo_id, model),
    ).fetchone()
    return row[0] if row else None


def pending(conn: psycopg.Connection, repo_id: int, model: str) -> int:
    return conn.execute(
        """
        select count(*) from chunks c
        where c.repo_id = %s
          and not exists (select 1 from embeddings e where e.chunk_id = c.id and e.model = %s)
        """,
        (repo_id, model),
    ).fetchone()[0]


def embed_repo(
    conn: psycopg.Connection,
    repo_id: int,
    embedder: Embedder,
    progress: Callable[[int, int], None] | None = None,
) -> int:
    """Embed every chunk that has no vector from this embedder yet."""
    rows = conn.execute(
        """
        select c.id, f.path, s.kind, s.qualified_name, c.text
        from chunks c
        join symbols s on s.id = c.symbol_id
        join files f on f.id = c.file_id
        where c.repo_id = %s
          and not exists (select 1 from embeddings e where e.chunk_id = c.id and e.model = %s)
        -- similar lengths together: a batch is padded to its longest text, so
        -- one long chunk among short ones makes the whole batch slow
        order by length(c.text), c.id
        """,
        (repo_id, embedder.name),
    ).fetchall()

    done = 0
    for start in range(0, len(rows), ROUND):
        batch = rows[start : start + ROUND]
        vectors = embedder.embed_documents([embedding_text(*row[1:]) for row in batch])
        with (
            conn.cursor() as cur,
            cur.copy("copy embeddings (chunk_id, repo_id, model, embedding) from stdin") as copy,
        ):
            for (chunk_id, *_), vector in zip(batch, vectors, strict=True):
                copy.write_row((chunk_id, repo_id, embedder.name, vector_literal(vector)))
        done += len(batch)
        if progress:
            progress(done, len(rows))

    ensure_index(conn, repo_id, embedder.name)
    return done


def index_name(model: str, dimensions: int) -> str:
    return f"embeddings_{hashlib.sha1(model.encode()).hexdigest()[:10]}_{dimensions}"


def ensure_index(conn: psycopg.Connection, repo_id: int, model: str) -> None:
    """An approximate-nearest-neighbour index for one model's vectors.

    The column has no fixed size, so the index is on the column cast to this
    model's size and only covers this model's rows.
    """
    dimensions = dimensions_of(conn, repo_id, model)
    if dimensions is None:
        return
    conn.execute(
        sql.SQL(
            "create index if not exists {name} on embeddings"
            " using hnsw ((embedding::vector({dimensions})) vector_cosine_ops)"
            " where model = {model}"
        ).format(
            name=sql.Identifier(index_name(model, dimensions)),
            dimensions=sql.Literal(dimensions),
            model=sql.Literal(model),
        )
    )
