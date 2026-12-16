import time
from pathlib import Path

import psycopg
import typer

from atlas import __version__
from atlas.answer.claude import ClaudeGenerator, GeneratorError, cost
from atlas.answer.model import AMBIGUOUS, Answer
from atlas.answer.pipeline import build_answerer
from atlas.config import get_settings
from atlas.db import connect, migrate
from atlas.embedding import Embedder, EmbedderError, get_embedder
from atlas.embedding import store as embedding_store
from atlas.embedding.shared import SharedEmbedder
from atlas.eval import answers as answer_eval
from atlas.eval import benchmark as bench
from atlas.eval import impact as impact_eval
from atlas.eval import judge as judge_eval
from atlas.eval import mine, report
from atlas.eval.runner import Run, load_symbols, run_benchmark
from atlas.graph import impact as graph_impact
from atlas.graph import queries
from atlas.indexing import IndexReport, index_repo
from atlas.indexing.discover import NotAGitRepo
from atlas.indexing.indexer import RepoNameTaken
from atlas.retrieval import registry
from atlas.retrieval.documents import StaleIndex
from atlas.retrieval.text import is_test_path

app = typer.Typer(help="Atlas: codebase intelligence for large repositories.", no_args_is_help=True)
db_app = typer.Typer(help="Database housekeeping.", no_args_is_help=True)
app.add_typer(db_app, name="db")
eval_app = typer.Typer(
    help="Benchmarks: check them, run retrievers against them.", no_args_is_help=True
)
app.add_typer(eval_app, name="eval")

_REPO = typer.Option(None, "--repo", "-r", help="Repo name. Not needed when only one is indexed.")
_EMBEDDER = typer.Option(
    None,
    "--embedder",
    "-e",
    help="local:<model>, openai:<model> or hashing. Default: ATLAS_EMBEDDER.",
)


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
        f"  files       {r.files_seen} seen, {r.files_parsed} parsed, "
        f"{r.files_unchanged} unchanged, {r.files_removed} removed"
    )
    if r.files_with_errors:
        typer.echo(
            f"              {r.files_with_errors} with syntax errors (indexed as far as possible)"
        )
    typer.echo(f"  symbols     {r.symbols}")
    typer.echo(f"  chunks      {r.chunks}")
    if r.embeddings_kept:
        typer.echo(f"              {r.embeddings_kept} embeddings kept, their text is unchanged")
    for kind in ("imports", "inherits", "calls", "references"):
        parts = [
            f"{r.edges[f'{kind}.{level}']} {level}"
            for level in ("high", "medium", "low")
            if r.edges[f"{kind}.{level}"]
        ]
        total = sum(count for key, count in r.edges.items() if key.startswith(f"{kind}."))
        detail = f" ({', '.join(parts)})" if kind in ("calls", "references") and parts else ""
        typer.echo(f"  {kind:<11} {total} edges{detail}")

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


def _one_symbol(conn: psycopg.Connection, repo: str | None, symbol: str) -> queries.SymbolHit:
    """The single symbol a name refers to, or exit listing the candidates."""
    try:
        target = queries.get_repo(conn, repo)
    except LookupError as exc:
        raise _fail(str(exc)) from exc
    matches = queries.lookup_symbol(conn, target.id, symbol)
    if not matches:
        raise _fail(f"no symbol matches {symbol!r}, try `atlas symbols {symbol}`")
    # a property's getter and setter, or @overload variants, are one name in one
    # place. that is one thing to ask about, not an ambiguity
    same_thing = len({(m.qualified_name, m.path) for m in matches}) == 1
    if len(matches) > 1 and not same_thing:
        typer.secho(f"{symbol!r} matches more than one symbol:", err=True)
        for hit in matches[:20]:
            typer.echo(f"  {hit.kind:<8} {hit.qualified_name}  {hit.location}", err=True)
        raise typer.Exit(1)
    return matches[0]


