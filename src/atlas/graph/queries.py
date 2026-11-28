"""Read-side helpers for poking at the indexed graph."""

from dataclasses import dataclass

import psycopg


@dataclass(slots=True)
class Repo:
    id: int
    name: str
    root_path: str
    head_commit: str | None


@dataclass(slots=True)
class SymbolHit:
    id: int
    kind: str
    qualified_name: str
    path: str
    start_line: int
    end_line: int
    signature: str | None

    @property
    def location(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"


@dataclass(slots=True)
class Neighbour:
    """The symbol on the other end of an edge, and where the edge was written."""

    symbol: SymbolHit
    path: str
    line: int
    confidence: str


_SYMBOL_COLUMNS = "s.id, s.kind, s.qualified_name, f.path, s.start_line, s.end_line, s.signature"


def list_repos(conn: psycopg.Connection) -> list[Repo]:
    rows = conn.execute("select id, name, root_path, head_commit from repos order by name")
    return [Repo(*row) for row in rows]


def get_repo(conn: psycopg.Connection, name: str | None = None) -> Repo:
    repos = list_repos(conn)
    if not repos:
        raise LookupError("nothing is indexed yet, run `atlas index <path>` first")
    if name is None:
        if len(repos) == 1:
            return repos[0]
        names = ", ".join(r.name for r in repos)
        raise LookupError(f"more than one repo is indexed, pick one with --repo ({names})")
    for repo in repos:
        if repo.name == name:
            return repo
    raise LookupError(f"no repo called {name!r}")


def find_symbols(
    conn: psycopg.Connection, repo_id: int, text: str, kind: str | None = None, limit: int = 25
) -> list[SymbolHit]:
    """Substring search on names. Exact name matches come first."""
    rows = conn.execute(
        f"""
        select {_SYMBOL_COLUMNS}
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %(repo)s
          and s.qualified_name ilike %(pattern)s
          and (%(kind)s::text is null or s.kind = %(kind)s)
        order by (lower(s.name) = lower(%(text)s)) desc,
                 (s.name ilike %(pattern)s) desc,
                 length(s.qualified_name),
                 s.qualified_name
        limit %(limit)s
        """,
        {
            "repo": repo_id,
            "text": text,
            "pattern": f"%{_escape(text)}%",
            "kind": kind,
            "limit": limit,
        },
    )
    return [SymbolHit(*row) for row in rows]


def lookup_symbol(conn: psycopg.Connection, repo_id: int, ref: str) -> list[SymbolHit]:
    """Find the symbol someone means by `ref`.

    Tries the full qualified name, then a dotted suffix of it (Client.send),
    so people don't have to type the whole module path.
    """
    for condition, value in (
        ("s.qualified_name = %(value)s", ref),
        ("s.qualified_name like %(value)s", f"%.{_escape(ref)}"),
    ):
        rows = conn.execute(
            f"""
            select {_SYMBOL_COLUMNS}
            from symbols s join files f on f.id = s.file_id
            where s.repo_id = %(repo)s and {condition}
            order by s.qualified_name, f.path, s.start_line
            """,
            {"repo": repo_id, "value": value},
        ).fetchall()
        if rows:
            return [SymbolHit(*row) for row in rows]
    return []


def symbols_by_id(conn: psycopg.Connection, symbol_ids: list[int]) -> dict[int, SymbolHit]:
    rows = conn.execute(
        f"""
        select {_SYMBOL_COLUMNS}
        from symbols s join files f on f.id = s.file_id
        where s.id = any(%s)
        """,
        (symbol_ids,),
    )
    return {row[0]: SymbolHit(*row) for row in rows}


def callers(conn: psycopg.Connection, symbol_id: int) -> list[Neighbour]:
    return _neighbours(conn, symbol_id, here="dst_id", there="src_id")


def callees(conn: psycopg.Connection, symbol_id: int) -> list[Neighbour]:
    return _neighbours(conn, symbol_id, here="src_id", there="dst_id")


def _neighbours(conn: psycopg.Connection, symbol_id: int, here: str, there: str) -> list[Neighbour]:
    # the line of a call is always in the file of the caller
    rows = conn.execute(
        f"""
        select {_SYMBOL_COLUMNS}, cf.path, e.line, e.confidence
        from edges e
        join symbols s on s.id = e.{there}
        join files f on f.id = s.file_id
        join symbols caller on caller.id = e.src_id
        join files cf on cf.id = caller.file_id
        where e.{here} = %s and e.kind = 'calls'
        order by array_position(array['high', 'medium', 'low'], e.confidence), cf.path, e.line
        """,
        (symbol_id,),
    )
    return [Neighbour(SymbolHit(*row[:7]), *row[7:]) for row in rows]


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
