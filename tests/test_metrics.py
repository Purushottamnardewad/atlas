import pytest

from atlas.eval import metrics


def test_first_rank_ignores_gold_answers_that_were_not_found():
    assert metrics.first_rank([None, 7, 3]) == 3
    assert metrics.first_rank([None, None]) is None
    assert metrics.first_rank([]) is None


def test_hit_at_needs_only_one_gold_answer():
    ranks = [None, 4]

    assert metrics.hit_at(ranks, 5) == 1.0
    assert metrics.hit_at(ranks, 3) == 0.0
    assert metrics.hit_at([None], 10) == 0.0


def test_recall_at_counts_every_gold_answer():
    ranks = [2, 8, None, 30]

    assert metrics.recall_at(ranks, 1) == 0.0
    assert metrics.recall_at(ranks, 5) == 0.25
    assert metrics.recall_at(ranks, 10) == 0.5
    assert metrics.recall_at([], 10) == 0.0


def test_reciprocal_rank_is_zero_past_the_cutoff():
    assert metrics.reciprocal_rank([4, 2]) == 0.5
    assert metrics.reciprocal_rank([10]) == 0.1
    assert metrics.reciprocal_rank([11]) == 0.0
    assert metrics.reciprocal_rank([None]) == 0.0


def test_bootstrap_interval_brackets_the_mean_and_is_repeatable():
    values = [1.0] * 30 + [0.0] * 70

    first = metrics.bootstrap(values)
    second = metrics.bootstrap(values)

    assert first == second
    assert first.mean == pytest.approx(0.3)
    assert first.low < first.mean < first.high
    # thirty out of a hundred: the interval should be about nine points either way
    assert 0.18 < first.low < 0.26
    assert 0.34 < first.high < 0.42


def test_bootstrap_of_identical_values_has_no_width():
    estimate = metrics.bootstrap([1.0] * 20)

    assert (estimate.mean, estimate.low, estimate.high) == (1.0, 1.0, 1.0)


def test_bootstrap_of_nothing():
    assert metrics.bootstrap([]) == metrics.Estimate(0.0, 0.0, 0.0)


def test_paired_difference_sees_a_consistent_small_gain():
    # b beats a on 20 questions and never loses. unpaired intervals would overlap
    a = [1.0] * 40 + [0.0] * 60
    b = [1.0] * 60 + [0.0] * 40

    diff = metrics.paired_difference(a, b)

    assert diff.mean == pytest.approx(0.2)
    assert diff.low > 0


def test_paired_difference_needs_the_same_questions():
    with pytest.raises(ValueError):
        metrics.paired_difference([1.0], [1.0, 0.0])


def test_summarize():
    summary = metrics.summarize([[1], [3], [None], [12, 6]])

    assert summary["hit@1"].mean == 0.25
    assert summary["hit@5"].mean == 0.5
    assert summary["hit@10"].mean == 0.75
    assert summary["recall@10"].mean == pytest.approx((1 + 1 + 0 + 0.5) / 4)
    assert summary["mrr"].mean == pytest.approx((1 + 1 / 3 + 0 + 1 / 6) / 4)
