from pathlib import Path

import psycopg
import typer

from atlas import __version__
from atlas.db import connect, migrate
from atlas.graph import queries
from atlas.indexing import IndexReport, index_repo
from atlas.indexing.discover import NotAGitRepo
from atlas.indexing.indexer import RepoNameTaken

app = typer.Typer(help="Atlas: codebase intelligence for large repositories.", no_args_is_help=True)
db_app = typer.Typer(help="Database housekeeping.", no_args_is_help=True)
app.add_typer(db_app, name="db")

_REPO = typer.Option(None, "--repo", "-r", help="Repo name. Not needed when only one is indexed.")


def _connect() -> psycopg.Connection:
    try:
        return connect()
    except psycopg.OperationalError as exc:
        typer.secho(f"could not reach the database: {exc}".strip(), fg=typer.colors.RED, err=True)
        typer.secho("is it running? try `make up`", err=True)
        raise typer.Exit(1) from exc


def _fail(message: str) -> typer.Exit:
    typer.secho(message, fg=typer.colors.RED, err=True)
    return typer.Exit(1)


@app.command()
def version() -> None:
    """Print the installed version."""
    typer.echo(__version__)


@db_app.command("migrate")
def db_migrate() -> None:
    """Apply any migrations that haven't run yet."""
    with _connect() as conn:
        applied = migrate.apply_pending(conn)
    if not applied:
        typer.echo("nothing to do, schema is up to date")
        return
    for m in applied:
        typer.echo(f"applied {m.version:04d}_{m.name}")


@db_app.command("status")
def db_status() -> None:
    """Show which migrations are applied and which are pending."""
    with _connect() as conn:
        done = migrate.applied_versions(conn)
    for m in migrate.discover():
        state = "applied" if m.version in done else "pending"
        typer.echo(f"{m.version:04d}_{m.name}  {state}")


@app.command()
def index(
    path: Path = typer.Argument(..., help="Path to a git repository, or a folder inside one."),
    name: str = typer.Option(None, "--name", "-n", help="Name to index it under."),
    jobs: int = typer.Option(None, "--jobs", "-j", help="Parser processes. Default: automatic."),
) -> None:
    """Parse a repository and build its symbol graph.

    Running it again only re-parses files whose content changed.
    """
    if not path.is_dir():
        raise _fail(f"{path} is not a directory")
    with _connect() as conn:
        migrate.apply_pending(conn)
        try:
            report = index_repo(conn, path, name=name, jobs=jobs)
        except (NotAGitRepo, RepoNameTaken) as exc:
            raise _fail(str(exc)) from exc
    _print_report(report)


def _print_report(r: IndexReport) -> None:
    typer.echo(f"{r.repo}: indexed in {r.seconds:.1f}s")
    typer.echo(
        f"  files    {r.files_seen} seen, {r.files_parsed} parsed, "
        f"{r.files_unchanged} unchanged, {r.files_removed} removed"
    )
    if r.files_with_errors:
        typer.echo(
            f"           {r.files_with_errors} with syntax errors (indexed as far as possible)"
        )
    typer.echo(f"  symbols  {r.symbols}")
    for kind in ("imports", "inherits", "calls"):
        parts = [
            f"{r.edges[f'{kind}.{level}']} {level}"
            for level in ("high", "medium", "low")
            if r.edges[f"{kind}.{level}"]
        ]
        total = sum(count for key, count in r.edges.items() if key.startswith(f"{kind}."))
        detail = f" ({', '.join(parts)})" if kind == "calls" and parts else ""
        typer.echo(f"  {kind:<8} {total} edges{detail}")

    calls = {k.split(".", 1)[1]: v for k, v in r.outcomes.items() if k.startswith("calls.")}
    if calls:
        total = sum(calls.values())
        in_repo = calls.get("high", 0) + calls.get("medium", 0) + calls.get("low", 0)
        typer.echo(
            f"  call sites  {total}: {in_repo} linked to code in this repo, "
            f"{calls.get('external', 0)} external, "
            f"{calls.get('ambiguous', 0)} ambiguous, "
            f"{calls.get('unresolved', 0)} unresolved"
        )


@app.command()
def repos() -> None:
    """List indexed repositories."""
    with _connect() as conn:
        found = queries.list_repos(conn)
    if not found:
        typer.echo("nothing indexed yet")
    for repo in found:
        commit = repo.head_commit[:10] if repo.head_commit else "no commits"
        typer.echo(f"{repo.name}  {commit}  {repo.root_path}")


@app.command()
def symbols(
    text: str = typer.Argument(..., help="Part of a symbol name."),
    repo: str = _REPO,
    kind: str = typer.Option(None, "--kind", "-k", help="module, class, function or method."),
    limit: int = typer.Option(25, "--limit", "-l"),
) -> None:
    """Search symbols by name."""
    with _connect() as conn:
        try:
            target = queries.get_repo(conn, repo)
        except LookupError as exc:
            raise _fail(str(exc)) from exc
        hits = queries.find_symbols(conn, target.id, text, kind=kind, limit=limit)
    if not hits:
        typer.echo("no matches")
    for hit in hits:
        typer.echo(f"{hit.kind:<8} {hit.qualified_name}  {hit.location}")


@app.command()
def callers(
    symbol: str = typer.Argument(..., help="Qualified name, or the end of one: Client.send"),
    repo: str = _REPO,
) -> None:
    """Show what calls a function, method or class."""
    _show_neighbours(symbol, repo, incoming=True)


@app.command()
def callees(
    symbol: str = typer.Argument(..., help="Qualified name, or the end of one: Client.send"),
    repo: str = _REPO,
) -> None:
    """Show what a function, method or class calls."""
    _show_neighbours(symbol, repo, incoming=False)


def _show_neighbours(symbol: str, repo: str | None, incoming: bool) -> None:
    with _connect() as conn:
        try:
            target = queries.get_repo(conn, repo)
        except LookupError as exc:
            raise _fail(str(exc)) from exc
        matches = queries.lookup_symbol(conn, target.id, symbol)
        if not matches:
            raise _fail(f"no symbol matches {symbol!r}, try `atlas symbols {symbol}`")
        if len(matches) > 1:
            typer.secho(f"{symbol!r} matches more than one symbol:", err=True)
            for hit in matches[:20]:
                typer.echo(f"  {hit.kind:<8} {hit.qualified_name}  {hit.location}", err=True)
            raise typer.Exit(1)
        found = matches[0]
        lookup = queries.callers if incoming else queries.callees
        neighbours = lookup(conn, found.id)

    typer.echo(f"{found.kind} {found.qualified_name}  {found.location}")
    if not neighbours:
        typer.echo("  no callers found" if incoming else "  calls nothing in this repo")
        return
    typer.echo("called from:" if incoming else "calls:")
    for n in neighbours:
        typer.echo(f"  {n.confidence:<6} {n.symbol.qualified_name}  {n.path}:{n.line}")
