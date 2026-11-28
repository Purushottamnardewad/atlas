"""Baseline: Okapi BM25 over the raw text of each symbol.

Plain word tokens and nothing else: no splitting of identifiers, no file path
or qualified name mixed in. Those are things the real retriever adds later,
and this is what they get compared against.
"""

import heapq
import math
from collections import Counter, defaultdict
from collections.abc import Callable

from atlas.retrieval.base import Hit
from atlas.retrieval.documents import Document
from atlas.retrieval.text import query_terms, words


class BM25Retriever:
    name = "bm25"

    def __init__(
        self,
        documents: list[Document],
        tokenize: Callable[[str], list[str]] = words,
        query_tokenize: Callable[[str], list[str]] = query_terms,
        k1: float = 1.2,
        b: float = 0.75,
    ) -> None:
        self._ids = [d.symbol_id for d in documents]
        self._query_tokenize = query_tokenize
        self._k1 = k1
        self._b = b
        self._lengths: list[int] = []
        # term -> [(document index, how often it occurs there)]
        self._postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for index, document in enumerate(documents):
            tokens = tokenize(document.text)
            self._lengths.append(len(tokens))
            for term, frequency in Counter(tokens).items():
                self._postings[term].append((index, frequency))
        total = len(documents)
        self._average = sum(self._lengths) / total if total else 0.0
        self._idf = {
            # the +1 inside the log keeps very common terms from going negative
            term: math.log(1 + (total - len(postings) + 0.5) / (len(postings) + 0.5))
            for term, postings in self._postings.items()
        }

    def search(self, query: str, k: int) -> list[Hit]:
        scores: dict[int, float] = defaultdict(float)
        k1, b, average = self._k1, self._b, self._average
        for term in self._query_tokenize(query):
            postings = self._postings.get(term)
            if not postings:
                continue
            idf = self._idf[term]
            for index, frequency in postings:
                norm = k1 * (1 - b + b * self._lengths[index] / average)
                scores[index] += idf * frequency * (k1 + 1) / (frequency + norm)
        # lower index wins ties so results don't depend on dict ordering
        top = heapq.nlargest(k, scores.items(), key=lambda item: (item[1], -item[0]))
        return [Hit(self._ids[index], score) for index, score in top]
