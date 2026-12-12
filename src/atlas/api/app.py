"""The FastAPI app.

Handlers are plain functions, so each request runs on a worker thread with a
database connection of its own from the pool. The embedding model and the
Claude client are shared and built the first time they are needed, which lets
the server start, and search by keyword, without either.
"""

import asyncio
import hmac
import ipaddress
import json
import queue
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, suppress

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from psycopg_pool import ConnectionPool, PoolTimeout

from atlas import __version__
from atlas.answer.claude import ClaudeGenerator, Generator, GeneratorError
from atlas.answer.model import Answer, Usage
from atlas.answer.pipeline import CHECKED, FETCHED, RETRIEVED, ROUTED, WRITING, build_answerer
from atlas.answer.verify import clean_path, has_problems, known_files
from atlas.api import schemas as out
from atlas.api.limits import CLONE_SECONDS, Demo, OverLimit, TooLong
from atlas.api.manage import Busy, Invalid, Job, Manager, _new_id
from atlas.api.turnstile import verifier
from atlas.config import Settings, get_settings
from atlas.embedding import Embedder, EmbedderError, get_embedder
from atlas.embedding.shared import SharedEmbedder
from atlas.graph import impact as graph_impact
from atlas.graph import queries
from atlas.retrieval import registry
from atlas.retrieval.documents import StaleIndex
from atlas.retrieval.text import is_test_path

# the most lines /source hands back in one go
MAX_SOURCE_LINES = 400
# seconds between looks at whether a stream has an event to send or a reader left
STREAM_POLL = 0.05
# seconds a kept answer takes to replay, spread over its steps so they tick
# by one at a time as they did when it was made
REPLAY_SECONDS = 2.0
# stops nginx and friends from holding events back
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class _Stopped(Exception):
    """Whoever asked is no longer listening, so the answer is given up on."""


class NoSuchRepo(Exception):
    pass


class NotReady(Exception):
    """The request is fine but something it needs is not set up."""


class _Front:
    """In front of every request: the proxy's secret, then the base path.

    Plain ASGI rather than Starlette's middleware class, which gets in the way
    of streaming and of noticing that a reader has gone.
    """

    def __init__(self, app, base: str, secret: str | None) -> None:
        self.app = app
        # /atlas, whether it was written atlas, /atlas or /atlas/
        self.base = f"/{base.strip('/')}" if base.strip("/") else ""
        self.secret = secret.encode() if secret else None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if self.secret is not None:
            sent = dict(scope["headers"]).get(b"x-atlas-proxy", b"")
            if not hmac.compare_digest(sent, self.secret):
                reply = JSONResponse({"detail": "not reachable this way"}, status_code=403)
                await reply(scope, receive, send)
                return
        path = scope["path"]
        if self.base and path == self.base:
            # the page's own links are relative to the folder, so it needs the slash
            query = scope.get("query_string", b"").decode()
            target = f"{self.base}/" + (f"?{query}" if query else "")
            await Response(status_code=308, headers={"Location": target})(scope, receive, send)
            return
        if self.base and path.startswith(f"{self.base}/"):
            scope = {**scope, "path": path[len(self.base) :]}
        await self.app(scope, receive, send)


class _Run:
    """One question on its way through the pipeline: the events it gave and
    the answer so far, which carries what it used of the model."""

    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []
        self.answer: Answer | None = None

    def note(self, stage: str, so_far: Answer) -> tuple[str, dict]:
        self.answer = so_far
        event = (stage, _stage(stage, so_far))
        self.events.append(event)
        return event

    def finish(self, answer: Answer) -> tuple[str, dict]:
        self.answer = answer
        event = ("answer", out.AnswerOut.of(answer).model_dump())
        self.events.append(event)
        return event

    @property
    def usage(self) -> Usage:
        return self.answer.usage if self.answer else Usage()


