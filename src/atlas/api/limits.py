"""Limits for a public demo: what a day of questions may cost, how often one
visitor may ask, and answers kept so a question asked twice is paid for once.

Only questions that reach the model count. Search, dependents and a question
turned away before any model call are free and never limited here.
"""

import json
import re
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import UTC, date, datetime

import httpx
from fastapi import Request
from psycopg_pool import ConnectionPool

from atlas.answer.claude import MAX_TOKENS, PRICES, cost
from atlas.answer.model import Usage
from atlas.api.manage import Invalid
from atlas.config import Settings
from atlas.graph import queries

HOUR = 3600
DAY = 24 * HOUR
# more than one model call can be sent: the excerpts are capped at 36,000
# characters, fetched code at 12,000 more, plus the prompt and line numbers
MAX_INPUT_TOKENS = 25_000
# past this many visitors, the ones not seen for a day are forgotten
FORGET_AFTER = 10_000
# a visitor's repo must be cloned in this many seconds
CLONE_SECONDS = 120
# a GitHub repo address. owner names are at most 39 characters
GITHUB = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100}?)"
    # a link to a branch, folder or file in the repo still names the repo
    r"(?:\.git)?(?:[/?#].*)?$"
)


class OverLimit(Exception):
    pass


class TooLong(Exception):
    pass


def github_lookup(owner: str, name: str) -> dict | None:
    """What GitHub says about a public repo, or None if it has none by that name."""
    try:
        reply = httpx.get(
            f"https://api.github.com/repos/{owner}/{name}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "atlas"},
            timeout=10,
        )
    except httpx.HTTPError as exc:
        raise Invalid("Could not reach GitHub to check the repository. Try again soon.") from exc
    if reply.status_code == 404:
        return None
    if reply.status_code != 200:
        # 403 is GitHub's limit on lookups without a token, 60 an hour
        raise Invalid("GitHub did not answer the check. Try again in a few minutes.")
    return reply.json()


def clone_url(owner: str, name: str) -> str:
    return f"https://github.com/{owner}/{name}.git"


