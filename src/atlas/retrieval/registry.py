"""The retrievers that can be asked for by name."""

from collections.abc import Callable
from dataclasses import dataclass, field

import psycopg

from atlas.embedding.base import Embedder
from atlas.retrieval.base import Retriever
from atlas.retrieval.bm25 import BM25Retriever
from atlas.retrieval.documents import Document, load_documents
from atlas.retrieval.grep import GrepRetriever
from atlas.retrieval.hybrid import HybridRetriever
from atlas.retrieval.keyword import KeywordRetriever
from atlas.retrieval.vector import VectorRetriever


@dataclass
class Context:
    """What a retriever may need to be built. Loaded only when asked for."""

    conn: psycopg.Connection
    repo_id: int
    embedder_factory: Callable[[], Embedder]
    _documents: list[Document] | None = field(default=None, repr=False)
    _embedder: Embedder | None = field(default=None, repr=False)

    @property
    def documents(self) -> list[Document]:
        if self._documents is None:
            self._documents = load_documents(self.conn, self.repo_id)
        return self._documents

    @property
    def embedder(self) -> Embedder:
        if self._embedder is None:
            self._embedder = self.embedder_factory()
        return self._embedder


def _keyword(c: Context, name: str, **options) -> Retriever:
    return KeywordRetriever(c.conn, c.repo_id, name=name, **options)


def _vector(c: Context, name: str, **options) -> Retriever:
    return VectorRetriever(c.conn, c.repo_id, c.embedder, name=name, **options)


def _hybrid(c: Context, name: str, **options) -> Retriever:
    legs = [_keyword(c, "keyword", **options), _vector(c, "vector", **options)]
    return HybridRetriever(legs, name=name)


# the -all variants treat test code like any other code. the plain names give
# matches in tests half weight, which is what you want when asking where
# something is implemented
RETRIEVERS: dict[str, Callable[[Context], Retriever]] = {
    "grep": lambda c: GrepRetriever(c.documents),
    "bm25": lambda c: BM25Retriever(c.documents),
    "keyword-all": lambda c: _keyword(c, "keyword-all", test_weight=1.0),
    "keyword": lambda c: _keyword(c, "keyword"),
    "vector-all": lambda c: _vector(c, "vector-all", test_weight=1.0),
    "vector": lambda c: _vector(c, "vector"),
    "hybrid-all": lambda c: _hybrid(c, "hybrid-all", test_weight=1.0),
    "hybrid": lambda c: _hybrid(c, "hybrid"),
}

NEEDS_EMBEDDINGS = {"vector-all", "vector", "hybrid-all", "hybrid"}


def build(name: str, context: Context) -> Retriever:
    try:
        factory = RETRIEVERS[name]
    except KeyError:
        known = ", ".join(sorted(RETRIEVERS))
        raise ValueError(f"unknown retriever {name!r}, choose from: {known}") from None
    return factory(context)
