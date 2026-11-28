import psycopg
import typer

from atlas import __version__
from atlas.db import connect, migrate

app = typer.Typer(help="Atlas: codebase intelligence for large repositories.", no_args_is_help=True)
db_app = typer.Typer(help="Database housekeeping.", no_args_is_help=True)
app.add_typer(db_app, name="db")


def _connect() -> psycopg.Connection:
    try:
        return connect()
    except psycopg.OperationalError as exc:
        typer.secho(f"could not reach the database: {exc}".strip(), fg=typer.colors.RED, err=True)
        typer.secho("is it running? try `make up`", err=True)
        raise typer.Exit(1) from exc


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