def create_app(
    settings: Settings | None = None,
    make_generator: Callable[[str], Generator] | None = None,
    make_embedder: Callable[[], Embedder] | None = None,
    verify_person: Callable[[str, str], bool] | None = None,
) -> FastAPI:
    """Build the app. The factories and the Turnstile check are there so tests
    can swap the models and Cloudflare out."""
    settings = settings or get_settings()

    def default_embedder() -> Embedder:
        return get_embedder(
            settings.embedder,
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
        )

    def default_generator(model: str) -> Generator:
        return ClaudeGenerator(
            model, api_key=settings.anthropic_api_key, effort=settings.answer_effort
        )

    embedder = SharedEmbedder(make_embedder or default_embedder)
    demo: Demo | None = None
    manager_ready: list[Manager] = []
    build_generator = make_generator or default_generator
    generators: dict[str, Generator] = {}
    generators_lock = threading.Lock()

    pool = ConnectionPool(
        settings.database_url,
        min_size=1,
        max_size=settings.api_pool_size,
        kwargs={"autocommit": True},
        timeout=5,
        open=False,
    )
    if settings.demo:
        demo = Demo(settings, pool)
    # Turnstile, in demo mode with both keys set
    person_check: Callable[[str, str], bool] | None = None
    if demo and settings.turnstile_site_key and settings.turnstile_secret:
        person_check = verify_person or verifier(settings.turnstile_secret)

    def warm_up() -> None:
        # if it can't load, the request that needs it will say why
        with suppress(Exception):
            embedder.get()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # don't wait for the database here: /health should be able to say it is down
        pool.open(wait=False)
        # a local embedding model takes ten seconds to load. better now than
        # during somebody's first search
        threading.Thread(target=warm_up, daemon=True).start()
        yield
        pool.close()

    app = FastAPI(
        title="Atlas",
        version=__version__,
        summary="Find your way around a codebase: search, dependents, and checked answers.",
        lifespan=lifespan,
    )
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "DELETE"],
            allow_headers=["*"],
        )

    # -- what handlers share -------------------------------------------------

    def connection() -> Iterator[psycopg.Connection]:
        with pool.connection() as conn:
            yield conn

    def find_repo(conn: psycopg.Connection, name: str) -> queries.Repo:
        try:
            return queries.get_repo(conn, name)
        except LookupError as exc:
            raise NoSuchRepo(str(exc)) from exc

    def manager() -> Manager:
        if not manager_ready:
            manager_ready.append(Manager(pool, embedder.get, settings.clone_dir))
        return manager_ready[0]

    def from_this_machine(request: Request) -> None:
        """Changing which repos are indexed reads folders and runs git, so only
        a person at this machine may do it.

        The caller must be on a loopback address and the page must have been
        loaded from a local name, which stops another site the browser has open
        reaching in, by DNS rebinding among other ways. A POST must be JSON,
        which a plain form on another site cannot send without CORS allowing it.
        """
        if not settings.manage_repos or demo:
            raise HTTPException(403, "adding and removing repositories is switched off here")
        try:
            caller = ipaddress.ip_address(request.client.host if request.client else "")
            local = caller.is_loopback
        except ValueError:
            local = False
        if not local or request.url.hostname not in ("127.0.0.1", "localhost", "::1"):
            raise HTTPException(403, "repositories can only be added or removed from this machine")
        kind = request.headers.get("content-type", "")
        if request.method == "POST" and not kind.startswith("application/json"):
            raise HTTPException(415, "send JSON")

    def json_only(request: Request) -> None:
        kind = request.headers.get("content-type", "")
        if request.method == "POST" and not kind.startswith("application/json"):
            raise HTTPException(415, "send JSON")

    def may_add(request: Request) -> None:
        """In demo mode anyone may add a public GitHub repo, within limits."""
        if demo and demo.adding:
            json_only(request)
        else:
            from_this_machine(request)

    def may_stop(request: Request, job_id: str) -> None:
        """In demo mode a visitor may stop a job they started."""
        if demo:
            with suppress(LookupError):
                if manager().job(job_id).visitor == demo.visitor(request):
                    return
        from_this_machine(request)

    def sweep() -> None:
        """Drop the repos visitors added that have had their time."""
        if demo:
            for repo in demo.expired():
                with suppress(Busy):
                    manager().remove(repo)

    def a_person(request: Request) -> None:
        """With Turnstile on, the request must carry a token that passes."""
        if person_check and demo:
            token = request.headers.get("x-turnstile-token", "")
            if not person_check(token, demo.visitor(request)):
                raise HTTPException(403, "Atlas couldn't confirm you're a person. Try again.")

    def demo_add(request: Request, body: out.AddRepoIn) -> Job:
        assert demo
        if body.path:
            raise Invalid("Paste a GitHub link. Folders on the server cannot be added here.")
        a_person(request)
        who = demo.visitor(request)
        sweep()
        name, url = demo.github(body.url or "")
        with pool.connection() as conn:
            existing = next((r for r in queries.list_repos(conn) if r.name == name), None)
        if existing:
            # somebody added it already. it is free to share
            demo.own(existing.id, who)
            job = Job(_new_id(), "add", name, url, True, state="done", stage="embedding")
            job.detail = f"{name} was already added. It is ready to use."
            with pool.connection() as conn:
                job.files, job.symbols = conn.execute(
                    "select (select count(*) from files where repo_id = %s),"
                    " (select count(*) from symbols where repo_id = %s)",
                    (existing.id, existing.id),
                ).fetchone()
            job.finished = time.time()
            return job
        if demo.added() >= demo.max_repos:
            raise Busy(
                f"The demo holds {demo.max_repos} added repositories at a time. Try again later."
            )
        demo.adds.take(who)

        def indexed(job: Job) -> None:
            with pool.connection() as conn:
                demo.own(queries.get_repo(conn, job.repo).id, who)

        def ended(job: Job) -> None:
            # an add that never reached the index does not count
            if job.files is None:
                demo.adds.give_back(who)

        try:
            return manager().add_url(
                url,
                name,
                True,
                visitor=who,
                max_files=demo.max_files,
                deadline=time.time() + CLONE_SECONDS,
                on_indexed=indexed,
                on_end=ended,
            )
        except Busy as exc:
            demo.adds.give_back(who)
            if any(job.state == "running" for job in manager().jobs()):
                raise Busy("Another repository is being added. Try again in a minute.") from exc
            raise Busy(f"{name} cannot be added right now.") from exc
        except Exception:
            demo.adds.give_back(who)
            raise

    def generator_for(model: str | None) -> Generator:
        name = model or settings.answer_model
        with generators_lock:
            if name not in generators:
                generators[name] = build_generator(name)
            return generators[name]

    def answerer_for(conn: psycopg.Connection, repo: queries.Repo, retriever: str):
        try:
            generator = generator_for(None)
        except GeneratorError as exc:
            raise NotReady(str(exc)) from exc
        context = registry.Context(conn, repo.id, embedder.get)
        try:
            return build_answerer(
                context,
                generator,
                retriever=retriever,
                min_similarity=settings.min_similarity,
                max_calls=demo.max_calls if demo else None,
            )
        except (EmbedderError, StaleIndex) as exc:
            raise NotReady(str(exc)) from exc

    # -- errors --------------------------------------------------------------

    @app.exception_handler(NoSuchRepo)
    def no_such_repo(request: Request, exc: NoSuchRepo):
        return JSONResponse({"detail": str(exc)}, status_code=404)

    @app.exception_handler(NotReady)
    @app.exception_handler(EmbedderError)
    @app.exception_handler(StaleIndex)
    def not_ready(request: Request, exc: Exception):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @app.exception_handler(GeneratorError)
    def model_failed(request: Request, exc: GeneratorError):
        return JSONResponse({"detail": str(exc)}, status_code=502)

    @app.exception_handler(Invalid)
    def invalid(request: Request, exc: Invalid):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(OverLimit)
    def over_limit(request: Request, exc: OverLimit):
        return JSONResponse({"detail": str(exc)}, status_code=429)

    @app.exception_handler(TooLong)
    def too_long(request: Request, exc: TooLong):
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(Busy)
    def busy(request: Request, exc: Busy):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(psycopg.OperationalError)
    def no_database(request: Request, exc: Exception):
        return JSONResponse({"detail": "could not reach the database"}, status_code=503)

    problems = {
        404: {"model": out.Problem},
        503: {"model": out.Problem, "description": "The database or a model is not available"},
    }

    # -- routes --------------------------------------------------------------

    @app.get("/health")
    def health() -> dict:
        """Whether the server is up and can reach its database."""
        try:
            with pool.connection(timeout=2) as conn:
                conn.execute("select 1")
            database = "ok"
        except (PoolTimeout, psycopg.OperationalError):
            database = "unreachable"
        status = "ok" if database == "ok" else "degraded"
        return {"status": status, "database": database, "version": __version__}

    @app.get("/limits")
    def limits(request: Request) -> out.LimitsOut:
        """What this server allows. In demo mode, how many questions the caller has left."""
        if demo is None:
            manage = settings.manage_repos
            return out.LimitsOut(
                demo=False, manage_repos=manage, add_repos=manage, add_paths=manage
            )
        who = demo.visitor(request)
        hour, today = demo.visitors.left(who)
        return out.LimitsOut(
            demo=True,
            manage_repos=False,
            add_repos=demo.adding,
            add_paths=False,
            asks_left_hour=hour,
            asks_left_today=today,
            budget_reached=demo.budget.reached(),
            max_question=demo.max_question,
            adds_left_today=demo.adds.left(who)[1] if demo.adding else 0,
            repo_hours=demo.repo_hours,
            max_repo_mb=demo.max_repo_mb,
            turnstile_site_key=settings.turnstile_site_key if person_check else None,
        )

    @app.get("/repos")
    def repos(
        request: Request, conn: psycopg.Connection = Depends(connection)
    ) -> list[out.RepoOut]:
        """Every indexed repository. In demo mode, without those other visitors added."""
        sweep()
        hidden = demo.hidden(demo.visitor(request)) if demo else set()
        counts = {
            repo_id: (files, symbols, chunks)
            for repo_id, files, symbols, chunks in conn.execute(
                "select r.id,"
                " (select count(*) from files f where f.repo_id = r.id),"
                " (select count(*) from symbols s where s.repo_id = r.id),"
                " (select count(*) from chunks c where c.repo_id = r.id)"
                " from repos r"
            )
        }
        models: dict[int, list[str]] = {}
        for repo_id, model, vectors in conn.execute(
            "select repo_id, model, count(*) from embeddings group by repo_id, model order by model"
        ):
            # a model counts once every chunk has a vector from it. half way
            # through, vector search would only see part of the repo
            if vectors >= counts.get(repo_id, (0, 0, 0))[2]:
                models.setdefault(repo_id, []).append(model)
        return [
            out.repo_out(
                repo,
                *counts.get(repo.id, (0, 0, 0))[:2],
                models.get(repo.id, []),
                manager().cloned(repo.root_path),
                show_path=demo is None,
            )
            for repo in queries.list_repos(conn)
            if repo.id not in hidden
        ]

    @app.post(
        "/repos",
        status_code=202,
        responses={
            403: {"model": out.Problem},
            409: {"model": out.Problem},
            422: {"model": out.Problem},
        },
        dependencies=[Depends(may_add)],
    )
    def add_repo(request: Request, body: out.AddRepoIn) -> out.JobOut:
        """Index a folder on this machine, or clone a git URL and index that.

        Returns at once with a job to follow at /jobs/{id}: indexing takes
        seconds, embedding minutes. One job runs at a time. Only allowed from
        this machine, except in demo mode, where anyone may add a public
        GitHub repository within the demo's limits.
        """
        if demo:
            return out.JobOut(**demo_add(request, body).view())
        if bool(body.path) == bool(body.url):
            raise Invalid("give a folder path or a git URL, one of the two")
        if body.path:
            job = manager().add_path(body.path, body.name, body.embed)
        else:
            job = manager().add_url(body.url or "", body.name, body.embed)
        return out.JobOut(**job.view())

    @app.post(
        "/repos/{repo}/refresh",
        status_code=202,
        responses=problems,
        dependencies=[Depends(from_this_machine)],
    )
    def refresh_repo(
        repo: str,
        body: out.RefreshIn | None = None,
        conn: psycopg.Connection = Depends(connection),
    ) -> out.JobOut:
        """Index a repo again, after pulling the latest commit if Atlas cloned it."""
        target = find_repo(conn, repo)
        job = manager().refresh(target, body.embed if body else True)
        return out.JobOut(**job.view())

    @app.delete(
        "/repos/{repo}",
        status_code=204,
        responses=problems,
        dependencies=[Depends(from_this_machine)],
    )
    def remove_repo(repo: str, conn: psycopg.Connection = Depends(connection)) -> Response:
        """Drop a repo from the index. A folder Atlas cloned is deleted too;
        any other folder is left as it is."""
        manager().remove(find_repo(conn, repo))
        return Response(status_code=204)

    @app.get("/jobs")
    def jobs(request: Request) -> list[out.JobOut]:
        """Jobs that add or refresh repos, newest first. The last twenty are kept.
        In demo mode, only the caller's own."""
        mine = manager().jobs()
        if demo:
            who = demo.visitor(request)
            mine = [job for job in mine if job.visitor == who]
        return [out.JobOut(**job.view()) for job in mine]

    @app.get("/jobs/{job_id}", responses={404: {"model": out.Problem}})
    def job(job_id: str) -> out.JobOut:
        try:
            return out.JobOut(**manager().job(job_id).view())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.delete(
        "/jobs/{job_id}",
        responses={404: {"model": out.Problem}},
        dependencies=[Depends(may_stop)],
    )
    def stop_job(job_id: str) -> out.JobOut:
        """Stop a job. A clone stops at once; indexing finishes first, since it
        lands as a whole; embedding stops between batches and keeps what it did."""
        try:
            return out.JobOut(**manager().stop(job_id).view())
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.get("/repos/{repo}/search", responses=problems)
    def search(
        repo: str,
        q: str = Query(min_length=1, max_length=out.MAX_QUESTION, description="The question"),
        k: int = Query(10, ge=1, le=50),
        retriever: str = Query("hybrid", description="hybrid, keyword or vector"),
        conn: psycopg.Connection = Depends(connection),
    ) -> out.SearchOut:
        """The symbols most likely to answer a question, best first. No model writes anything."""
        target = find_repo(conn, repo)
        context = registry.Context(conn, target.id, embedder.get)
        try:
            hits = registry.build(retriever, context).search(q, k)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (EmbedderError, StaleIndex) as exc:
            raise NotReady(str(exc)) from exc
        found = queries.symbols_by_id(conn, [h.symbol_id for h in hits])
        return out.SearchOut(
            question=q,
            retriever=retriever,
            hits=[
                out.SearchHit(
                    **out.SymbolOut.of(found[h.symbol_id]).model_dump(),
                    score=h.score,
                    in_tests=is_test_path(found[h.symbol_id].path),
                )
                for h in hits
            ],
        )

    @app.get("/repos/{repo}/symbols", responses=problems)
    def symbols(
        repo: str,
        q: str = Query(min_length=1, max_length=200, description="Part of a name"),
        limit: int = Query(25, ge=1, le=100),
        conn: psycopg.Connection = Depends(connection),
    ) -> list[out.SymbolOut]:
        """Symbols whose name contains the text. Exact matches first."""
        target = find_repo(conn, repo)
        return [out.SymbolOut.of(s) for s in queries.find_symbols(conn, target.id, q, limit=limit)]

    @app.get(
        "/repos/{repo}/impact",
        responses={**problems, 409: {"model": out.AmbiguousSymbol}},
    )
    def impact(
        repo: str,
        symbol: str = Query(min_length=1, max_length=300, description="Client.send, or longer"),
        depth: int = Query(2, ge=1, le=4),
        confidence: str = Query("medium", pattern="^(high|medium|low)$"),
        conn: psycopg.Connection = Depends(connection),
    ):
        """What depends on a symbol, straight from the graph."""
        target = find_repo(conn, repo)
        matches = queries.lookup_symbol(conn, target.id, symbol)
        if not matches:
            raise HTTPException(404, f"no symbol matches {symbol!r}")
        # a getter and its setter are one name in one place, not two candidates
        if len({(m.qualified_name, m.path) for m in matches}) > 1:
            # the one somebody means is rarely the copy in a test
            likely = sorted(matches, key=lambda m: is_test_path(m.path))
            body = out.AmbiguousSymbol(
                detail=f"{symbol!r} matches more than one symbol",
                candidates=[out.SymbolOut.of(m) for m in likely[:50]],
            )
            return JSONResponse(body.model_dump(), status_code=409)
        found = graph_impact.dependents(conn, matches[0].id, depth=depth, min_confidence=confidence)
        return out.ImpactOut(
            target=out.SymbolOut.of(matches[0]),
            depth=depth,
            min_confidence=confidence,
            dependents=[out.DependentOut.of(d) for d in found],
            direct=sum(1 for d in found if d.distance == 1),
            files=len({d.path for d in found}),
            in_tests=sum(1 for d in found if is_test_path(d.path)),
        )

    @app.get("/repos/{repo}/source", responses=problems)
    def source(
        repo: str,
        path: str = Query(min_length=1, max_length=500),
        start: int = Query(1, ge=1),
        end: int | None = Query(None, ge=1),
        conn: psycopg.Connection = Depends(connection),
    ) -> out.SourceOut:
        """Lines of an indexed file, as they were when it was indexed.

        This reads the index, not the disk, so what comes back is what the
        citations were checked against.
        """
        target = find_repo(conn, repo)
        path = clean_path(path)
        known = known_files(conn, target.id, [path]).get(path)
        if known is None:
            raise HTTPException(404, f"{path} is not in the index")
        last = min(end or known.line_count, known.line_count, start + MAX_SOURCE_LINES - 1)
        if start > known.line_count or last < start:
            raise HTTPException(422, f"{path} has {known.line_count} lines")
        return out.SourceOut(
            path=path,
            start_line=start,
            end_line=last,
            line_count=known.line_count,
            lines=[out.Line(number=n, text=known.text.get(n, "")) for n in range(start, last + 1)],
        )

    limited = {**problems, 429: {"model": out.Problem, "description": "A demo limit was reached"}}

    @app.post("/repos/{repo}/ask", responses={**limited, 502: {"model": out.Problem}})
    def ask(
        request: Request,
        repo: str,
        body: out.AskIn,
        retriever: str = Query("hybrid"),
        conn: psycopg.Connection = Depends(connection),
    ) -> out.AnswerOut:
        """Answer a question about the code. Every citation in the reply has been checked.

        This calls the Claude API, so it costs money and takes a few seconds.
        """
        target = find_repo(conn, repo)
        if demo:
            kept = demo.saved(target.id, body.question, body.mode)
            if kept:
                return out.AnswerOut(**{**kept[-1][1], "saved": True})
        try:
            answerer = answerer_for(conn, target, retriever)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if not demo:
            return out.AnswerOut.of(answerer.ask(body.question, body.mode))
        who = demo.visitor(request)
        # a kept answer is free. only a question that will call the model is checked
        a_person(request)
        demo.admit(who, body.question)
        run = _Run()
        try:
            run.finish(answerer.ask(body.question, body.mode, progress=run.note))
        finally:
            demo.done(who, run.usage)
        keep(target.id, body, run)
        return out.AnswerOut(**run.events[-1][1])

    def keep(repo_id: int, body: out.AskIn, run: _Run) -> None:
        """Keep a demo answer so the next person asking the same pays nothing."""
        if demo and run.usage.calls:
            # an answer that could not be kept is still an answer
            with suppress(psycopg.Error, PoolTimeout):
                demo.save(repo_id, body.question, body.mode, run.events)

    @app.post("/repos/{repo}/ask/stream", responses=limited)
    def ask_stream(
        request: Request,
        repo: str,
        body: out.AskIn,
        retriever: str = Query("hybrid"),
        kept_only: bool = Query(False),
    ) -> StreamingResponse:
        """The same answer as /ask, as server-sent events while it is being made.

        Events, in order: `routed`, `retrieved`, `writing`, `checked` (the last
        two twice when the first draft fails the check), then `answer` with the
        same body /ask returns. When the first draft names code it was not
        shown, `fetched` and another `writing` come before the first `checked`.
        If something breaks there is an `error` event instead of `answer`.
        Closing the connection stops the work before its next model call.

        What the model writes is not streamed word by word. Until a draft has
        been through the checker nobody should be reading it, so the stream
        says what stage the answer is at and sends statements once they pass.

        With `kept_only` only a kept answer is sent. Anything else is a 404 and
        no model is asked. A shared link uses it, so opening one never costs.
        """
        # checked before the stream opens, so these come back as plain HTTP errors
        with pool.connection() as conn:
            target = find_repo(conn, repo)
            kept = demo.saved(target.id, body.question, body.mode) if demo else None
            if kept:
                return _replay(kept)
            if kept_only:
                raise HTTPException(404, "nobody has asked this yet")
            try:
                answerer_for(conn, target, retriever)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        who = demo.visitor(request) if demo else ""
        if demo:
            a_person(request)
            demo.admit(who, body.question)

        events: queue.Queue[tuple[str, dict] | None] = queue.Queue()
        # set once nobody is reading: the page pressed stop, or went away
        gone = threading.Event()
        run = _Run()

        def tell(stage: str, so_far: Answer) -> None:
            event = run.note(stage, so_far)
            # every model call is announced first, so this is where one is headed off
            if gone.is_set():
                raise _Stopped
            events.put(event)

        def work() -> None:
            try:
                with pool.connection() as conn:
                    answerer = answerer_for(conn, target, retriever)
                    answer = answerer.ask(body.question, body.mode, progress=tell)
                events.put(run.finish(answer))
                # paid for even when the reader has gone, so worth keeping
                keep(target.id, body, run)
            except _Stopped:
                pass
            except (GeneratorError, NotReady, EmbedderError, StaleIndex) as exc:
                events.put(("error", {"detail": str(exc)}))
            except Exception:
                events.put(("error", {"detail": "the server failed while answering"}))
                raise
            finally:
                if demo:
                    demo.done(who, run.usage)
                events.put(None)

        # the worker is not tied to the response. if the reader goes away the
        # model call in flight still finishes, since it cannot be taken back,
        # but no call is made after it
        threading.Thread(target=work, daemon=True).start()

        async def stream() -> AsyncIterator[str]:
            try:
                while True:
                    try:
                        event = events.get_nowait()
                    except queue.Empty:
                        if await request.is_disconnected():
                            return
                        await asyncio.sleep(STREAM_POLL)
                        continue
                    if event is None:
                        return
                    yield _sse(*event)
            finally:
                gone.set()

        return StreamingResponse(stream(), media_type="text/event-stream", headers=STREAM_HEADERS)

    # last, so the API routes above win. without a build there is just the API
    if (settings.web_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=settings.web_dir, html=True), name="web")

    # added last, so it runs first
    if settings.base_path or settings.proxy_secret:
        app.add_middleware(_Front, base=settings.base_path, secret=settings.proxy_secret)
    return app


