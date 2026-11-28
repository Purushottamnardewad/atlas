import re

import pytest
from typer.testing import CliRunner

from atlas import __version__
from atlas.cli import app
from atlas.config import get_settings
from support import commit_all, write_repo
from test_benchmark import write_benchmark

runner = CliRunner()

APP = {
    "billing.py": """
        class Invoice:
            def total(self):
                return self.subtotal() + 1

            def subtotal(self):
                return 0

        def send(invoice: Invoice):
            return invoice.total()
    """
}


def test_version():
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_db_commands_fail_cleanly_without_a_database(monkeypatch):
    # port 1 is never going to have postgres on it
    monkeypatch.setenv("ATLAS_DATABASE_URL", "postgresql://atlas:atlas@127.0.0.1:1/atlas")
    get_settings.cache_clear()
    try:
        result = runner.invoke(app, ["db", "status"])
    finally:
        get_settings.cache_clear()

    assert result.exit_code == 1
    assert "could not reach the database" in result.output


@pytest.mark.db
def test_index_then_query(cli_db, tmp_path):
    root = write_repo(tmp_path / "billing-app", APP)

    indexed = runner.invoke(app, ["index", str(root)])
    assert indexed.exit_code == 0, indexed.output
    assert "1 seen, 1 parsed" in indexed.output
    assert "symbols     5" in indexed.output

    again = runner.invoke(app, ["index", str(root)])
    assert "0 parsed, 1 unchanged" in again.output

    listed = runner.invoke(app, ["repos"])
    assert "billing-app" in listed.output

    found = runner.invoke(app, ["symbols", "total"])
    assert found.output.splitlines() == [
        "method   billing.Invoice.total  billing.py:3-4",
        "method   billing.Invoice.subtotal  billing.py:6-7",
    ]

    callers = runner.invoke(app, ["callers", "Invoice.total"])
    assert callers.output.splitlines() == [
        "method billing.Invoice.total  billing.py:3-4",
        "called from:",
        "  medium billing.send  billing.py:10",
    ]

    callees = runner.invoke(app, ["callees", "billing.Invoice.total"])
    assert "  high   billing.Invoice.subtotal  billing.py:4" in callees.output


@pytest.mark.db
def test_ambiguous_symbol_lists_the_candidates(cli_db, tmp_path):
    root = write_repo(
        tmp_path / "twins",
        {"a.py": "def run():\n    pass\n", "b.py": "def run():\n    pass\n"},
    )
    runner.invoke(app, ["index", str(root)])

    result = runner.invoke(app, ["callers", "run"])

    assert result.exit_code == 1
    assert "a.run" in result.output and "b.run" in result.output


@pytest.mark.db
def test_index_outside_a_git_repo(cli_db, tmp_path):
    result = runner.invoke(app, ["index", str(tmp_path)])

    assert result.exit_code == 1
    assert "not inside a git repository" in result.output


@pytest.mark.db
def test_queries_before_anything_is_indexed(cli_db):
    result = runner.invoke(app, ["symbols", "anything"])

    assert result.exit_code == 1
    assert "nothing is indexed yet" in result.output


BILLING_QUESTIONS = """
    [[question]]
    id = "sum"
    question = "Where is the amount to pay for an invoice added up?"
    gold = ["billing.Invoice.total"]

    [[question]]
    id = "deliver"
    question = "Where does an invoice get delivered to the customer?"
    gold = ["billing.send"]
"""


@pytest.fixture
def billing_benchmark(cli_db, tmp_path):
    root = write_repo(tmp_path / "billing-app", APP)
    commit = commit_all(root, "first")
    assert runner.invoke(app, ["index", str(root)]).exit_code == 0
    return write_benchmark(tmp_path / "bench", commit, BILLING_QUESTIONS)


@pytest.mark.db
def test_eval_check_passes_and_reports_missing_gold(billing_benchmark):
    ok = runner.invoke(app, ["eval", "check", str(billing_benchmark)])
    assert ok.exit_code == 0, ok.output
    assert "curated      2 questions (0 dev, 2 test), 2 gold symbols" in ok.output

    curated = billing_benchmark / "curated.toml"
    curated.write_text(curated.read_text().replace("billing.send", "billing.dispatch"))
    broken = runner.invoke(app, ["eval", "check", str(billing_benchmark)])
    assert broken.exit_code == 1
    assert "deliver: no symbol called billing.dispatch" in broken.output


@pytest.mark.db
def test_eval_check_flags_a_question_that_names_its_answer(cli_db, tmp_path):
    root = write_repo(tmp_path / "shop", {"shop.py": "def apply_discount():\n    pass\n"})
    commit = commit_all(root, "first")
    runner.invoke(app, ["index", str(root)])
    questions = """
        [[question]]
        id = "leaky"
        question = "What does apply_discount do to the price?"
        gold = ["shop.apply_discount"]
    """
    directory = write_benchmark(tmp_path / "bench", commit, questions)

    result = runner.invoke(app, ["eval", "check", str(directory)])

    assert result.exit_code == 1
    assert "leaky: the question spells out apply_discount" in result.output


