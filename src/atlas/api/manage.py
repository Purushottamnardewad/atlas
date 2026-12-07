"""Adding, refreshing and removing repositories from the API.

Indexing takes seconds and embedding takes minutes, so the work runs on a
background thread as a job the page polls. One job at a time: both are heavy,
and two jobs writing to the index at once would get in each other's way.

A repository can come from a folder on this machine or from a git URL. A URL
is cloned into the clone folder (`.atlas/repos` by default) and from then on
is a folder like any other. Atlas only deletes folders it cloned itself.
"""

import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from psycopg_pool import ConnectionPool

from atlas.embedding import Embedder, EmbedderError
from atlas.embedding import store as embedding_store
from atlas.graph import queries
from atlas.indexing import index_repo
from atlas.indexing.discover import NotAGitRepo, discover
from atlas.indexing.indexer import RepoNameTaken

# names end up in URLs and folder names, so they are kept plain
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
# https, or ssh in either of git's spellings. anything else git accepts, such as
# file:// or ext::, can read local files or run commands, and is refused
URL = re.compile(
    r"^(?:https://[A-Za-z0-9.-]+(?::\d+)?/[^\s]+"
    r"|ssh://[A-Za-z0-9._-]+@[A-Za-z0-9.-]+(?::\d+)?/[^\s]+"
    r"|[A-Za-z0-9._-]+@[A-Za-z0-9.-]+:[^\s]+)$"
)
# seconds between looks at whether a clone was cancelled
POLL = 0.2
# finished jobs kept for the page to read back
KEEP = 20
# left inside .git of every clone Atlas makes. a folder without it was put
# there some other way, by hand say, and is never reset or deleted
MARKER = "atlas-clone"

# git must never stop to ask for a password: nobody is at a terminal to answer
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}


class Invalid(Exception):
    """The request can't be carried out as given. A 422."""


class Busy(Exception):
    """It clashes with something already there or already running. A 409."""


class _Cancelled(Exception):
    pass


@dataclass
class Job:
    id: str
    action: str  # add or refresh
    repo: str  # the name it is indexed under
    source: str  # the folder or URL it came from
    embed: bool
    state: str = "running"  # running, done, failed or cancelled
    stage: str = "starting"  # cloning, updating, indexing, embedding
    done: int = 0
    total: int = 0
    # why it failed, or what to know about how it finished
    detail: str = ""
    files: int | None = None
    symbols: int | None = None
    started: float = field(default_factory=time.time)
    finished: float | None = None
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    clone: Path | None = field(default=None, repr=False)  # a folder this job is cloning into
    process: subprocess.Popen | None = field(default=None, repr=False)
    # for a repo a demo visitor added: who, and the limits it is held to
    visitor: str | None = field(default=None, repr=False)
    max_files: int | None = field(default=None, repr=False)
    deadline: float | None = field(default=None, repr=False)  # for git, as time.time()
    # called once the repo is in the index, and once the job is over
    on_indexed: "Callable[[Job], None] | None" = field(default=None, repr=False)
    on_end: "Callable[[Job], None] | None" = field(default=None, repr=False)

    def view(self) -> dict:
        return {
            "id": self.id,
            "action": self.action,
            "repo": self.repo,
            "source": self.source,
            "embed": self.embed,
            "state": self.state,
            "stage": self.stage,
            "done": self.done,
            "total": self.total,
            "detail": self.detail,
            "files": self.files,
            "symbols": self.symbols,
            "started": self.started,
            "finished": self.finished,
            "stopping": self.state == "running" and self.cancel.is_set(),
        }