def _sse(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data)}\n\n"


def _replay(events: list[tuple[str, dict]]) -> StreamingResponse:
    """A kept answer, sent the way it was first sent. No model is called."""

    pause = REPLAY_SECONDS / max(len(events) - 1, 1)

    async def stream() -> AsyncIterator[str]:
        for i, (name, data) in enumerate(events):
            if i:
                await asyncio.sleep(pause)
            yield _sse(name, {**data, "saved": True} if name == "answer" else data)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=STREAM_HEADERS)


def _stage(stage: str, answer: Answer) -> dict:
    """What a progress event says. Never the text of a draft."""
    if stage == ROUTED:
        target = out.SymbolOut.of(answer.target).model_dump() if answer.target else None
        return {"mode": answer.mode, "target": target}
    if stage == RETRIEVED:
        return {
            "excerpts": [out.ExcerptOut.of(e).model_dump() for e in answer.excerpts],
            "similarity": answer.similarity,
            "dependents": len(answer.dependents),
        }
    if stage == FETCHED:
        return {"symbols": [e.qualified_name for e in answer.fetched]}
    # attempts are numbered by calls to the model. a first draft that was
    # replaced after a fetch is attempt 1 and is never checked
    if stage == WRITING:
        return {"attempt": answer.usage.calls + 1, "model": answer.model}
    if stage == CHECKED:
        draft = answer.attempts[-1]
        citations = [c for claim in draft for c in claim.citations]
        return {
            "attempt": answer.usage.calls,
            "statements": len(draft),
            "citations": len(citations),
            "failed_citations": sum(1 for c in citations if c.status != "ok"),
            "flagged_statements": sum(1 for claim in draft if claim.unsupported),
            "passed": not has_problems(draft),
        }
    return {}