@pytest.mark.db
def test_eval_run_compare_and_sheet(billing_benchmark):
    result = runner.invoke(app, ["eval", "run", str(billing_benchmark)])

    assert result.exit_code == 0, result.output
    assert "curated (2 questions), right symbol" in result.output
    assert "curated (2 questions), right file" in result.output
    assert (billing_benchmark / "results" / "grep.json").is_file()
    assert (billing_benchmark / "results" / "bm25.json").is_file()
    # one file in the repo, so every question finds the right file first
    file_table = result.output.split("right file")[1]
    assert re.search(r"bm25\s+1\.00 \[1\.00, 1\.00\]", file_table)
    assert re.search(r"keyword\s+1\.00 \[1\.00, 1\.00\]", file_table)
    # nothing has been embedded, so the retrievers that need vectors are left out
    assert "skipping vector and hybrid" in result.output
    assert "hybrid " not in file_table

    compared = runner.invoke(app, ["eval", "compare", str(billing_benchmark), "grep", "bm25"])
    assert compared.exit_code == 0, compared.output
    assert "curated: bm25 minus grep" in compared.output

    sheet = runner.invoke(app, ["eval", "sheet", str(billing_benchmark)])
    assert sheet.exit_code == 0, sheet.output
    text = (billing_benchmark / "QUESTIONS.md").read_text()
    assert "**sum**: Where is the amount to pay for an invoice added up?" in text
    assert "/billing.py#L3-L4) (billing.py:3-4)" in text


@pytest.mark.db
def test_eval_run_can_show_one_split(billing_benchmark):
    # both questions of this benchmark hash into the test half
    test_half = runner.invoke(app, ["eval", "run", str(billing_benchmark), "--split", "test"])
    dev_half = runner.invoke(app, ["eval", "run", str(billing_benchmark), "--split", "dev"])

    assert "curated test (2 questions), right symbol" in test_half.output
    assert "curated dev (0 questions), right symbol" in dev_half.output
    # the saved run always has every question, whichever half was displayed
    compared = runner.invoke(
        app, ["eval", "compare", str(billing_benchmark), "grep", "keyword", "--split", "test"]
    )
    assert "curated test: keyword minus grep" in compared.output


@pytest.mark.db
def test_eval_run_on_one_track_does_not_replace_the_saved_run(billing_benchmark):
    runner.invoke(app, ["eval", "run", str(billing_benchmark)])
    saved = billing_benchmark / "results" / "grep.json"
    before = saved.read_text()
    saved.write_text(before + "\n")

    result = runner.invoke(app, ["eval", "run", str(billing_benchmark), "--track", "curated"])

    assert result.exit_code == 0, result.output
    assert saved.read_text() == before + "\n"


@pytest.mark.db
def test_eval_run_refuses_an_unknown_retriever(billing_benchmark):
    result = runner.invoke(app, ["eval", "run", str(billing_benchmark), "-R", "magic"])

    assert result.exit_code == 1
    assert "unknown retriever 'magic'" in result.output


@pytest.mark.db
def test_eval_run_needs_the_repo_at_the_pinned_commit(billing_benchmark):
    manifest = billing_benchmark / "benchmark.toml"
    lines = [
        f'commit = "{"0" * 40}"' if line.startswith("commit") else line
        for line in manifest.read_text().splitlines()
    ]
    manifest.write_text("\n".join(lines))

    result = runner.invoke(app, ["eval", "run", str(billing_benchmark)])

    assert result.exit_code == 1
    assert "indexed at commit 0000000000" in result.output


@pytest.mark.db
def test_embed_then_search_and_evaluate_with_vectors(billing_benchmark, monkeypatch):
    # the hashing embedder needs no model, so this runs anywhere
    monkeypatch.setenv("ATLAS_EMBEDDER", "hashing:64")
    get_settings.cache_clear()

    first = runner.invoke(app, ["embed"])
    assert first.exit_code == 0, first.output
    assert "embedding 4 chunks with hashing:64" in first.output
    again = runner.invoke(app, ["embed"])
    assert "every chunk already has an embedding from hashing:64" in again.output

    for how in ("keyword", "vector", "hybrid"):
        found = runner.invoke(app, ["search", "invoice total", "-R", how, "-l", "2"])
        assert found.exit_code == 0, found.output
        assert "billing.Invoice.total  billing.py:3-4" in found.output, how

    scored = runner.invoke(app, ["eval", "run", str(billing_benchmark)])
    assert scored.exit_code == 0, scored.output
    assert "skipping" not in scored.output
    assert (billing_benchmark / "results" / "hybrid.json").is_file()


@pytest.mark.db
def test_search_with_vectors_before_embedding_explains_itself(billing_benchmark, monkeypatch):
    monkeypatch.setenv("ATLAS_EMBEDDER", "hashing:64")
    get_settings.cache_clear()

    result = runner.invoke(app, ["search", "invoice total"])

    assert result.exit_code == 1
    assert "run `atlas embed` first" in result.output


@pytest.mark.db
def test_search_for_something_that_is_not_there(billing_benchmark):
    result = runner.invoke(app, ["search", "zebra crossing", "-R", "keyword"])

    assert result.exit_code == 0
    assert result.output.strip() == "nothing found"
