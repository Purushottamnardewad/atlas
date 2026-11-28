import psycopg

from atlas.config import get_settings


def connect(url: str | None = None) -> psycopg.Connection:
    # autocommit on, so callers decide where transactions start and end
    return psycopg.connect(url or get_settings().database_url, autocommit=True)
