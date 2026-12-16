"""Index a repository into Postgres.

Two phases, on purpose:

1. Parse. Per file, and skipped when the content hash hasn't changed since the
   last run. This is where the time goes on a first index.
2. Resolve. Rebuilds every edge from what is stored. It has to look at the
   whole repo anyway (renaming a function in one file changes what calls in
   other files resolve to), and it is quick next to parsing.

Everything happens in one transaction, so a run that dies halfway leaves the
previous index as it was.
"""

import os
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import psycopg

from atlas.graph.resolver import (
    FileRow,
    ImportRow,
    Options,
    RefRow,
    Resolution,
    Resolver,
    SymbolRow,
)
from atlas.indexing.chunker import ChunkDraft, chunk_file
from atlas.indexing.discover import SourceFile, blob_sha, discover, head_commit
from atlas.indexing.tsproject import TsProject
from atlas.parsing import ParsedFile, parse_python, parse_typescript
from atlas.parsing.typescript import EXTERNAL_PREFIX
from atlas.retrieval.text import is_test_path

# below this, starting worker processes costs more than it saves
_PARALLEL_THRESHOLD = 300

# bump when the indexer starts storing something new per file or links names
# differently. a repo indexed by an older version gets every file re-parsed on
# its next run, and without that an unchanged repo would keep its old edges
INDEX_VERSION = 4


class RepoNameTaken(Exception):
    pass


@dataclass(slots=True)
class IndexReport:
    repo: str
    files_seen: int = 0
    files_parsed: int = 0
    files_unchanged: int = 0
    files_removed: int = 0
    files_with_errors: int = 0
    symbols: int = 0
    chunks: int = 0
    # vectors moved from replaced chunks to new ones with the same text
    embeddings_kept: int = 0
    # "calls.high" -> count, straight from the edges table
    edges: Counter = field(default_factory=Counter)
    # how every reference ended up, including the ones that produced no edge.
    # empty when nothing changed and resolution was skipped
    outcomes: Counter = field(default_factory=Counter)
    seconds: float = 0.0


def index_repo(
    conn: psycopg.Connection,
    root: Path | str,
    name: str | None = None,
    jobs: int | None = None,
) -> IndexReport:
    root = Path(root).resolve()
    started = time.perf_counter()
    sources = discover(root)
    hashes = {s.path: blob_sha((root / s.path).read_bytes()) for s in sources}

    with conn.transaction():
        repo_id, repo_name, version = _upsert_repo(conn, root, name)
        report = IndexReport(repo=repo_name, files_seen=len(sources))

        known = {
            path: (file_id, sha, module)
            for file_id, path, sha, module in conn.execute(
                "select id, path, blob_sha, module from files where repo_id = %s", (repo_id,)
            )
        }
        if version != INDEX_VERSION:
            # written by an older indexer: nothing stored can be trusted to be complete
            known = {path: (file_id, "", module) for path, (file_id, _, module) in known.items()}
        # the module name is part of the check: adding an __init__.py renames
        # every module under that folder without touching their content
        changed = [
            s
            for s in sources
            if s.path not in known or known[s.path][1:] != (hashes[s.path], s.module)
        ]
        removed = set(known) - set(hashes)
        stale = [known[p][0] for p in removed] + [
            known[s.path][0] for s in changed if s.path in known
        ]
        if stale:
            # most of a re-parsed file's chunks come out word for word the same.
            # hold on to their vectors, embedding is the slow part of all this
            conn.execute(
                """
                create temp table kept_embeddings on commit drop as
                select c.content_hash, e.model, e.embedding
                from embeddings e join chunks c on c.id = e.chunk_id
                where c.file_id = any(%s)
                """,
                (stale,),
            )
            conn.execute("delete from files where id = any(%s)", (stale,))

        parsed = _parse_all(root, changed, jobs)
        new_files = _store(conn, repo_id, changed, parsed)
        if stale and new_files:
            report.embeddings_kept = conn.execute(
                """
                insert into embeddings (chunk_id, repo_id, model, embedding)
                select c.id, c.repo_id, k.model, k.embedding
                from chunks c
                join (
                    select distinct on (content_hash, model) content_hash, model, embedding
                    from kept_embeddings
                ) k using (content_hash)
                where c.file_id = any(%s)
                """,
                (new_files,),
            ).rowcount

        report.files_parsed = len(changed)
        report.files_unchanged = len(sources) - len(changed)
        report.files_removed = len(removed)

        if changed or removed:
            report.outcomes = _rebuild_edges(conn, repo_id).outcomes

        conn.execute(
            "update repos set head_commit = %s, indexed_at = now(), index_version = %s"
            " where id = %s",
            (head_commit(root), INDEX_VERSION, repo_id),
        )
        _fill_totals(conn, repo_id, report)

    report.seconds = time.perf_counter() - started
    return report