class Manager:
    def __init__(self, pool: ConnectionPool, embedder: Callable[[], Embedder], clone_dir: Path):
        self._pool = pool
        self._embedder = embedder
        self._clone_dir = clone_dir.expanduser().resolve()
        self._jobs: list[Job] = []
        self._lock = threading.Lock()

    # -- reading -------------------------------------------------------------

    def jobs(self) -> list[Job]:
        with self._lock:
            return list(self._jobs)

    def job(self, job_id: str) -> Job:
        for job in self.jobs():
            if job.id == job_id:
                return job
        raise LookupError(f"no job {job_id}")

    def cloned(self, root: str | Path) -> bool:
        """Whether Atlas made this folder, by cloning it into the clone folder."""
        root = Path(root)
        return root.parent == self._clone_dir and (root / ".git" / MARKER).is_file()

    # -- starting work -------------------------------------------------------

    def add_path(self, path: str, name: str | None, embed: bool) -> Job:
        folder = Path(path.strip()).expanduser()
        if not folder.is_absolute():
            raise Invalid("Use the full path to the folder. It starts with / or ~")
        if not folder.is_dir():
            raise Invalid(f"{folder} is not a folder on this machine")
        folder = folder.resolve()
        if subprocess.run(["git", "-C", str(folder), "rev-parse"], capture_output=True).returncode:
            raise Invalid(f"{folder} is not a git repository. Run `git init` there first")
        name = self._name(name, folder.name)
        return self._start(Job(_new_id(), "add", name, str(folder), embed), folder)

    def add_url(self, url: str, name: str | None, embed: bool, **limits) -> Job:
        """limits are Job fields: visitor, max_files, deadline, on_indexed, on_end."""
        url = url.strip()
        if not URL.match(url):
            raise Invalid(
                "Use an https:// or ssh address such as https://github.com/encode/httpx"
                " or git@github.com:encode/httpx.git"
            )
        name = self._name(name, _name_from_url(url))
        target = self._clone_dir / name
        if target.exists():
            raise Busy(f"{target} already exists. Add it as a local folder or remove it first")
        job = Job(_new_id(), "add", name, url, embed, stage="cloning", **limits)
        job.clone = target
        return self._start(job, target)

    def refresh(self, repo: queries.Repo, embed: bool) -> Job:
        root = Path(repo.root_path)
        if not root.is_dir():
            raise Invalid(f"{root} is no longer on this machine. Remove {repo.name} instead")
        job = Job(_new_id(), "refresh", repo.name, repo.root_path, embed)
        if self.cloned(root):
            job.stage = "updating"
        return self._start(job, root)

    def stop(self, job_id: str) -> Job:
        job = self.job(job_id)
        if job.state == "running":
            job.cancel.set()
            if job.process is not None:
                job.process.terminate()
        return job

    def remove(self, repo: queries.Repo) -> None:
        if any(j.state == "running" and j.repo == repo.name for j in self.jobs()):
            raise Busy(f"{repo.name} is being worked on. Wait for it or stop it first")
        with self._pool.connection() as conn:
            # everything else about the repo goes with it, by foreign key
            conn.execute("delete from repos where id = %s", (repo.id,))
        if self.cloned(repo.root_path):
            shutil.rmtree(repo.root_path, ignore_errors=True)

    def _name(self, given: str | None, fallback: str) -> str:
        name = (given or "").strip() or re.sub(r"[^A-Za-z0-9._-]+", "-", fallback).strip("-.")
        if not NAME.match(name):
            raise Invalid("A name can use letters, digits, dots, dashes and underscores")
        return name

    def _start(self, job: Job, root: Path) -> Job:
        with self._lock:
            running = next((j for j in self._jobs if j.state == "running"), None)
            if running:
                raise Busy(f"{running.repo} is being worked on. Wait for it or stop it first")
            with self._pool.connection() as conn:
                for other in queries.list_repos(conn):
                    if other.name == job.repo and Path(other.root_path) != root:
                        raise Busy(
                            f"a repository called {job.repo} is already indexed from"
                            f" {other.root_path}. Give this one another name"
                        )
            self._jobs = [job, *self._jobs][:KEEP]
        threading.Thread(target=self._run, args=(job, root), daemon=True).start()
        return job

    # -- doing it ------------------------------------------------------------

    def _run(self, job: Job, root: Path) -> None:
        try:
            if job.stage == "cloning":
                # the latest commit is enough: Atlas reads the files, not the history
                self._git(
                    job,
                    "clone",
                    ["clone", "--depth", "1", "--single-branch", "--", job.source, str(root)],
                )
                (root / ".git" / MARKER).write_text(
                    "cloned by Atlas, which may reset or delete it\n"
                )
            elif job.stage == "updating":
                # a clone Atlas made is never edited by hand, so it is safe to reset
                here = ["-C", str(root)]
                branch = self._git(
                    job, "update", [*here, "rev-parse", "--abbrev-ref", "HEAD"]
                ).strip()
                self._git(job, "fetch", [*here, "fetch", "--depth", "1", "origin", branch])
                self._git(job, "update", [*here, "reset", "--hard", "FETCH_HEAD"])
            self._check(job)
            if job.max_files is not None:
                found = len(discover(root))
                if found > job.max_files:
                    raise Invalid(
                        f"{job.repo} has {found:,} Python and TypeScript files. Up to"
                        f" {job.max_files:,} can be added here."
                    )

            # one transaction, so it either all lands or none of it does. a stop
            # asked for in the middle takes effect once it is through
            job.stage = "indexing"
            with self._pool.connection() as conn:
                report = index_repo(conn, root, name=job.repo)
            job.files, job.symbols = report.files_seen, report.symbols
            job.clone = None
            if job.on_indexed:
                job.on_indexed(job)
            if not report.files_seen:
                job.state = "done"
                job.detail = "No Python or TypeScript files found. There is nothing to search."
                return
            self._check(job)

            if job.embed:
                job.stage = "embedding"
                self._embed(job)
            job.state = "done"
        except _Cancelled:
            job.state = "cancelled"
            if job.clone is not None:
                # a clone that never got as far as the index is of no use to anyone
                shutil.rmtree(job.clone, ignore_errors=True)
            elif job.files is not None:
                job.detail = (
                    f"{job.repo} is indexed and keyword search works. Refresh it to finish"
                    " smart search."
                )
        except (Invalid, NotAGitRepo, RepoNameTaken) as exc:
            job.state, job.detail = "failed", str(exc)
            if job.clone is not None:
                shutil.rmtree(job.clone, ignore_errors=True)
        except Exception:
            job.state, job.detail = "failed", f"the server failed while {job.stage}"
            if job.clone is not None:
                shutil.rmtree(job.clone, ignore_errors=True)
            raise
        finally:
            job.process = None
            job.finished = time.time()
            if job.on_end:
                job.on_end(job)

    def _embed(self, job: Job) -> None:
        try:
            model = self._embedder()
        except EmbedderError as exc:
            job.detail = f"Indexed with keyword search only. Smart search could not start: {exc}"
            return

        def progress(done: int, total: int) -> None:
            job.done, job.total = done, total
            self._check(job)

        with self._pool.connection() as conn:
            repo_id = queries.get_repo(conn, job.repo).id
            job.total = embedding_store.pending(conn, repo_id, model.name)
            try:
                embedding_store.embed_repo(conn, repo_id, model, progress)
            except EmbedderError as exc:
                job.detail = f"Indexed with keyword search only. Smart search stopped: {exc}"

    def _git(self, job: Job, label: str, args: list[str]) -> str:
        job.process = subprocess.Popen(
            ["git", *args],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env={**os.environ, **GIT_ENV},
        )
        while True:
            try:
                out, err = job.process.communicate(timeout=POLL)
                break
            except subprocess.TimeoutExpired:
                if job.cancel.is_set():
                    job.process.kill()
                    job.process.communicate()
                    raise _Cancelled from None
                if job.deadline is not None and time.time() > job.deadline:
                    job.process.kill()
                    job.process.communicate()
                    raise Invalid(f"git {label} took too long and was stopped") from None
        code, job.process = job.process.returncode, None
        self._check(job)
        if code:
            lines = [line for line in err.splitlines() if line.strip()]
            raise Invalid(f"git {label} failed: {lines[-1] if lines else f'exit {code}'}")
        return out

    @staticmethod
    def _check(job: Job) -> None:
        if job.cancel.is_set():
            raise _Cancelled


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


def _name_from_url(url: str) -> str:
    last = re.split(r"[/:]", url.rstrip("/"))[-1]
    return last.removesuffix(".git") or "repo"