@app.command()
def impact(
    symbol: str = typer.Argument(..., help="Qualified name, or the end of one: Client.send"),
    repo: str = _REPO,
    depth: int = typer.Option(2, "--depth", "-d", help="How many steps back to follow."),
    confidence: str = typer.Option(
        "medium", "--confidence", "-c", help="Weakest link to accept: high, medium or low."
    ),
) -> None:
    """Show what depends on a symbol, directly and through other code.

    For a class this includes whatever depends on its methods.
    """
    if confidence not in graph_impact.LEVELS:
        raise _fail(f"confidence must be one of: {', '.join(graph_impact.LEVELS)}")
    with _connect() as conn:
        found = _one_symbol(conn, repo, symbol)
        result = graph_impact.dependents(conn, found.id, depth=depth, min_confidence=confidence)

    typer.echo(f"{found.kind} {found.qualified_name}  {found.location}")
    if not result:
        typer.echo("  nothing in this repo depends on it, as far as the graph can tell")
        return
    for distance in range(1, depth + 1):
        level = [d for d in result if d.distance == distance]
        if not level:
            break
        typer.echo("direct:" if distance == 1 else f"{distance} steps away:")
        for d in level:
            how = {"calls": "calls", "imports": "imports", "inherits": "extends"}.get(
                d.kind, "uses"
            )
            via = "" if distance == 1 else f"  ({how} {d.via})"
            what = f"{how:<8}" if distance == 1 else ""
            typer.echo(
                f"  {d.confidence:<6} {what}{d.symbol.qualified_name}  {d.path}:{d.line}{via}"
            )
    files = len({d.path for d in result})
    tests = sum(1 for d in result if is_test_path(d.path))
    in_tests = f", {tests} in tests" if tests else ""
    typer.echo(
        f"{len(result)} symbol{'s' if len(result) != 1 else ''} in "
        f"{files} file{'s' if files != 1 else ''}{in_tests}"
    )


def _show_neighbours(symbol: str, repo: str | None, incoming: bool) -> None:
    with _connect() as conn:
        found = _one_symbol(conn, repo, symbol)
        lookup = queries.callers if incoming else queries.callees
        neighbours = lookup(conn, found.id)

    typer.echo(f"{found.kind} {found.qualified_name}  {found.location}")
    if not neighbours:
        typer.echo("  no callers found" if incoming else "  calls nothing in this repo")
        return
    typer.echo("called from:" if incoming else "calls:")
    for n in neighbours:
        typer.echo(f"  {n.confidence:<6} {n.symbol.qualified_name}  {n.path}:{n.line}")


def _build_embedder(spec: str | None) -> Embedder:
    settings = get_settings()
    return get_embedder(
        spec or settings.embedder,
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
    )


def _retrieval_context(
    conn: psycopg.Connection, repo_id: int, embedder: str | None
) -> registry.Context:
    return registry.Context(conn, repo_id, lambda: _build_embedder(embedder))


@app.command()
def embed(
    repo: str = _REPO,
    embedder: str = _EMBEDDER,
) -> None:
    """Compute embeddings for chunks that don't have one yet.

    Safe to stop and run again, it carries on where it left off.
    """
    with _connect() as conn:
        try:
            target = queries.get_repo(conn, repo)
            model = _build_embedder(embedder)
        except (LookupError, EmbedderError) as exc:
            raise _fail(str(exc)) from exc
        todo = embedding_store.pending(conn, target.id, model.name)
        if not todo:
            embedding_store.ensure_index(conn, target.id, model.name)
            typer.echo(f"{target.name}: every chunk already has an embedding from {model.name}")
            return
        typer.echo(f"{target.name}: embedding {todo} chunks with {model.name}")
        started = time.perf_counter()

        def progress(done: int, total: int) -> None:
            rate = done / (time.perf_counter() - started)
            typer.echo(f"  {done}/{total}  {rate:.0f} chunks/s", err=True)

        try:
            embedding_store.embed_repo(conn, target.id, model, progress)
        except EmbedderError as exc:
            raise _fail(str(exc)) from exc
    typer.echo(f"done in {time.perf_counter() - started:.0f}s")


