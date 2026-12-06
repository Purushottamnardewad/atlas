import json

import pytest
from typer.testing import CliRunner

from atlas import cli
from atlas.answer.claude import Generation
from atlas.answer.model import NO_MATCH, NOT_IN_EXCERPTS, Usage
from atlas.answer.pipeline import Answerer
from atlas.eval import answers as answer_eval
from atlas.eval import benchmark as bench
from atlas.eval import judge as judge_eval
from atlas.eval.answers import AnswerRun, Record
from atlas.indexing import index_repo
from support import commit_all, write_repo
from test_answer import GOOD, PRICING, SHOP, Fixed, claim, draft
from test_benchmark import write_benchmark

runner = CliRunner()

QUESTIONS = """
    [[question]]
    id = "tax"
    question = "Where is the tax on an amount worked out?"
    gold = ["shop.pricing.tax"]

    [[question]]
    id = "money"
    question = "What holds an amount in cents?"
    gold = ["shop.pricing.Money"]
"""

UNANSWERABLE = """
    [[question]]
    id = "no-graphql"
    question = "Where is the GraphQL schema for tax amounts built?"
"""


class ByQuestion:
    """A model that answers about tax and says everything else is not there."""

    name = "claude-opus-5-5"

    def __init__(self) -> None:
        self.asked: list[str] = []

    def generate(self, system: str, message: str) -> Generation:
        question = message.rsplit("Question: ", 1)[1]
        self.asked.append(question)
        if "GraphQL" in question:
            reply = draft(answerable=False, missing="No GraphQL here.")
        elif "cents" in question:
            # cites a method of Money, not the class itself
            reply = draft(claim("`rounded` rounds `cents`.", (PRICING, 10, 11)))
        else:
            reply = GOOD
        return Generation(reply, "end_turn", Usage(1, 1000, 100))


@pytest.fixture
def shop_benchmark(cli_db, tmp_path):
    root = write_repo(tmp_path / "shop", SHOP)
    commit = commit_all(root, "first")
    report = index_repo(cli_db, root)
    repo_id = cli_db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    directory = write_benchmark(tmp_path / "bench", commit, QUESTIONS)
    with (directory / "benchmark.toml").open("a") as manifest:
        manifest.write('\n[answers]\nunanswerable = "unanswerable.toml"\n')
    (directory / "unanswerable.toml").write_text(UNANSWERABLE)
    return cli_db, repo_id, directory


def load_items(conn, repo_id, directory, tracks=("curated", "unanswerable")):
    loaded = bench.load_benchmark(directory)
    gold, problems = bench.resolve_gold(conn, repo_id, loaded)
    assert not problems
    items = answer_eval.items_of(loaded, gold, list(tracks), None)
    return items, answer_eval.gold_lines(conn, items)


@pytest.mark.db
def test_unanswerable_questions_come_without_gold(shop_benchmark):
    conn, repo_id, directory = shop_benchmark

    items, _ = load_items(conn, repo_id, directory)

    assert [(i.id, i.track, i.answerable) for i in items] == [
        ("tax", "curated", True),
        ("money", "curated", True),
        ("no-graphql", "unanswerable", False),
    ]
    assert items[2].gold == [] and items[2].split in ("dev", "test")
    only = answer_eval.items_of(bench.load_benchmark(directory), {}, ["unanswerable"], "dev")
    assert all(i.split == "dev" for i in only)