class Visitors:
    """How many questions each visitor asked in the last hour and day. Kept in
    memory, so a restart forgets them. The daily budget is what holds firm."""

    def __init__(
        self, per_hour: int, per_day: int, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._per_hour = per_hour
        self._per_day = per_day
        self._clock = clock
        self._seen: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def take(self, who: str) -> None:
        with self._lock:
            now = self._clock()
            times = self._recent(who, now)
            if len(times) >= self._per_day:
                raise OverLimit(
                    f"You have asked {self._per_day} questions today, the most this demo"
                    " allows. Search and Dependents still work."
                )
            if sum(1 for t in times if now - t < HOUR) >= self._per_hour:
                raise OverLimit(
                    f"You have asked {self._per_hour} questions in the last hour. Try again"
                    " later. Search and Dependents still work."
                )
            times.append(now)
            if len(self._seen) > FORGET_AFTER:
                self._seen = {k: v for k, v in self._seen.items() if v and now - v[-1] < DAY}

    def give_back(self, who: str) -> None:
        """For a question that made no model call after all."""
        with self._lock:
            times = self._seen.get(who)
            if times:
                times.pop()

    def left(self, who: str) -> tuple[int, int]:
        """Questions left this hour and today."""
        with self._lock:
            now = self._clock()
            times = self._recent(who, now)
            hour = sum(1 for t in times if now - t < HOUR)
            today = self._per_day - len(times)
            return max(0, min(self._per_hour - hour, today)), max(0, today)

    def _recent(self, who: str, now: float) -> deque[float]:
        times = self._seen.setdefault(who, deque())
        while times and now - times[0] >= DAY:
            times.popleft()
        return times


class Budget:
    """Dollars spent on questions per day, in the database so a restart keeps
    them. Before a question starts, the most it could cost is held back, so
    questions running side by side cannot take the day past its budget."""

    def __init__(
        self,
        pool: ConnectionPool,
        dollars: float,
        reserve: float,
        today: Callable[[], date] = lambda: datetime.now(UTC).date(),
    ) -> None:
        self._pool = pool
        self._dollars = dollars
        self._reserve = reserve
        self._today = today
        self._held = 0.0
        self._lock = threading.Lock()

    def spent(self) -> float:
        with self._pool.connection() as conn:
            row = conn.execute("select dollars from spend where day = %s", (self._today(),))
            found = row.fetchone()
        return float(found[0]) if found else 0.0

    def reached(self) -> bool:
        with self._lock:
            return self.spent() + self._held + self._reserve > self._dollars

    def hold(self) -> None:
        with self._lock:
            if self.spent() + self._held + self._reserve > self._dollars:
                raise OverLimit(
                    "The demo has used today's budget for questions. It resets at midnight"
                    " UTC. Search and Dependents still work."
                )
            self._held += self._reserve

    def settle(self, dollars: float) -> None:
        """What a held question really cost. Called once for every hold."""
        with self._lock:
            self._held = max(0.0, self._held - self._reserve)
            if dollars <= 0:
                return
            with self._pool.connection() as conn:
                conn.execute(
                    "insert into spend (day, dollars) values (%s, %s)"
                    " on conflict (day) do update set dollars = spend.dollars + excluded.dollars",
                    (self._today(), dollars),
                )


class Demo:
    """Everything demo mode adds in front of a question."""

    def __init__(
        self,
        settings: Settings,
        pool: ConnectionPool,
        clock: Callable[[], float] = time.monotonic,
        today: Callable[[], date] | None = None,
    ) -> None:
        model = settings.answer_model
        # without a price nothing could be counted against the budget
        if model not in PRICES:
            raise ValueError(f"demo mode needs a model with a known price, not {model}")
        if settings.max_model_calls < 1:
            raise ValueError("ATLAS_MAX_MODEL_CALLS must be at least 1")
        self.model = model
        self.max_calls = settings.max_model_calls
        self.max_question = settings.demo_question_chars
        self._ip_header = settings.client_ip_header
        self._pool = pool
        self.visitors = Visitors(settings.asks_per_hour, settings.asks_per_day, clock)
        per_day = max(settings.demo_adds_per_day, 1)
        self.adds = Visitors(per_day, per_day, clock)
        self.adding = settings.demo_adds_per_day > 0
        self.max_repo_mb = settings.demo_max_repo_mb
        self.max_files = settings.demo_max_files
        self.repo_hours = settings.demo_repo_hours
        self.max_repos = settings.demo_max_repos
        worst = cost(model, Usage(1, MAX_INPUT_TOKENS, MAX_TOKENS)) or 0.0
        extra = {"today": today} if today else {}
        self.budget = Budget(pool, settings.daily_budget, self.max_calls * worst, **extra)

    def visitor(self, request: Request) -> str:
        # behind Cloudflare every request comes from Cloudflare. the header
        # names the real visitor and is only to be trusted when the server
        # cannot be reached any other way
        if self._ip_header:
            named = request.headers.get(self._ip_header, "").strip()
            if named:
                return named
        return request.client.host if request.client else "unknown"

    def admit(self, who: str, question: str) -> None:
        """Raises OverLimit if this question may not go to the model now."""
        if len(question) > self.max_question:
            raise TooLong(f"Questions are limited to {self.max_question} characters here.")
        self.visitors.take(who)
        try:
            self.budget.hold()
        except OverLimit:
            self.visitors.give_back(who)
            raise

    def done(self, who: str, usage: Usage) -> None:
        self.budget.settle(cost(self.model, usage) or 0.0)
        if usage.calls == 0:
            self.visitors.give_back(who)

    # -- repos visitors add --------------------------------------------------

    def github(self, url: str) -> tuple[str, str]:
        """The name to index a GitHub repo under and the address to clone it from.

        The address is built here from what GitHub says, never taken from the
        visitor, so nothing but a public GitHub repo can be cloned.
        """
        found = GITHUB.match(url.strip())
        if not found:
            raise Invalid("Paste a GitHub link such as https://github.com/encode/httpx")
        info = github_lookup(*found.groups())
        if info is None or info.get("private"):
            raise Invalid("GitHub has no public repository at that address.")
        megabytes = (info.get("size") or 0) / 1024
        if megabytes > self.max_repo_mb:
            raise Invalid(
                f"That repository is {megabytes:,.0f} MB. Up to {self.max_repo_mb} MB can be"
                " added here."
            )
        owner, name = info["owner"]["login"], info["name"]
        return f"{owner}-{name}".lower()[:100], clone_url(owner, name)

    def own(self, repo_id: int, who: str) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "insert into visitor_repos (repo_id, visitor) values (%s, %s)"
                " on conflict (repo_id, visitor) do update set added_at = now()",
                (repo_id, who),
            )

    def hidden(self, who: str) -> set[int]:
        """Repos other visitors added that this one did not."""
        with self._pool.connection() as conn:
            rows = conn.execute(
                "select repo_id from visitor_repos group by repo_id"
                " having not bool_or(visitor = %s)",
                (who,),
            )
            return {repo_id for (repo_id,) in rows}

    def added(self) -> int:
        with self._pool.connection() as conn:
            row = conn.execute("select count(distinct repo_id) from visitor_repos").fetchone()
        return row[0] if row else 0

    def expired(self) -> list[queries.Repo]:
        with self._pool.connection() as conn:
            rows = conn.execute(
                "select r.id, r.name, r.root_path, r.head_commit from repos r"
                " join visitor_repos v on v.repo_id = r.id group by r.id"
                " having max(v.added_at) < now() - make_interval(hours => %s)",
                (self.repo_hours,),
            )
            return [queries.Repo(*row) for row in rows]

    # -- answers kept --------------------------------------------------------

    def saved(self, repo_id: int, question: str, mode: str) -> list[tuple[str, dict]] | None:
        with self._pool.connection() as conn:
            row = conn.execute(
                "select s.events from saved_answers s join repos r on r.id = s.repo_id"
                " where s.repo_id = %s and s.question = %s and s.mode = %s"
                " and s.indexed_at is not distinct from r.indexed_at",
                (repo_id, _key(question), mode),
            ).fetchone()
        if row is None:
            return None
        return [(name, data) for name, data in row[0]]

    def save(self, repo_id: int, question: str, mode: str, events: list[tuple[str, dict]]) -> None:
        with self._pool.connection() as conn:
            conn.execute(
                "insert into saved_answers (repo_id, question, mode, indexed_at, events)"
                " select %s, %s, %s, indexed_at, %s from repos where id = %s"
                " on conflict (repo_id, question, mode) do update"
                " set indexed_at = excluded.indexed_at, events = excluded.events,"
                " created_at = now()",
                (repo_id, _key(question), mode, json.dumps(events), repo_id),
            )


def _key(question: str) -> str:
    """The same question typed a little differently is still the same question."""
    return re.sub(r"\s+", " ", question).strip().rstrip("?").strip().lower()
