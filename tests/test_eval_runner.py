import pytest

from atlas.eval import benchmark as bench
from atlas.eval.benchmark import GoldSymbol
from atlas.eval.runner import Run, load_symbols, run_benchmark, score_question
from atlas.indexing import index_repo
from atlas.retrieval.base import Hit
from support import commit_all, write_repo
from test_benchmark import write_benchmark


def gold(symbol_id: int, path: str) -> GoldSymbol:
    return GoldSymbol(symbol_id, f"m.s{symbol_id}", "function", path, 1, 2)


def test_only_the_gold_symbol_itself_counts():
    ranked = [(10, "a.py"), (11, "a.py"), (7, "a.py")]

    symbol_ranks, file_ranks = score_question([gold(7, "a.py")], ranked)

    # 10 and 11 are in the right file, which is a file-level hit and nothing more
    assert symbol_ranks == [3]
    assert file_ranks == [1]


def test_file_rank_counts_distinct_files():
    ranked = [(1, "a.py"), (2, "a.py"), (3, "b.py"), (4, "a.py"), (5, "c.py"), (6, "c.py")]

    symbol_ranks, file_ranks = score_question([gold(6, "c.py")], ranked)

    assert symbol_ranks == [6]
    assert file_ranks == [3]


def test_several_gold_answers_are_tracked_separately():
    ranked = [(1, "a.py"), (2, "b.py"), (3, "a.py")]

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
    by_name = {name: symbol_id for symbol_id, (name, _) in symbols.items()}

    retriever = Fixed([by_name["other"], by_name["shop.charge"], by_name["shop"]])
    run = run_benchmark(loaded, golds, retriever, symbols)

    ranks = {r.id: (r.symbol_ranks, r.file_ranks) for r in run.results}
    assert ranks == {"charge": ([2], [2]), "refund": ([None], [2])}
    assert run.results[0].top == ["other", "shop.charge", "shop"]
    assert run.summary("symbol")["hit@5"].mean == 0.5
    assert run.summary("file")["hit@5"].mean == 1.0
    assert run.summary("symbol", track="commits")["hit@5"].mean == 0.0

    path = tmp_path / "out" / "fixed.json"
    run.save(path)
    again = Run.load(path)
    assert again.retriever == "fixed"
    assert [(r.id, r.symbol_ranks) for r in again.results] == [
        (r.id, r.symbol_ranks) for r in run.results
    ]
