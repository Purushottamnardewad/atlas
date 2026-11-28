"""Baseline: what you get from grepping for the words in the question.

For every keyword, find the symbols whose text contains it (case-insensitive
substring, like `grep -i`). Symbols containing more of the keywords come
first, ties go to the one where they occur more often.

No weighting of rare words over common ones, on purpose. That is the gap the
BM25 baseline is there to show.
"""

import heapq

from atlas.retrieval.base import Hit
from atlas.retrieval.documents import Document
from atlas.retrieval.text import query_terms


class GrepRetriever:
    name = "grep"

    def __init__(self, documents: list[Document]) -> None:
        self._ids = [d.symbol_id for d in documents]
        self._texts = [d.text.lower() for d in documents]

    def search(self, query: str, k: int) -> list[Hit]:
        terms = query_terms(query)
        if not terms:
            return []
        scored = []
        for index, text in enumerate(self._texts):
            counts = [text.count(term) for term in terms if term in text]
            if counts:
                # distinct keywords first, occurrences only break ties (they
                # are squashed below 1 so they can never outweigh a keyword)
                occurrences = sum(counts)
                scored.append((len(counts) + occurrences / (occurrences + 1), -index))
        top = heapq.nlargest(k, scored)
        return [Hit(self._ids[-index], score) for score, index in top]