@app.command()
def search(
    question: str = typer.Argument(..., help="What you are looking for, in plain words."),
    repo: str = _REPO,
    retriever: str = typer.Option("hybrid", "--retriever", "-R", help="How to search."),
    limit: int = typer.Option(10, "--limit", "-l"),
    embedder: str = _EMBEDDER,
) -> None:
    """Find the code that answers a question."""
    with _connect() as conn:
        try:
            target = queries.get_repo(conn, repo)
            built = registry.build(retriever, _retrieval_context(conn, target.id, embedder))
            hits = built.search(question, limit)
        except (LookupError, ValueError, EmbedderError, StaleIndex) as exc:
            raise _fail(str(exc)) from exc
        found = queries.symbols_by_id(conn, [h.symbol_id for h in hits])
    if not hits:
        typer.echo("nothing found")
    for hit in hits:
        symbol = found[hit.symbol_id]
        typer.echo(f"{symbol.kind:<8} {symbol.qualified_name}  {symbol.location}")


_MODEL = typer.Option(None, "--model", "-m", help="Claude model. Default: ATLAS_ANSWER_MODEL.")


def _build_generator(model: str | None) -> ClaudeGenerator:
    settings = get_settings()
    try:
        return ClaudeGenerator(
            model or settings.answer_model,
            api_key=settings.anthropic_api_key,
            effort=settings.answer_effort,
        )
    except GeneratorError as exc:
        raise _fail(str(exc)) from exc


@app.command()
def ask(
    question: str = typer.Argument(..., help="A question about the code, in plain words."),
    repo: str = _REPO,
    mode: str = typer.Option(
        "auto", "--mode", help="search, impact, or auto to let the question decide."
    ),
    model: str = _MODEL,
    retriever: str = typer.Option("hybrid", "--retriever", "-R", help="How to search."),
    embedder: str = _EMBEDDER,
) -> None:
    """Answer a question about the code, with citations that have been checked.

    "Where is X done" is answered from a search. "What depends on X" is
    answered from the call graph. Either way every file:line in the answer was
    verified against the repo, and statements that failed are left out.
    """
    generator = _build_generator(model)
    with _connect() as conn:
        try:
            target = queries.get_repo(conn, repo)
            answerer = build_answerer(
                _retrieval_context(conn, target.id, embedder),
                generator,
                retriever=retriever,
                min_similarity=get_settings().min_similarity,
            )
            answer = answerer.ask(question, mode)
        except (LookupError, ValueError, EmbedderError, StaleIndex, GeneratorError) as exc:
            raise _fail(str(exc)) from exc
    _print_answer(answer)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Address to listen on."),
    port: int = typer.Option(8000, "--port", "-p"),
) -> None:
    """Run the HTTP API. Interactive docs are at /docs.

    It listens on this machine only unless told otherwise. There is no login,
    and /ask spends money on every call, so don't put it on an open network.
    """
    import uvicorn

    uvicorn.run("atlas.api.app:create_app", factory=True, host=host, port=port)