def _upsert_repo(conn: psycopg.Connection, root: Path, name: str | None) -> tuple[int, str, int]:
    row = conn.execute(
        "select id, name, index_version from repos where root_path = %s", (str(root),)
    ).fetchone()
    wanted = name or (row[1] if row else root.name)
    clash = conn.execute(
        "select root_path from repos where name = %s and root_path <> %s", (wanted, str(root))
    ).fetchone()
    if clash:
        raise RepoNameTaken(
            f"a repo called {wanted!r} is already indexed from {clash[0]}, "
            "pass --name to call this one something else"
        )
    if row:
        if wanted != row[1]:
            conn.execute("update repos set name = %s where id = %s", (wanted, row[0]))
        return row[0], wanted, row[2]
    new = conn.execute(
        "insert into repos (name, root_path) values (%s, %s) returning id", (wanted, str(root))
    ).fetchone()
    return new[0], wanted, INDEX_VERSION


Parsed = tuple[ParsedFile, str, list[ChunkDraft]]


def _parse_one(job: tuple[str, SourceFile]) -> Parsed:
    root, source = job
    data = Path(root, source.path).read_bytes()
    if source.language == "python":
        parsed = parse_python(data, source.module, source.is_package)
    else:
        # .tsx needs its own grammar: <T>value is a cast in one and a tag in the other
        tsx = source.path.endswith("x")
        parsed = parse_typescript(data, source.module, source.is_package, tsx=tsx)
    # hash what was actually parsed, the file may have been saved again since
    return parsed, blob_sha(data), chunk_file(data, source.path, parsed)


def _parse_all(root: Path, sources: list[SourceFile], jobs: int | None) -> list[Parsed]:
    work = [(str(root), s) for s in sources]
    if jobs is None:
        jobs = min(os.cpu_count() or 1, 8) if len(work) >= _PARALLEL_THRESHOLD else 1
    if jobs <= 1 or len(work) < 2:
        return [_parse_one(job) for job in work]
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(_parse_one, work, chunksize=32))


def _next_ids(conn: psycopg.Connection, table: str, count: int) -> list[int]:
    if count == 0:
        return []
    rows = conn.execute(
        "select nextval(pg_get_serial_sequence(%s, 'id')) from generate_series(1, %s)",
        (table, count),
    )
    return [row[0] for row in rows]


def _store(
    conn: psycopg.Connection,
    repo_id: int,
    sources: list[SourceFile],
    parsed: list[Parsed],
) -> list[int]:
    """Write everything parsed. Returns the ids given to the files."""
    if not sources:
        return []
    # ids are handed out up front so parents and scopes can be written in the
    # same COPY as the rows that point at them
    file_ids = _next_ids(conn, "files", len(sources))
    symbol_ids = iter(_next_ids(conn, "symbols", sum(len(p.symbols) for p, _, _ in parsed)))
    chunk_ids = iter(_next_ids(conn, "chunks", sum(len(chunks) for _, _, chunks in parsed)))

    file_rows, symbol_rows, import_rows, ref_rows = [], [], [], []
    chunk_rows, term_rows = [], []
    for file_id, source, (result, sha, chunks) in zip(file_ids, sources, parsed, strict=True):
        file_rows.append(
            (
                file_id,
                repo_id,
                source.path,
                source.language,
                source.module,
                sha,
                result.line_count,
                result.has_errors,
            )
        )
        ids = [next(symbol_ids) for _ in result.symbols]
        for symbol_id, s in zip(ids, result.symbols, strict=True):
            symbol_rows.append(
                (
                    symbol_id,
                    repo_id,
                    file_id,
                    ids[s.parent] if s.parent is not None else None,
                    s.kind,
                    s.name,
                    s.qualified_name,
                    s.start_line,
                    s.end_line,
                    s.signature,
                    s.docstring,
                )
            )
        for i in result.imports:
            import_rows.append(
                (repo_id, file_id, ids[i.scope], i.module, i.name, i.alias, i.is_star, i.line)
            )
        for r in result.refs:
            ref_rows.append(
                (repo_id, file_id, ids[r.scope], r.kind, r.expr, r.receiver_type, r.line)
            )
        is_test = is_test_path(source.path)
        for c in chunks:
            chunk_id = next(chunk_ids)
            chunk_rows.append(
                (
                    chunk_id,
                    repo_id,
                    file_id,
                    ids[c.symbol],
                    c.ordinal,
                    c.line_numbers[0],
                    c.line_numbers[-1],
                    c.line_numbers,
                    c.text,
                    c.token_count,
                    is_test,
                    c.content_hash,
                )
            )
            term_rows.extend((repo_id, term, chunk_id, tf) for term, tf in c.terms.items())

    _copy(
        conn,
        "files (id, repo_id, path, language, module, blob_sha, line_count, has_errors)",
        file_rows,
    )
    _copy(
        conn,
        "symbols (id, repo_id, file_id, parent_id, kind, name, qualified_name,"
        " start_line, end_line, signature, docstring)",
        symbol_rows,
    )
    _copy(
        conn,
        "imports (repo_id, file_id, scope_id, module, name, alias, is_star, line)",
        import_rows,
    )
    _copy(conn, "refs (repo_id, file_id, scope_id, kind, expr, receiver_type, line)", ref_rows)
    _copy(
        conn,
        "chunks (id, repo_id, file_id, symbol_id, ordinal, start_line, end_line,"
        " line_numbers, text, token_count, is_test, content_hash)",
        chunk_rows,
    )
    _copy(conn, "chunk_terms (repo_id, term, chunk_id, tf)", term_rows)
    return file_ids


