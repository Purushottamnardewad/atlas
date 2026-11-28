from typer.testing import CliRunner

from atlas import __version__
from atlas.cli import app

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_db_commands_fail_cleanly_without_a_database(monkeypatch):
    from atlas.config import get_settings

    # port 1 is never going to have postgres on it
    monkeypatch.setenv("ATLAS_DATABASE_URL", "postgresql://atlas:atlas@127.0.0.1:1/atlas")
    get_settings.cache_clear()
    try:
        result = runner.invoke(app, ["db", "status"])
    finally:
        get_settings.cache_clear()

    assert result.exit_code == 1
    assert "could not reach the database" in result.output
