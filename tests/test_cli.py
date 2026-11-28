import pytest
from typer.testing import CliRunner

from atlas import __version__
from atlas.cli import app
from atlas.config import get_settings
from support import write_repo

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
    assert "symbols  5" in indexed.output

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
