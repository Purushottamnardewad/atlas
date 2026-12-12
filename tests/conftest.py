import os

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas.api import app as app_module
from atlas.config import get_settings
from atlas.db import migrate

TEST_DB = "atlas_test"


@pytest.fixture(autouse=True)
def instant_replay(monkeypatch):
    """Kept answers replay at once in tests. The pause is only for people."""
    monkeypatch.setattr(app_module, "REPLAY_SECONDS", 0)


@pytest.fixture(scope="session")
def test_db_url() -> str:
    """A scratch database next to the dev one, recreated for every test run."""
    base = get_settings().database_url
    try:
        admin = psycopg.connect(make_conninfo(base, dbname="postgres"), autocommit=True)
    except psycopg.OperationalError as exc:
        # on CI a missing database is a broken pipeline, not something to skip quietly
        if os.environ.get("CI"):
            raise
        pytest.skip(f"postgres not reachable ({str(exc).strip()}), run `make up`")

    with admin:
        admin.execute(sql.SQL("drop database if exists {}").format(sql.Identifier(TEST_DB)))
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(TEST_DB)))
    return make_conninfo(base, dbname=TEST_DB)


@pytest.fixture
def conn(test_db_url: str):
    with psycopg.connect(test_db_url, autocommit=True) as connection:
        yield connection


@pytest.fixture
def db(conn):
    """A migrated database with nothing indexed in it."""
    migrate.apply_pending(conn)
    conn.execute("truncate repos cascade")
    return conn


@pytest.fixture
def cli_db(db, test_db_url, monkeypatch):
    """Point the CLI at the test database."""
    monkeypatch.setenv("ATLAS_DATABASE_URL", test_db_url)
    get_settings.cache_clear()
    yield db
    get_settings.cache_clear()