def _print_answer(answer: Answer) -> None:
    if answer.target:
        direct = sum(1 for d in answer.dependents if d.distance == 1)
        typer.echo(
            f"{answer.target.kind} {answer.target.qualified_name}  {answer.target.location}\n"
            f"{direct} direct dependents, {len(answer.dependents)} within reach."
            " `atlas impact` lists them.\n"
        )
    if not answer.answered:
        typer.echo(f"No answer: {answer.detail}")
        if answer.reason == AMBIGUOUS:
            for hit in answer.candidates[:20]:
                typer.echo(f"  {hit.kind:<8} {hit.qualified_name}  {hit.location}")
        return
    if not answer.claims:
        typer.echo(answer.detail)
        return

    sources: list[str] = []
    labels: dict[str, str] = {}
    for claim in answer.claims:
        marks = []
        for citation in claim.citations:
            if citation.location not in sources:
                sources.append(citation.location)
                # the end of the qualified name is enough next to the path
                labels[citation.location] = ", ".join(
                    ".".join(name.split(".")[-2:]) for name in citation.symbols
                )
            marks.append(f"[{sources.index(citation.location) + 1}]")
        typer.echo(f"{claim.text} {''.join(marks)}")
        if claim.unsupported:
            names = ", ".join(claim.unsupported)
            typer.secho(f"  check this one: the cited lines do not mention {names}", fg="yellow")
    typer.echo("")
    for number, location in enumerate(sources, start=1):
        typer.echo(f"[{number}] {location}  {labels[location]}")
    typer.echo("")
    if answer.dropped:
        count = len(answer.dropped)
        typer.echo(
            f"{count} statement{'s' if count != 1 else ''} left out:"
            " the citation could not be verified."
        )
    if answer.detail:
        typer.echo(f"Not covered: {answer.detail}")
    if answer.fetched:
        names = ", ".join(".".join(e.qualified_name.split(".")[-2:]) for e in answer.fetched)
        typer.secho(f"Went back for code the first draft said was missing: {names}", dim=True)
    spent = cost(answer.model, answer.usage)
    price = f", ${spent:.3f}" if spent is not None else ""
    typer.secho(
        f"{answer.model}, {answer.usage.calls} call{'s' if answer.usage.calls != 1 else ''},"
        f" {answer.usage.input_tokens:,} tokens in, {answer.usage.output_tokens:,} out{price}",
        dim=True,
    )


_BENCHMARK = typer.Argument(..., help="Benchmark folder, e.g. benchmarks/django-5.1")
_SPLIT = typer.Option(
    None, "--split", "-s", help="Only show dev or test questions. Default: all of them."
)


def _open_benchmark(conn: psycopg.Connection, directory: Path, repo: str | None):
    """Load a benchmark and find the repo it belongs to, or exit with the reason."""
    try:
        loaded = bench.load_benchmark(directory)
        repo_id = bench.find_repo(conn, loaded, repo)
    except bench.BenchmarkError as exc:
        raise _fail(str(exc)) from exc
    gold, problems = bench.resolve_gold(conn, repo_id, loaded)
    return loaded, repo_id, gold, problems


