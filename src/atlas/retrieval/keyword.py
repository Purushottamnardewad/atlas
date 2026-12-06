"""Keyword search: BM25 computed in Postgres over the chunk_terms table.

Postgres' own full-text ranking (ts_rank) has no notion of how rare a word
is, which is most of what makes BM25 work on questions written in plain
English. So the inverted index is an ordinary table and the scoring is an
ordinary query. A term's document frequency is the number of posting rows the
query reads for it anyway, so there are no statistics to keep up to date.

A symbol split over several chunks is scored by its best chunk.
"""

import psycopg

from atlas.retrieval.base import Hit
from atlas.retrieval.text import code_query_terms

# how much a match in test code counts next to one in the code under test.
# see docs/evaluation.md: on a benchmark whose answers are never tests this is pure gain,
# so it is reported as a separate step
TEST_WEIGHT = 0.5

_QUERY = """
with stats as (
    select count(*)::float8 as n, avg(token_count)::float8 as average
    from chunks
    where repo_id = %(repo)s
),
postings as (
    select chunk_id, tf, count(*) over (partition by term) as df
    from chunk_terms
    where repo_id = %(repo)s and term = any(%(terms)s)
),
scored as (
    select c.symbol_id,
           sum(
               ln(1 + (s.n - p.df + 0.5) / (p.df + 0.5))
               * p.tf * (%(k1)s + 1)
               / (p.tf + %(k1)s * (1 - %(b)s + %(b)s * c.token_count / s.average))
           ) * (case when c.is_test then %(test_weight)s else 1 end) as score
    from postings p
    join chunks c on c.id = p.chunk_id
    cross join stats s
    group by c.id
)
select symbol_id, max(score) as score
from scored
group by symbol_id
order by score desc, symbol_id
limit %(k)s
"""


class KeywordRetriever:
    def __init__(
        self,
        conn: psycopg.Connection,
        repo_id: int,
        test_weight: float = TEST_WEIGHT,
        k1: float = 1.2,
        b: float = 0.75,
        name: str = "keyword",
    ) -> None:
        self.name = name
        self._conn = conn
        self._params = {"repo": repo_id, "test_weight": test_weight, "k1": k1, "b": b}

    def search(self, query: str, k: int) -> list[Hit]:
        terms = code_query_terms(query)
        if not terms:
            return []
        rows = self._conn.execute(_QUERY, {**self._params, "terms": terms, "k": k})
        return [Hit(symbol_id, score) for symbol_id, score in rows]
