"""Retrieval metrics.

Everything is computed from one thing per question: for each gold answer, the
rank at which it was first found (None if it wasn't).

  hit@k     the question counts as answered if any gold answer is in the top k
  recall@k  share of the gold answers in the top k (same as hit@k when a
            question has one gold answer)
  mrr       1 / rank of the first gold answer, 0 if it is below the cutoff

Each is averaged over questions. With under a hundred questions per track the
averages are noisy, so they come with a bootstrap confidence interval.
"""

import random
from collections.abc import Sequence
from dataclasses import dataclass

KS = (1, 5, 10)
MRR_CUTOFF = 10

Ranks = Sequence[int | None]


def first_rank(ranks: Ranks) -> int | None:
    found = [r for r in ranks if r is not None]
    return min(found) if found else None


def hit_at(ranks: Ranks, k: int) -> float:
    first = first_rank(ranks)
    return 1.0 if first is not None and first <= k else 0.0


def recall_at(ranks: Ranks, k: int) -> float:
    if not ranks:
        return 0.0
    return sum(1 for r in ranks if r is not None and r <= k) / len(ranks)


def reciprocal_rank(ranks: Ranks, cutoff: int = MRR_CUTOFF) -> float:
    first = first_rank(ranks)
    return 1.0 / first if first is not None and first <= cutoff else 0.0


@dataclass(slots=True, frozen=True)
class Estimate:
    mean: float
    low: float
    high: float


def bootstrap(values: Sequence[float], resamples: int = 2000, seed: int = 0) -> Estimate:
    """Mean with a 95% percentile bootstrap interval over questions."""
    n = len(values)
    if n == 0:
        return Estimate(0.0, 0.0, 0.0)
    mean = sum(values) / n
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(resamples))
    return Estimate(mean, means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1])


def paired_difference(
    a: Sequence[float], b: Sequence[float], resamples: int = 2000, seed: int = 0
) -> Estimate:
    """How much better b is than a on the same questions.

    Resamples questions, not scores, so each draw compares the two systems on
    an identical set. If the interval excludes zero the difference is unlikely
    to be down to which questions happened to be in the benchmark.
    """
    if len(a) != len(b):
        raise ValueError("both systems must be scored on the same questions")
    return bootstrap([y - x for x, y in zip(a, b, strict=True)], resamples, seed)


def summarize(all_ranks: Sequence[Ranks]) -> dict[str, Estimate]:
    """Metric name -> estimate, for one retriever at one granularity."""
    summary = {}
    for k in KS:
        summary[f"hit@{k}"] = bootstrap([hit_at(r, k) for r in all_ranks])
    summary[f"recall@{KS[-1]}"] = bootstrap([recall_at(r, KS[-1]) for r in all_ranks])
    summary["mrr"] = bootstrap([reciprocal_rank(r) for r in all_ranks])
    return summary