@pytest.mark.db
def test_answers_are_scored_against_gold(shop_benchmark):
    conn, repo_id, directory = shop_benchmark
    items, lines = load_items(conn, repo_id, directory)
    ids = dict(conn.execute("select qualified_name, id from symbols"))
    shown = [ids[n] for n in ("shop.pricing.tax", "shop.pricing.total", "shop.pricing.Money")]
    shown.append(ids["shop.pricing.Money.rounded"])
    model = ByQuestion()

    records = answer_eval.run_answers(
        lambda: Answerer(conn, repo_id, Fixed(shown), model), items, lines, workers=1
    )

    by_id = {r.id: r for r in records}
    assert by_id["tax"].answered and by_id["tax"].gold_shown and by_id["tax"].gold_cited
    # the class was shown, but the answer cited one of its methods instead
    assert by_id["money"].answered and by_id["money"].gold_shown
    assert by_id["money"].gold_cited is False
    assert not by_id["no-graphql"].answered
    assert by_id["no-graphql"].reason == NOT_IN_EXCERPTS
    assert by_id["no-graphql"].gold_cited is None
    assert by_id["tax"].excerpts[0] == "shop/pricing.py:13-15 shop.pricing.tax"
    assert by_id["tax"].attempts[0][0]["citations"][0]["status"] == "ok"


@pytest.mark.db
def test_gold_that_came_from_a_fetch_is_counted_apart(shop_benchmark):
    conn, repo_id, directory = shop_benchmark
    items, lines = load_items(conn, repo_id, directory, tracks=("curated",))
    ids = dict(conn.execute("select qualified_name, id from symbols"))
    partial = draft(GOOD.claims[1], missing="The body of `tax` is not in the excerpts.")

    class Twice:
        name = "m"

        def generate(self, system: str, message: str) -> Generation:
            reply = GOOD if "def tax" in message else partial
            return Generation(reply, "end_turn", Usage(1, 1000, 100))

    def ask(**options) -> Record:
        found = Fixed([ids["shop.pricing.total"]])
        made = Answerer(conn, repo_id, found, Twice(), **options)
        return answer_eval.run_answers(lambda: made, items[:1], lines, workers=1)[0]

    with_fetch, without = ask(), ask(fetch_missing=False)

    assert with_fetch.gold_shown and with_fetch.gold_fetched and with_fetch.gold_cited
    assert with_fetch.fetched == ["shop/pricing.py:13-15 shop.pricing.tax"]
    assert with_fetch.excerpts[-1] == with_fetch.fetched[0] and with_fetch.calls == 2
    assert not without.gold_shown and without.gold_fetched is False and without.fetched == []


def record(id: str, track: str = "curated", **changes) -> Record:
    ok = {"path": "a.py", "start_line": 1, "end_line": 2, "status": "ok", "symbols": ["a.f"]}
    base = dict(
        id=id,
        track=track,
        split="test",
        status="answered",
        reason=None,
        detail="",
        similarity=0.8,
        claims=[{"text": "t", "citations": [ok], "unsupported": []}],
        dropped=[],
        attempts=[[{"text": "t", "citations": [ok], "unsupported": []}]],
        excerpts=[],
        gold_shown=True,
        gold_cited=True,
        calls=1,
        input_tokens=5000,
        output_tokens=1000,
        seconds=2.0,
    )
    return Record(**{**base, **changes})


def declined(id: str, reason: str, track: str = "unanswerable") -> Record:
    return record(
        id,
        track,
        status="abstained",
        reason=reason,
        claims=[],
        attempts=[],
        gold_shown=None,
        gold_cited=None,
        **({"calls": 0, "input_tokens": 0, "output_tokens": 0} if reason == NO_MATCH else {}),
    )


def test_summary_counts_first_drafts_and_what_was_left():
    bad = {"path": "a.py", "start_line": 9, "end_line": 9, "status": "not_shown", "symbols": []}
    ok = record("x").claims[0]["citations"][0]
    repaired = record(
        "b",
        attempts=[
            [
                {"text": "t", "citations": [ok, bad], "unsupported": []},
                {"text": "u", "citations": [ok], "unsupported": ["g"]},
            ],
            [{"text": "t", "citations": [ok], "unsupported": []}],
        ],
        calls=2,
    )
    missed = record("c", gold_cited=False, dropped=[{"text": "d", "citations": [bad]}])

    summary = answer_eval.summarize([record("a"), repaired, missed])

    assert summary.questions == 3
    assert summary.answered.mean == 1.0
    assert summary.gold_cited.mean == pytest.approx(2 / 3)
    draft_stats = summary.first_draft
    assert (draft_stats.citations, draft_stats.statements) == (5, 4)
    assert draft_stats.by_status == {"ok": 4, "not_shown": 1}
    assert (draft_stats.verified, draft_stats.flagged) == (2, 1)
    assert (summary.repaired, summary.repaired_clean) == (1, 1)
    assert (summary.kept, summary.dropped) == (3, 1)
    assert summary.usage == Usage(4, 15000, 3000)
    assert summary.cost("claude-opus-5-5") == pytest.approx(0.12)


