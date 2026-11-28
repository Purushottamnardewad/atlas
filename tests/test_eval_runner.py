import pytest

from atlas.eval import benchmark as bench
from atlas.eval.benchmark import GoldSymbol
from atlas.eval.runner import Located, Run, load_symbols, run_benchmark, score_question
from atlas.indexing import index_repo
from atlas.retrieval.base import Hit
from support import commit_all, write_repo
from test_benchmark import write_benchmark


def gold(symbol_id: int, path: str, lines=(1, 2), kind="function") -> GoldSymbol:
    return GoldSymbol(symbol_id, f"m.s{symbol_id}", kind, path, *lines)


def hit(symbol_id: int, path: str, lines=(50, 51)) -> Located:
    return Located(symbol_id, f"m.s{symbol_id}", path, *lines)


def test_other_symbols_in_the_right_file_only_count_at_file_level():
    ranked = [hit(10, "a.py"), hit(11, "a.py"), hit(7, "a.py", (1, 2))]

    symbol_ranks, file_ranks = score_question([gold(7, "a.py")], ranked)

    assert symbol_ranks == [3]
    assert file_ranks == [1]


def test_function_defined_inside_a_gold_function_counts():
    decorator = gold(1, "a.py", (10, 40), kind="function")
    inner = hit(2, "a.py", (20, 30))
    deeper = hit(3, "a.py", (22, 25))

    assert score_question([decorator], [hit(9, "a.py", (60, 70)), inner]) == ([2], [1])
    assert score_question([decorator], [deeper]) == ([1], [1])
    # same lines in another file is a different function
    assert score_question([decorator], [hit(2, "b.py", (20, 30))]) == ([None], [None])


def test_method_of_a_gold_class_does_not_count():
    whole_class = gold(1, "a.py", (10, 400), kind="class")
    method = hit(2, "a.py", (20, 30))

    assert score_question([whole_class], [method]) == ([None], [1])
    assert score_question([whole_class], [hit(1, "a.py", (10, 400))]) == ([1], [1])


def test_enclosing_function_does_not_count_for_a_nested_gold():
    nested = gold(2, "a.py", (20, 30), kind="function")
    outer = hit(1, "a.py", (10, 40))

    assert score_question([nested], [outer]) == ([None], [1])


def test_file_rank_counts_distinct_files():
    ranked = [
        hit(1, "a.py"),
        hit(2, "a.py"),
        hit(3, "b.py"),
        hit(4, "a.py"),
        hit(5, "c.py"),
        hit(6, "c.py", (1, 2)),
    ]

    symbol_ranks, file_ranks = score_question([gold(6, "c.py")], ranked)

    assert symbol_ranks == [6]
    assert file_ranks == [3]


def test_several_gold_answers_are_tracked_separately():
    ranked = [hit(1, "a.py"), hit(2, "b.py", (1, 2)), hit(3, "a.py", (1, 2))]

    symbol_ranks, file_ranks = score_question(
        [gold(3, "a.py"), gold(9, "z.py"), gold(2, "b.py")], ranked
    )

    assert symbol_ranks == [3, None, 2]
    # one entry per gold file, in sorted order: a.py, b.py, z.py
    assert file_ranks == [1, 2, None]


def test_nothing_retrieved():
    assert score_question([gold(1, "a.py")], []) == ([None], [None])


class Fixed:
    """A retriever that returns the same symbols for every question."""

    name = "fixed"

    def __init__(self, symbol_ids: list[int]) -> None:
        self.symbol_ids = symbol_ids

    def search(self, query: str, k: int) -> list[Hit]:
        return [Hit(s, 1.0) for s in self.symbol_ids[:k]]


CURATED = """
    [[question]]
    id = "charge"
    question = "Where is the card charged?"
    gold = ["shop.charge"]

    [[question]]
    id = "refund"
    question = "Where is money given back?"
    gold = ["shop.refund"]
"""


@pytest.mark.db
def test_run_scores_and_round_trips(db, tmp_path):
    root = write_repo(
        tmp_path / "shop",
        {"shop.py": "def charge():\n    pass\n\ndef refund():\n    pass\n", "other.py": "x = 1\n"},
    )
    commit = commit_all(root, "first")
    index_repo(db, root)
    loaded = bench.load_benchmark(write_benchmark(tmp_path / "bench", commit, CURATED))
    repo_id = bench.find_repo(db, loaded)
    golds, problems = bench.resolve_gold(db, repo_id, loaded)
    assert problems == []
    symbols = load_symbols(db, repo_id)
    by_name = {located.name: symbol_id for symbol_id, located in symbols.items()}

    retriever = Fixed([by_name["other"], by_name["shop.charge"], by_name["shop"]])
    run = run_benchmark(loaded, golds, retriever, symbols)

    ranks = {r.id: (r.symbol_ranks, r.file_ranks) for r in run.results}
    assert ranks == {"charge": ([2], [2]), "refund": ([None], [2])}
    assert run.results[0].top == ["other", "shop.charge", "shop"]
    assert run.summary("symbol")["hit@5"].mean == 0.5
    assert run.summary("file")["hit@5"].mean == 1.0
    assert run.summary("symbol", track="commits")["hit@5"].mean == 0.0
    # every question is in exactly one split
    assert {r.split for r in run.results} <= {"dev", "test"}
    assert len(run.select(split="dev")) + len(run.select(split="test")) == 2

    path = tmp_path / "out" / "fixed.json"
    run.save(path)
    again = Run.load(path)
    assert again.retriever == "fixed"
    assert [(r.id, r.symbol_ranks) for r in again.results] == [
        (r.id, r.symbol_ranks) for r in run.results
    ]
