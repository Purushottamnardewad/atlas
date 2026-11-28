"""Plain SQL migrations.

Files live in db/migrations and are named NNNN_description.sql. They run in
version order, each in its own transaction, and get recorded in
schema_migrations. No downgrades: to undo something, write a new migration.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import psycopg

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_FILENAME = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")

# arbitrary constant, just has to be the same for every atlas process
_LOCK_KEY = 728_193_455


class MigrationError(Exception):
    pass


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path

    @property
    def sql(self) -> str:
        return self.path.read_text()


def discover(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    found: dict[int, Migration] = {}
    for path in sorted(directory.glob("*.sql")):
        match = _FILENAME.match(path.name)
        if not match:
            raise MigrationError(f"{path.name}: expected a name like 0001_create_things.sql")
        version = int(match.group(1))
        if version in found:
            raise MigrationError(
                f"version {version:04d} is used twice: {found[version].path.name}, {path.name}"
            )
        found[version] = Migration(version, match.group(2), path)
    return [found[v] for v in sorted(found)]


def _ensure_table(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        create table if not exists schema_migrations (
            version    integer primary key,
            name       text not null,
            applied_at timestamptz not null default now()
        )
        """
    )


def applied_versions(conn: psycopg.Connection) -> set[int]:
    _ensure_table(conn)
    return {row[0] for row in conn.execute("select version from schema_migrations")}


def pending(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    done = applied_versions(conn)
    return [m for m in discover(directory) if m.version not in done]


def apply_pending(conn: psycopg.Connection, directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Run whatever hasn't been applied yet and return it."""
    _ensure_table(conn)
    # two processes starting at once (api + a cli run) shouldn't both migrate
    conn.execute("select pg_advisory_lock(%s)", (_LOCK_KEY,))
    try:
        todo = pending(conn, directory)
        for migration in todo:
            with conn.transaction():
                conn.execute(migration.sql)
                conn.execute(
                    "insert into schema_migrations (version, name) values (%s, %s)",
                    (migration.version, migration.name),
                )
        return todo
    finally:
        conn.execute("select pg_advisory_unlock(%s)", (_LOCK_KEY,))
