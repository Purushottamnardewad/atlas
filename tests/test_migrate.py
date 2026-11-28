import pytest

from atlas.db import migrate


def _write(directory, name, body="select 1;"):
    (directory / name).write_text(body)


def test_discover_sorts_by_version(tmp_path):
    _write(tmp_path, "0002_second.sql")
    _write(tmp_path, "0010_tenth.sql")
    _write(tmp_path, "0001_first.sql")

    found = migrate.discover(tmp_path)

    assert [(m.version, m.name) for m in found] == [(1, "first"), (2, "second"), (10, "tenth")]


def test_discover_ignores_non_sql_files(tmp_path):
    _write(tmp_path, "0001_first.sql")
    _write(tmp_path, "notes.md")

    assert len(migrate.discover(tmp_path)) == 1


@pytest.mark.parametrize("name", ["first.sql", "1_first.sql", "0001-first.sql", "0001_First.sql"])
def test_discover_rejects_badly_named_files(tmp_path, name):
    _write(tmp_path, name)

    with pytest.raises(migrate.MigrationError, match="expected a name like"):
        migrate.discover(tmp_path)


def test_discover_rejects_duplicate_versions(tmp_path):
    _write(tmp_path, "0001_first.sql")
    _write(tmp_path, "0001_also_first.sql")

    with pytest.raises(migrate.MigrationError, match="used twice"):
        migrate.discover(tmp_path)


def test_bundled_migrations_have_no_gaps():
    versions = [m.version for m in migrate.discover()]

    assert versions == list(range(1, len(versions) + 1))


@pytest.mark.db
def test_apply_pending_runs_once(conn):
    migrate.apply_pending(conn)

    assert migrate.pending(conn) == []
    assert migrate.apply_pending(conn) == []
    assert migrate.applied_versions(conn) == {m.version for m in migrate.discover()}


@pytest.mark.db
def test_pgvector_is_usable_after_migrating(conn):
    migrate.apply_pending(conn)

    distance = conn.execute("select '[1,2,3]'::vector <-> '[1,2,5]'::vector").fetchone()[0]

    assert distance == pytest.approx(2.0)


@pytest.mark.db
def test_failed_migration_leaves_nothing_behind(conn, tmp_path):
    _write(tmp_path, "0001_ok.sql", "create table mig_ok (id int);")
    _write(tmp_path, "0002_broken.sql", "create table mig_half (id int); select nope from nowhere;")
    # its own schema, so these fake migrations don't get mixed up with the real ones
    conn.execute("drop schema if exists scratch cascade")
    conn.execute("create schema scratch")
    conn.execute("set search_path to scratch")

    with pytest.raises(Exception, match="nowhere"):
        migrate.apply_pending(conn, tmp_path)

    # the good one stays, the broken one is rolled back completely
    assert migrate.applied_versions(conn) == {1}
    tables = {
        row[0]
        for row in conn.execute("select tablename from pg_tables where schemaname = 'scratch'")
    }
    assert tables == {"schema_migrations", "mig_ok"}