def test_report_has_a_block_per_track():
    run = AnswerRun("tiny", "abc", "claude-opus-5-5", "hybrid")
    run.records = [
        record("a"),
        record("b", gold_cited=False),
        declined("u1", NO_MATCH),
        declined("u2", NOT_IN_EXCERPTS),
        record("u3", "unanswerable", gold_shown=None, gold_cited=None),
    ]

    text = answer_eval.report(run)

    curated, unanswerable = text.split("unanswerable (3 questions)")
    assert "curated (2 questions)" in curated
    assert "cites the right code             0.50" in curated
    assert "first draft: 2 citations, 100.0% valid" in curated
    assert "declined, as it should           0.67" in unanswerable
    assert "stopped before asking the model  1" in unanswerable
    assert "the model said it is not there   1" in unanswerable
    assert "answered anyway                  1" in unanswerable
    assert "claude-opus-5-5: 4 calls, $0.16 in total" in text


def test_report_says_what_happened_when_the_search_missed():
    run = AnswerRun("tiny", "abc", "claude-opus-5-5", "hybrid")
    gone = dict(gold_shown=False, gold_cited=False)
    refused = record(
        "c", status="abstained", reason=NOT_IN_EXCERPTS, claims=[], attempts=[], **gone
    )
    run.records = [
        record("a"),
        record("b", detail="the body of `f` is not shown", **gone),
        refused,
        record("d", **gone),
    ]

    found = answer_eval.summarize(run.records).missed
    text = answer_eval.report(run)

    assert (found.declined, found.noted, found.silent) == (1, 1, 1)
    assert "when it was not (3 questions)" in text
    assert "answered, said what is missing   1" in text
    assert "answered without saying so       1" in text
    # nothing to say when the search found the code every time
    run.records = [record("a")]
    assert "when it was not" not in answer_eval.report(run)


def test_report_says_how_often_missing_code_was_fetched():
    run = AnswerRun("tiny", "abc", "claude-opus-5-5", "hybrid")
    run.records = [
        record("a"),
        record("b", fetched=["a.py:5-9 a.g"], gold_fetched=True, calls=2),
        record("c", fetched=["a.py:5-9 a.g"], gold_shown=False, gold_cited=False, calls=2),
    ]

    text = answer_eval.report(run)

    assert answer_eval.summarize(run.records).fetched == 2
    assert "found by the search              1" in text
    assert "fetched after the first draft    1" in text
    assert "went back for missing code: 2 questions" in text
    run.records = [record("a")]
    assert "went back" not in answer_eval.report(run)
    assert "found by the search" not in answer_eval.report(run)


def test_a_run_survives_saving_and_loading(tmp_path):
    run = AnswerRun("tiny", "abc", "m", "hybrid", [record("b"), record("a")])

    run.save(tmp_path / "answers" / "m.json")
    loaded = AnswerRun.load(tmp_path / "answers" / "m.json")

    assert [r.id for r in loaded.records] == ["a", "b"]
    assert loaded.records[0] == record("a")


