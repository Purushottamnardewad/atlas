from collections.abc import Callable

from atlas.retrieval.base import Retriever
from atlas.retrieval.bm25 import BM25Retriever
from atlas.retrieval.documents import Document
from atlas.retrieval.grep import GrepRetriever

RETRIEVERS: dict[str, Callable[[list[Document]], Retriever]] = {
    "grep": GrepRetriever,
    "bm25": BM25Retriever,
}


def build(name: str, documents: list[Document]) -> Retriever:
    try:
        return RETRIEVERS[name](documents)
    except KeyError:
        known = ", ".join(sorted(RETRIEVERS))
        raise ValueError(f"unknown retriever {name!r}, choose from: {known}") from None