@eval_app.command("check")
def eval_check(directory: Path = _BENCHMARK, repo: str = _REPO) -> None:
    """Make sure every gold answer exists and no question gives its answer away."""
    with _connect() as conn:
        loaded, _, _, problems = _open_benchmark(conn, directory, repo)
    for question in loaded.questions:
        for name in bench.leaked_names(question) if question.track == "curated" else []:
            problems.append(f"{question.id}: the question spells out {name.rsplit('.', 1)[-1]}")

    for track in loaded.tracks:
        questions = loaded.in_track(track.name)
        overlap = sum(bench.name_overlap(q) for q in questions) / max(len(questions), 1)
        golds = sum(len(q.gold) for q in questions)
        dev = len(loaded.in_track(track.name, "dev"))
        test = len(questions) - dev
        typer.echo(
            f"{track.name:<10} {len(questions):>3} questions ({dev} dev, {test} test),"
            f" {golds} gold symbols, {overlap:.0%} of answer-name words appear in the question"
        )
    if problems:
        for problem in problems:
            typer.secho(problem, fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    typer.echo("ok")


@eval_app.command("run")
def eval_run(
    directory: Path = _BENCHMARK,
    retriever: list[str] = typer.Option(
        None, "--retriever", "-R", help="Which to run. Repeatable. Default: all of them."
    ),
    track: str = typer.Option(None, "--track", "-t", help="Only this track."),
    split: str = _SPLIT,
    repo: str = _REPO,
    embedder: str = _EMBEDDER,
    save: bool = typer.Option(
        True, help="Write per-question results next to the benchmark. Skipped with --track."
    ),
    markdown: bool = typer.Option(False, "--markdown", help="Print tables as markdown."),
) -> None:
    """Score retrievers on a benchmark.

    Without -R this runs everything it can: the vector and hybrid retrievers
    are left out when the repo has no embeddings yet.
    """
    with _connect() as conn:
        loaded, repo_id, gold, problems = _open_benchmark(conn, directory, repo)
        if problems:
            for problem in problems:
                typer.secho(problem, fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        context = _retrieval_context(conn, repo_id, embedder)
        symbols_by_id = load_symbols(conn, repo_id)

        wanted = retriever
        if not wanted:
            wanted = list(registry.RETRIEVERS)
            spec = embedder or get_settings().embedder
            if embedding_store.dimensions_of(conn, repo_id, spec) is None:
                wanted = [name for name in wanted if name not in registry.NEEDS_EMBEDDINGS]
                typer.echo(f"no embeddings from {spec}, skipping vector and hybrid", err=True)

        runs = []
        for name in wanted:
            try:
                built = registry.build(name, context)
            except (ValueError, EmbedderError, StaleIndex) as exc:
                raise _fail(str(exc)) from exc
            runs.append(run_benchmark(loaded, gold, built, symbols_by_id, track))
            # a run over one track would overwrite the saved run of all of them
            if save and track is None:
                runs[-1].save(directory / "results" / f"{name}.json")

    table = report.markdown_table if markdown else report.text_table
    typer.echo(f"{loaded.name} at {loaded.commit[:10]}")
    for chosen in [track] if track else [t.name for t in loaded.tracks]:
        count = len(loaded.in_track(chosen, split))
        which = f"{chosen} {split}" if split else chosen
        for level, title in (("symbol", "right symbol"), ("file", "right file")):
            typer.echo(f"\n{which} ({count} questions), {title}. mean [95% interval]")
            typer.echo(table(runs, level, chosen, split))
    typer.echo("")
    for done in runs:
        typer.echo(f"{done.retriever}: {done.seconds_per_query * 1000:.0f} ms per question")


@eval_app.command("compare")
def eval_compare(
    directory: Path = _BENCHMARK,
    base: str = typer.Argument(..., help="Retriever to compare against."),
    other: str = typer.Argument(..., help="Retriever that is supposed to be better."),
    split: str = _SPLIT,
) -> None:
    """Paired difference between two saved runs, per track."""
    try:
        loaded = bench.load_benchmark(directory)
    except bench.BenchmarkError as exc:
        raise _fail(str(exc)) from exc
    runs = []
    for name in (base, other):
        path = directory / "results" / f"{name}.json"
        if not path.is_file():
            raise _fail(f"no saved run for {name!r}, run `atlas eval run` first")
        runs.append(Run.load(path))
    for track in loaded.tracks:
        which = f"{track.name} {split}" if split else track.name
        typer.echo(f"{which}: {other} minus {base}, mean [95% interval]")
        typer.echo(report.comparison(runs[0], runs[1], track.name, split))


@eval_app.command("sheet")
def eval_sheet(directory: Path = _BENCHMARK, repo: str = _REPO) -> None:
    """Write QUESTIONS.md: each question with a link to its gold answer."""
    with _connect() as conn:
        loaded, _, gold, problems = _open_benchmark(conn, directory, repo)
    if problems:
        raise _fail("\n".join(problems))
    target = directory / "QUESTIONS.md"
    target.write_text(report.question_sheet(loaded, gold))
    typer.echo(f"wrote {target}")


@eval_app.command("mine")
def eval_mine(
    directory: Path = _BENCHMARK,
    until: str = typer.Option(..., help="Branch or commit to read fixes up to."),
    since: str = typer.Option(None, help="Start point. Default: the benchmark's commit."),
    track: str = typer.Option("commits", help="Track whose file gets written."),
    repo: str = _REPO,
) -> None:
    """Build a track from fix commits made after the benchmark's commit.

    The history has to be available locally first, for a shallow clone:
    git fetch --shallow-exclude=<tag> origin <branch>
    """
    with _connect() as conn:
        loaded, repo_id, _, _ = _open_benchmark(conn, directory, repo)
        target = next((t for t in loaded.tracks if t.name == track), None)
        if target is None:
            raise _fail(f"benchmark.toml has no track called {track!r}")
        try:
            questions, stats = mine.mine_commits(conn, repo_id, since or loaded.commit, until)
        except mine.MiningError as exc:
            raise _fail(str(exc)) from exc
    mine.write_jsonl(directory / target.file, questions)
    for reason, count in stats.items():
        typer.echo(f"{count:>5}  {reason}")
    typer.echo(f"wrote {len(questions)} questions to {directory / target.file}")


@eval_app.command("impact-gold")
def eval_impact_gold(
    directory: Path = _BENCHMARK,
    sample: int = typer.Option(None, help="Ask about this many symbols, picked at random."),
    seed: int = typer.Option(0, help="Seed for the sample."),
    repo: str = _REPO,
) -> None:
    """Rebuild the impact gold file by asking a reference finder. Slow on big repos.

    jedi for a Python repo, the TypeScript language service for a TypeScript one.
    """
    with _connect() as conn:
        try:
            loaded = bench.load_benchmark(directory)
            repo_id = bench.find_repo(conn, loaded, repo)
            meta, _ = impact_eval.load_impact(directory)
        except (bench.BenchmarkError, KeyError, FileNotFoundError) as exc:
            raise _fail(f"{directory}: {exc}") from exc
        try:
            gold, skipped = impact_eval.build_gold(
                conn,
                repo_id,
                sample=sample,
                seed=seed,
                progress=lambda done, total: typer.echo(f"  {done}/{total}", err=True),
            )
        except impact_eval.GoldToolMissing as exc:
            raise _fail(str(exc)) from exc
    target = directory / meta["impact"]["file"]
    mine.write_jsonl(target, gold)
    references = sum(len(g["dependents"]) for g in gold)
    typer.echo(f"wrote {len(gold)} symbols with {references} dependents to {target}")
    if skipped:
        typer.secho(f"{len(skipped)} symbols skipped because the tool failed on them:", err=True)
        for name in skipped[:20]:
            typer.echo(f"  {name}", err=True)


@eval_app.command("impact")
def eval_impact(
    directory: Path = _BENCHMARK,
    by_decorator: bool = typer.Option(
        False,
        "--by-decorator",
        help="Split functions and methods by whether they are decorated, at the default setting.",
    ),
    repo: str = _REPO,
) -> None:
    """Compare Atlas' direct dependents with the ones the reference finder gave."""
    with _connect() as conn:
        try:
            loaded = bench.load_benchmark(directory)
            repo_id = bench.find_repo(conn, loaded, repo)
            _, targets = impact_eval.load_impact(directory)
        except (bench.BenchmarkError, KeyError, FileNotFoundError) as exc:
            raise _fail(f"{directory}: {exc}") from exc
        if by_decorator:
            _print_by_decorator(conn, repo_id, loaded.name, targets)
            return
        typer.echo(f"{loaded.name}: {len(targets)} symbols, mean [95% interval]")
        typer.echo(f"{'edges counted':<16} {'precision':<19} {'recall':<19}")
        for level, label in (("high", "high"), ("medium", "high + medium"), ("low", "all")):
            tallies = impact_eval.tally(conn, repo_id, targets, level)
            precision, recall = impact_eval.precision_recall(tallies)
            typer.echo(f"{label:<16} {_estimate(precision):<19} {_estimate(recall):<19}")
        typer.echo("")
        tallies = impact_eval.tally(conn, repo_id, targets, "low")
        for kind, plural in (
            ("function", "functions"),
            ("method", "methods"),
            ("class", "classes"),
            ("interface", "interfaces"),
            ("type", "types"),
            ("enum", "enums"),
        ):
            rows = [t for t in tallies if t.kind == kind]
            if not rows:
                continue
            precision, recall = impact_eval.precision_recall(rows)
            typer.echo(
                f"{plural:<10} {len(rows):>5}  precision {precision.mean:.2f}"
                f"  recall {recall.mean:.2f}"
            )


def _print_by_decorator(conn, repo_id: int, name: str, targets: list) -> None:
    groups = impact_eval.decoration_groups(conn, repo_id, targets)
    tallies = impact_eval.tally(conn, repo_id, targets, "medium")
    typer.echo(f"{name}: functions and methods by decorator, high + medium edges")
    for group in impact_eval.DECORATION_GROUPS:
        rows = [t for t, g in zip(tallies, groups, strict=True) if g == group]
        if not rows:
            continue
        # counts and not just ratios, so that two repositories can be added up
        both, expected, predicted = (
            sum(getattr(t, count) for t in rows) for count in ("both", "expected", "predicted")
        )
        typer.echo(
            f"{group:<16} {len(rows):>4}"
            f"  precision {_share(both, predicted)}  recall {_share(both, expected)}"
        )


def _share(part: int, whole: int) -> str:
    ratio = f"{part / whole:.2f}" if whole else "-"
    return f"{ratio:<4} {f'({part} of {whole})':<15}"


def _estimate(value) -> str:
    return f"{value.mean:.2f} [{value.low:.2f}, {value.high:.2f}]"


def _answers_file(directory: Path, model: str, fetch: bool = True) -> Path:
    # a run without the fetch step is kept next to the usual one, for comparing
    name = model if fetch else f"{model}.no-fetch"
    return directory / "results" / "answers" / f"{name}.json"


_FETCH = typer.Option(
    True,
    "--fetch/--no-fetch",
    help="Whether code a first draft says is missing is fetched. Off is saved as a separate run.",
)


@eval_app.command("answers")
def eval_answers(
    directory: Path = _BENCHMARK,
    track: list[str] = typer.Option(
        None,
        "--track",
        "-t",
        help="Which questions to ask: a track of the benchmark, unanswerable, or impact."
        " Repeatable. Default: curated and unanswerable.",
    ),
    split: str = _SPLIT,
    model: str = _MODEL,
    retriever: str = typer.Option("hybrid", "--retriever", "-R", help="How to search."),
    limit: int = typer.Option(None, "--limit", "-l", help="Stop after this many questions."),
    workers: int = typer.Option(4, "--workers", "-w", help="Questions asked at the same time."),
    fresh: bool = typer.Option(False, "--fresh", help="Ask again what a saved run already has."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask before spending money."),
    fetch: bool = _FETCH,
    repo: str = _REPO,
    embedder: str = _EMBEDDER,
) -> None:
    """Ask the benchmark's questions for real and score the answers.

    This calls the Claude API for every question, so it costs money. A run is
    saved after each answer and picked up where it stopped.
    """
    generator = _build_generator(model)
    tracks = track or ["curated", answer_eval.UNANSWERABLE]
    with _connect() as conn:
        loaded, repo_id, gold, problems = _open_benchmark(conn, directory, repo)
        if problems:
            for problem in problems:
                typer.secho(problem, fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        items = answer_eval.items_of(loaded, gold, tracks, split)
        lines = answer_eval.gold_lines(conn, items)
        shared = SharedEmbedder(lambda: _build_embedder(embedder))
        try:
            # fails here, before any money is spent, if the repo has no embeddings
            context = registry.Context(conn, repo_id, shared.get)
            build_answerer(context, generator, retriever)
        except (ValueError, EmbedderError, StaleIndex) as exc:
            raise _fail(str(exc)) from exc

    path = _answers_file(directory, generator.name, fetch)
    run = answer_eval.AnswerRun(loaded.name, loaded.commit, generator.name, retriever)
    if path.is_file():
        run = answer_eval.AnswerRun.load(path)
    wanted = {item.id for item in items}
    if fresh:
        run.records = [r for r in run.records if r.id not in wanted]
    done = {r.id for r in run.records}
    todo = [item for item in items if item.id not in done][:limit]
    if todo:
        estimate = answer_eval.estimated_cost(generator.name, len(todo))
        about = f", about ${estimate:.2f}" if estimate is not None else ""
        typer.echo(f"{len(todo)} questions to ask {generator.name}{about}")
        if not yes:
            typer.confirm("Go ahead?", abort=True)

    opened: list[psycopg.Connection] = []
    min_similarity = get_settings().min_similarity

    def make_answerer():
        conn = _connect()
        opened.append(conn)
        context = registry.Context(conn, repo_id, shared.get)
        return build_answerer(context, generator, retriever, min_similarity, fetch_missing=fetch)

    def on_done(record: answer_eval.Record) -> None:
        run.records.append(record)
        run.save(path)
        typer.echo(f"  {len(run.records) - len(done):>3}/{len(todo)}  {record.id}: {record.status}")

    try:
        answer_eval.run_answers(make_answerer, todo, lines, workers, on_done)
    except GeneratorError as exc:
        raise _fail(f"{exc}\nwhat finished is saved, run the command again to continue") from exc
    finally:
        for conn in opened:
            conn.close()

    shown = answer_eval.AnswerRun(run.benchmark, run.commit, run.model, run.retriever)
    shown.records = [r for r in run.records if r.id in wanted]
    typer.echo(f"\n{loaded.name} at {loaded.commit[:10]}, {run.model}, {run.retriever}\n")
    typer.echo(answer_eval.report(shown, split))


def _judged_file(answers: Path, model: str) -> Path:
    return answers.with_name(f"{model}.judged.json")


@eval_app.command("answers-report")
def eval_answers_report(
    directory: Path = _BENCHMARK, model: str = _MODEL, split: str = _SPLIT, fetch: bool = _FETCH
) -> None:
    """Print the numbers of a saved answer run, and the judge's if it was judged. Costs nothing."""
    name = model or get_settings().answer_model
    path = _answers_file(directory, name, fetch)
    if not path.is_file():
        raise _fail(f"no saved answers from {name}, run `atlas eval answers` first")
    run = answer_eval.AnswerRun.load(path)
    typer.echo(f"{run.benchmark} at {run.commit[:10]}, {run.model}, {run.retriever}\n")
    typer.echo(answer_eval.report(run, split))
    graded = _judged_file(path, name)
    if graded.is_file():
        judge, judged = judge_eval.load(graded)
        selected = run.select(split=split)
        tracks = {r.id: r.track for r in selected}
        # an answer that was asked again since has new statements, and the old
        # verdicts say nothing about those
        current = {(r.id, i, c["text"]) for r in selected for i, c in enumerate(r.claims)}
        judged = [j for j in judged if (j.id, j.statement, j.text) in current]
        if judged:
            typer.echo(f"\nstatements against the lines they cite, graded by {judge}")
            typer.echo(judge_eval.report(judged, tracks))
            if len(judged) < len(current):
                typer.echo(f"{len(current) - len(judged)} statements have not been judged")


@eval_app.command("judge")
def eval_judge(
    directory: Path = _BENCHMARK,
    model: str = _MODEL,
    judge: str = typer.Option(None, "--judge", "-j", help="Model that grades. Default: --model."),
    split: str = _SPLIT,
    workers: int = typer.Option(4, "--workers", "-w"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Don't ask before spending money."),
    repo: str = _REPO,
) -> None:
    """Have a model check each statement of a saved run against the lines it cites."""
    name = model or get_settings().answer_model
    path = _answers_file(directory, name)
    if not path.is_file():
        raise _fail(f"no saved answers from {name}, run `atlas eval answers` first")
    run = answer_eval.AnswerRun.load(path)
    selected = run.select(split=split)
    records = [r for r in selected if r.claims]
    statements = sum(len(r.claims) for r in records)
    grader = _build_generator(judge or name)
    typer.echo(f"{statements} statements for {grader.name} to check")
    if not yes:
        typer.confirm("Go ahead?", abort=True)
    with _connect() as conn:
        try:
            loaded = bench.load_benchmark(directory)
            repo_id = bench.find_repo(conn, loaded, repo)
            judged, usage = judge_eval.judge_records(conn, repo_id, grader, records, workers)
        except (bench.BenchmarkError, GeneratorError) as exc:
            raise _fail(str(exc)) from exc
    judge_eval.save(_judged_file(path, name), grader.name, judged, {r.id for r in selected})
    typer.echo(judge_eval.report(judged, {r.id: r.track for r in records}))
    spent = cost(grader.name, usage)
    if spent is not None:
        typer.echo(f"{usage.calls} calls, ${spent:.2f}")