def _copy(conn: psycopg.Connection, target: str, rows: list[tuple]) -> None:
    if not rows:
        return
    with conn.cursor() as cur, cur.copy(f"copy {target} from stdin") as copy:
        for row in rows:
            copy.write_row(row)


def _rebuild_edges(
    conn: psycopg.Connection, repo_id: int, options: Options | None = None
) -> Resolution:
    def rows(query: str) -> list[tuple]:
        return conn.execute(query, (repo_id,)).fetchall()

    files = [
        FileRow(*r) for r in rows("select id, path, module, language from files where repo_id = %s")
    ]
    imports = [
        (file_id, ImportRow(*r))
        for file_id, *r in rows(
            "select file_id, scope_id, module, name, alias, is_star, line"
            " from imports where repo_id = %s order by id"
        )
    ]
    _map_into_repo(conn, repo_id, files, imports)

    resolution = Resolver(
        files=files,
        symbols=[
            SymbolRow(*r)
            for r in rows(
                "select id, file_id, parent_id, kind, name, qualified_name, start_line"
                " from symbols where repo_id = %s order by id"
            )
        ],
        imports=[row for _, row in imports],
        refs=[
            RefRow(*r)
            for r in rows(
                "select scope_id, kind, expr, receiver_type, line"
                " from refs where repo_id = %s order by id"
            )
        ],
        options=options,
    ).run()

    conn.execute("delete from edges where repo_id = %s", (repo_id,))
    _copy(
        conn,
        "edges (repo_id, kind, src_id, dst_id, line, confidence)",
        [(repo_id, e.kind, e.src_id, e.dst_id, e.line, e.confidence) for e in resolution.edges],
    )
    return resolution


def _map_into_repo(
    conn: psycopg.Connection,
    repo_id: int,
    files: list[FileRow],
    imports: list[tuple[int, ImportRow]],
) -> None:
    """Point TypeScript imports like `@/lib/api` at the file they mean.

    The parser can only work out relative imports. The rest depend on tsconfig
    paths and on which workspace packages exist, so they are stored as written
    and mapped here, on every run, from the configuration as it is now.
    """
    typescript = {f.id: f.path for f in files if f.language == "typescript"}
    if not typescript:
        return
    root = Path(conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0])
    if not root.is_dir():
        return
    project = TsProject(root, {f.module for f in files if f.language == "typescript"})
    for file_id, row in imports:
        if file_id in typescript and row.module.startswith(EXTERNAL_PREFIX):
            written = row.module.removeprefix(EXTERNAL_PREFIX)
            row.module = project.resolve(typescript[file_id], written) or row.module


def _fill_totals(conn: psycopg.Connection, repo_id: int, report: IndexReport) -> None:
    report.symbols = conn.execute(
        "select count(*) from symbols where repo_id = %s", (repo_id,)
    ).fetchone()[0]
    report.chunks = conn.execute(
        "select count(*) from chunks where repo_id = %s", (repo_id,)
    ).fetchone()[0]
    report.files_with_errors = conn.execute(
        "select count(*) from files where repo_id = %s and has_errors", (repo_id,)
    ).fetchone()[0]
    for kind, confidence, count in conn.execute(
        "select kind, confidence, count(*) from edges where repo_id = %s group by 1, 2",
        (repo_id,),
    ):
        report.edges[f"{kind}.{confidence}"] = count