def test_a_run_saved_before_there_was_a_fetch_still_loads(tmp_path):
    path = tmp_path / "old.json"
    AnswerRun("tiny", "abc", "m", "hybrid", [record("a")]).save(path)
    data = json.loads(path.read_text())
    for saved in data["records"]:
        del saved["fetched"], saved["gold_fetched"]
    path.write_text(json.dumps(data))

    (loaded,) = AnswerRun.load(path).records

    assert loaded.fetched == [] and loaded.gold_fetched is None


@pytest.mark.db
def test_eval_answers_runs_saves_and_resumes(shop_benchmark, monkeypatch):
    _, _, directory = shop_benchmark
    model = ByQuestion()
    monkeypatch.setattr(cli, "_build_generator", lambda name: model)
    command = ["eval", "answers", str(directory), "-R", "keyword", "-w", "1"]

    refused = runner.invoke(cli.app, command, input="n\n")
    assert refused.exit_code == 1 and model.asked == []
    assert "3 questions to ask claude-opus-5-5, about $" in refused.output

    result = runner.invoke(cli.app, [*command, "--yes"])

    assert result.exit_code == 0, result.output
    assert "curated (2 questions)" in result.output
    assert "unanswerable (1 questions)" in result.output
    assert "declined, as it should           1.00" in result.output
    saved = json.loads((directory / "results" / "answers" / "claude-opus-5-5.json").read_text())
    assert [r["id"] for r in saved["records"]] == ["money", "tax", "no-graphql"]
    assert len(model.asked) == 3

    again = runner.invoke(cli.app, [*command, "--yes"])
    assert again.exit_code == 0 and len(model.asked) == 3

    one = runner.invoke(cli.app, [*command, "--yes", "--fresh", "-t", "unanswerable"])
    assert one.exit_code == 0 and len(model.asked) == 4
    assert "curated" not in one.output.split("claude-opus-5-5, keyword")[1]
    saved = json.loads((directory / "results" / "answers" / "claude-opus-5-5.json").read_text())
    assert len(saved["records"]) == 3

    shown = runner.invoke(cli.app, ["eval", "answers-report", str(directory), "-m", model.name])
    assert shown.exit_code == 0 and "curated (2 questions)" in shown.output
    missing = runner.invoke(cli.app, ["eval", "answers-report", str(directory), "-m", "other"])
    assert missing.exit_code == 1 and "no saved answers from other" in missing.output


# -- the judge -------------------------------------------------------------------


class Grader:
    name = "claude-opus-5-5"

    def __init__(self) -> None:
        self.messages: list[str] = []

    def complete(self, system, message, shape):
        self.messages.append(message)
        verdict = "no" if "discount" in message.rsplit("Statement: ", 1)[1] else "yes"
        return shape(supported=verdict, reason="because"), "end_turn", Usage(1, 500, 50)


@pytest.mark.db
def test_judge_reads_each_statement_against_its_lines(shop_benchmark):
    conn, repo_id, _ = shop_benchmark
    cited = {"path": PRICING, "start_line": 13, "end_line": 15, "symbols": ["shop.pricing.tax"]}
    records = [
        record(
            "tax",
            claims=[
                {"text": "`tax` uses `TAX_RATE`.", "citations": [cited], "unsupported": []},
                {"text": "`tax` applies a discount.", "citations": [cited], "unsupported": []},
            ],
        )
    ]
    grader = Grader()

    judged, usage = judge_eval.judge_records(conn, repo_id, grader, records, workers=1)

    assert [(j.statement, j.supported) for j in judged] == [(0, "yes"), (1, "no")]
    assert judged[0].cited == ["shop/pricing.py:13-15"]
    assert usage == Usage(2, 1000, 100)
    assert (
        '<cited file="shop/pricing.py" lines="13-15" symbol="shop.pricing.tax">'
        in (grader.messages[0])
    )
    assert "15:     return amount.rounded() * TAX_RATE" in grader.messages[0]
    assert grader.messages[0].endswith("Statement: `tax` uses `TAX_RATE`.")

    text = judge_eval.report(judged)
    assert "2 statements in 1 answers" in text
    assert "yes        1  50.0%" in text
    assert "every statement backed by its lines: 0 of 1" in text


