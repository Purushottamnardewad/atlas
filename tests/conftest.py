import os

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from atlas.config import get_settings

TEST_DB = "atlas_test"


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
