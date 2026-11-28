import json
from pathlib import Path
from textwrap import dedent

import pytest

from atlas.eval import benchmark as bench
from atlas.eval.benchmark import Question
from atlas.indexing import index_repo
from support import commit_all, write_repo

SHIPPED = Path(__file__).resolve().parent.parent / "benchmarks" / "django-5.1"


def write_benchmark(directory: Path, commit: str, curated: str = "", mined: list | None = None):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "benchmark.toml").write_text(
        dedent(
            f"""
            name = "tiny"
            repo = "https://example.com/tiny"
            commit = "{commit}"

            [[track]]
            name = "curated"
            file = "curated.toml"
            description = "by hand"

            [[track]]
            name = "commits"
            file = "commits.jsonl"
            """
        )
    )
    (directory / "curated.toml").write_text(dedent(curated))
    (directory / "commits.jsonl").write_text("".join(json.dumps(q) + "\n" for q in mined or []))
    return directory


CURATED = """
    [[question]]
    id = "charge"
    area = "billing"
    question = "Where is the card charged?"
    gold = ["shop.charge"]
"""


def test_loads_both_kinds_of_track(tmp_path):
    mined = [{"id": "commit-abc", "question": "Stopped double refunds.", "gold": ["shop.refund"]}]
    directory = write_benchmark(tmp_path, "c0ffee", CURATED, mined)

    loaded = bench.load_benchmark(directory)

    assert (loaded.name, loaded.commit) == ("tiny", "c0ffee")
    assert [t.name for t in loaded.tracks] == ["curated", "commits"]
    assert [(q.id, q.track, q.area) for q in loaded.questions] == [
        ("charge", "curated", "billing"),
        ("commit-abc", "commits", None),
    ]
    assert [q.id for q in loaded.in_track("commits")] == ["commit-abc"]
    assert len(loaded.in_track(None)) == 2


def test_missing_manifest(tmp_path):
    with pytest.raises(bench.BenchmarkError, match="no benchmark.toml"):
        bench.load_benchmark(tmp_path)


def test_duplicate_ids_are_refused(tmp_path):
    mined = [{"id": "charge", "question": "Same id again.", "gold": ["shop.refund"]}]
    directory = write_benchmark(tmp_path, "c0ffee", CURATED, mined)

    with pytest.raises(bench.BenchmarkError, match="'charge' is used twice"):
        bench.load_benchmark(directory)


def test_question_without_gold_is_refused(tmp_path):
    mined = [{"id": "empty", "question": "Nothing to find.", "gold": []}]
    directory = write_benchmark(tmp_path, "c0ffee", CURATED, mined)

    with pytest.raises(bench.BenchmarkError, match="has no gold answer"):
        bench.load_benchmark(directory)


def test_unknown_field_is_refused(tmp_path):
    mined = [{"id": "x", "question": "?", "gold": ["a.b"], "golden": True}]
    directory = write_benchmark(tmp_path, "c0ffee", CURATED, mined)

    with pytest.raises(bench.BenchmarkError, match="bad question 'x'"):
        bench.load_benchmark(directory)


@pytest.mark.parametrize(
    ("identifier", "parts"),
    [
        ("parse_config", ["parse", "config"]),
        ("HttpRequest", ["http", "request"]),
        ("_get_response", ["get", "response"]),
        ("HTTPResponse", ["http", "response"]),
        ("__init__", ["init"]),
        ("sha256", ["sha", "256"]),
    ],
)
def test_name_parts(identifier, parts):
    assert bench.name_parts(identifier) == parts


def question(text: str, *gold: str) -> Question:
    return Question("q", "curated", text, list(gold))


def test_spelling_out_the_answer_is_a_leak():
    assert bench.leaked_names(question("What does get_or_create do?", "m.QuerySet.get_or_create"))
    assert bench.leaked_names(question("How does check_token work?", "m.Gen._check_token"))


def test_talking_about_the_same_thing_is_not_a_leak():
    assert not bench.leaked_names(
        question("How is the race handled when two processes create a row?", "m.Q.get_or_create")
    )
    # a one-word name is just a word
    assert not bench.leaked_names(question("Where is the user saved at login?", "auth.login"))


def test_split_is_stable_and_roughly_even():
    splits = [Question(f"q{i}", "curated", "?", ["a.b"]).split for i in range(400)]

    assert Question("url-resolve", "curated", "?", ["a.b"]).split == (
        Question("url-resolve", "commits", "something else", ["c.d"]).split
    )
    assert set(splits) == {"dev", "test"}
    assert 160 < splits.count("dev") < 240


def test_name_overlap_counts_inflected_forms():
    q = question("Where are sensitive settings blanked?", "debug.Filter.cleanse_setting")

    assert bench.name_overlap(q) == 0.5


def test_name_overlap():
    assert bench.name_overlap(question("Where are tags stripped?", "html.strip_tags")) == 1.0
    assert bench.name_overlap(question("Where is markup removed?", "html.strip_tags")) == 0.0
    assert bench.name_overlap(question("strip all tags", "html.strip_tags")) == 1.0


@pytest.mark.db
def test_gold_is_resolved_against_the_index(db, tmp_path):
    root = write_repo(tmp_path / "shop", {"shop.py": "def charge():\n    pass\n"})
    commit = commit_all(root, "first")
    index_repo(db, root)
    curated = (
        CURATED
        + """
        [[question]]
        id = "refund"
        question = "Where is money given back?"
        gold = ["shop.refund", "shop.charge"]
    """
    )
    loaded = bench.load_benchmark(write_benchmark(tmp_path / "bench", commit, curated))

    repo_id = bench.find_repo(db, loaded)
    gold, problems = bench.resolve_gold(db, repo_id, loaded)

    assert [g.qualified_name for g in gold["charge"]] == ["shop.charge"]
    assert (gold["charge"][0].path, gold["charge"][0].start_line) == ("shop.py", 1)
    # the one that exists is still usable, the missing one is reported
    assert [g.qualified_name for g in gold["refund"]] == ["shop.charge"]
    assert problems == ["refund: no symbol called shop.refund"]


@pytest.mark.db
def test_repo_at_another_commit_is_refused(db, tmp_path):
    root = write_repo(tmp_path / "shop", {"shop.py": "def charge():\n    pass\n"})
    commit_all(root, "first")
    index_repo(db, root)
    loaded = bench.load_benchmark(write_benchmark(tmp_path / "bench", "0" * 40, CURATED))

    with pytest.raises(bench.BenchmarkError, match="indexed at commit 0000000000"):
        bench.find_repo(db, loaded)


# -- the benchmark in this repo ------------------------------------------------


def test_shipped_benchmark_is_well_formed():
    loaded = bench.load_benchmark(SHIPPED)

    assert len(loaded.commit) == 40
    assert len(loaded.in_track("curated")) >= 80
    assert len(loaded.in_track("commits")) >= 100
    for q in loaded.questions:
        assert q.question.strip() and all("." in name for name in q.gold), q.id


def test_shipped_curated_questions_do_not_name_their_answers():
    loaded = bench.load_benchmark(SHIPPED)

    leaks = {q.id: bench.leaked_names(q) for q in loaded.in_track("curated")}

    assert {qid: names for qid, names in leaks.items() if names} == {}