@pytest.mark.db
def test_eval_judge_grades_a_saved_run(shop_benchmark, monkeypatch):
    _, _, directory = shop_benchmark
    monkeypatch.setattr(cli, "_build_generator", lambda name: ByQuestion())
    assert (
        runner.invoke(
            cli.app, ["eval", "answers", str(directory), "-R", "keyword", "-w", "1", "--yes"]
        ).exit_code
        == 0
    )
    monkeypatch.setattr(cli, "_build_generator", lambda name: Grader())

    result = runner.invoke(cli.app, ["eval", "judge", str(directory), "--yes"])

    assert result.exit_code == 0, result.output
    assert "3 statements for claude-opus-5-5 to check" in result.output
    assert "yes        3  100.0%" in result.output
    judge, judged = judge_eval.load(
        directory / "results" / "answers" / "claude-opus-5-5.judged.json"
    )
    assert judge == "claude-opus-5-5" and len(judged) == 3

    shown = runner.invoke(cli.app, ["eval", "answers-report", str(directory)])
    assert "graded by claude-opus-5-5" in shown.output
    assert "3 statements in" in shown.output


def verdict(id: str, statement: int, supported: str) -> judge_eval.Judged:
    return judge_eval.Judged(id, statement, "t", ["a.py:1-2"], supported, "because")


def test_judging_again_replaces_only_those_answers(tmp_path):
    path = tmp_path / "m.judged.json"
    judge_eval.save(path, "grader", [verdict("a", 0, "yes"), verdict("b", 0, "no")], {"a", "b"})

    # b was answered again and has two statements now. c has none left
    judge_eval.save(path, "grader", [verdict("b", 0, "yes"), verdict("b", 1, "partly")], {"b", "c"})

    _, judged = judge_eval.load(path)
    assert [(j.id, j.statement, j.supported) for j in judged] == [
        ("a", 0, "yes"),
        ("b", 0, "yes"),
        ("b", 1, "partly"),
    ]

    # a different grader starts over
    judge_eval.save(path, "other", [verdict("b", 0, "no")], {"b"})
    assert judge_eval.load(path) == ("other", [verdict("b", 0, "no")])


def test_judge_report_has_a_line_per_track():
    judged = [verdict("a", 0, "yes"), verdict("a", 1, "partly"), verdict("i", 0, "yes")]

    text = judge_eval.report(judged, {"a": "curated", "i": "impact"})

    assert "curated       2 statements   yes 50.0%   partly 50.0%   no 0.0%" in text
    assert "impact        1 statements   yes 100.0%" in text
    assert "statements   yes" not in judge_eval.report(judged)


@pytest.mark.db
def test_dependency_questions_come_from_the_impact_gold(shop_benchmark):
    conn, repo_id, directory = shop_benchmark
    with (directory / "benchmark.toml").open("a") as manifest:
        manifest.write('\n[impact]\nfile = "impact.jsonl"\n')
    rows = [
        {"symbol": "shop.pricing.tax", "dependents": ["a", "b", "c"]},
        {"symbol": "shop.pricing.total", "dependents": ["a"]},
    ]
    (directory / "impact.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    loaded = bench.load_benchmark(directory)

    (item,) = answer_eval.items_of(loaded, {}, ["impact"], None)
    assert item.question == "What depends on `shop.pricing.tax`?"

    model = ByQuestion()
    (found,) = answer_eval.run_answers(
        lambda: Answerer(conn, repo_id, Fixed([]), model), [item], {}, workers=1
    )

    # answered from the graph: the retriever had nothing to offer
    assert found.answered and found.gold_cited is None
    assert found.excerpts[0] == "shop/pricing.py:13-15 shop.pricing.tax"
    assert "cites the right code" not in answer_eval.report(
        AnswerRun("tiny", "abc", "m", "hybrid", [found])
    )
