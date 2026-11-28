"""Combine rankings with reciprocal rank fusion.

Keyword and vector scores are on different scales and neither is calibrated,
so they are not added. Each ranking instead gives a symbol 1 / (k + rank), and
the sums decide. A symbol both rankings like beats one that only one of them
puts first.
"""

from collections import defaultdict

from atlas.retrieval.base import Hit, Retriever

# from the original RRF paper. large enough that rank 1 and rank 2 are nearly
# equal, which stops a single ranking from dominating
RRF_K = 60

# how far down each ranking to look
DEPTH = 200


class HybridRetriever:
    def __init__(
        self, legs: list[Retriever], rrf_k: int = RRF_K, depth: int = DEPTH, name: str = "hybrid"
    ) -> None:
        self.name = name
        self._legs = legs
        self._rrf_k = rrf_k
        self._depth = depth

    def search(self, query: str, k: int) -> list[Hit]:
        scores: dict[int, float] = defaultdict(float)
        for leg in self._legs:
            for rank, hit in enumerate(leg.search(query, max(k, self._depth)), start=1):
                scores[hit.symbol_id] += 1.0 / (self._rrf_k + rank)
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [Hit(symbol_id, score) for symbol_id, score in ranked[:k]]
