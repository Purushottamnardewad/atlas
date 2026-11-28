"""Loading a benchmark and tying its gold answers to the indexed repo.

A benchmark is a folder:

    benchmark.toml     which repo and commit, and the list of tracks
    <track>.toml       hand-written questions
    <track>.jsonl      generated questions, one JSON object per line

A question's gold answer is a list of qualified names. Finding any of them
counts as answering it.
"""

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import psycopg


class BenchmarkError(Exception):
    pass


@dataclass(slots=True)
class Question:
    id: str
    track: str
    question: str
    gold: list[str]
    area: str | None = None
    source: str | None = None

    @property
    def split(self) -> str:
        """dev or test, decided by the id alone so it never changes.

        Retrieval settings get chosen by looking at dev scores. Numbers that
        are reported come from test, which nothing was tuned against.
        """
        return "dev" if hashlib.sha1(self.id.encode()).digest()[0] % 2 == 0 else "test"


@dataclass(slots=True)
class Track:
    name: str
    file: str
    description: str = ""


@dataclass(slots=True)
class Benchmark:
    name: str
    repo: str
    commit: str
    directory: Path
    tracks: list[Track] = field(default_factory=list)
    questions: list[Question] = field(default_factory=list)

    def in_track(self, track: str | None, split: str | None = None) -> list[Question]:
        return [
            q
            for q in self.questions
            if (track is None or q.track == track) and (split is None or q.split == split)
        ]


@dataclass(slots=True, frozen=True)
class GoldSymbol:
    symbol_id: int
    qualified_name: str
    kind: str
    path: str
    start_line: int
    end_line: int


def load_benchmark(directory: Path | str) -> Benchmark:
    directory = Path(directory)
    manifest = directory / "benchmark.toml"
    if not manifest.is_file():
        raise BenchmarkError(f"{directory} has no benchmark.toml")
    meta = tomllib.loads(manifest.read_text())
    try:
        benchmark = Benchmark(meta["name"], meta["repo"], meta["commit"], directory)
        tracks = [Track(**t) for t in meta["track"]]
    except (KeyError, TypeError) as exc:
        raise BenchmarkError(f"{manifest}: missing or unexpected field ({exc})") from exc

    seen: set[str] = set()
    for track in tracks:
        path = directory / track.file
        if path.suffix == ".toml":
            rows = tomllib.loads(path.read_text()).get("question", [])
        else:
            rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        for row in rows:
            try:
                question = Question(track=track.name, **row)
            except TypeError as exc:
                raise BenchmarkError(
                    f"{path}: bad question {row.get('id', row)!r} ({exc})"
                ) from exc
            if question.id in seen:
                raise BenchmarkError(f"{path}: question id {question.id!r} is used twice")
            if not question.gold:
                raise BenchmarkError(f"{path}: question {question.id!r} has no gold answer")
            seen.add(question.id)
            benchmark.questions.append(question)
        benchmark.tracks.append(track)
    return benchmark


def find_repo(conn: psycopg.Connection, benchmark: Benchmark, name: str | None = None) -> int:
    """The indexed repo this benchmark was written against, checked by commit."""
    rows = conn.execute("select id, name, head_commit from repos order by name").fetchall()
    if name is not None:
        rows = [row for row in rows if row[1] == name]
        if not rows:
            raise BenchmarkError(f"no indexed repo called {name!r}")
    matching = [row for row in rows if row[2] == benchmark.commit]
    if len(matching) == 1:
        return matching[0][0]
    if not matching:
        raise BenchmarkError(
            f"{benchmark.name} needs {benchmark.repo} indexed at commit {benchmark.commit[:10]}."
            " Line numbers and gold answers are only valid for that exact commit."
        )
    names = ", ".join(row[1] for row in matching)
    raise BenchmarkError(f"more than one indexed repo is at that commit, pass --repo ({names})")


def resolve_gold(
    conn: psycopg.Connection, repo_id: int, benchmark: Benchmark
) -> tuple[dict[str, list[GoldSymbol]], list[str]]:
    """Look up every gold name. Returns the matches and a list of problems."""
    wanted = sorted({name for q in benchmark.questions for name in q.gold})
    found: dict[str, list[GoldSymbol]] = {}
    for row in conn.execute(
        """
        select s.id, s.qualified_name, s.kind, f.path, s.start_line, s.end_line
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %s and s.qualified_name = any(%s)
        order by s.id
        """,
        (repo_id, wanted),
    ):
        found.setdefault(row[1], []).append(GoldSymbol(*row))

    gold: dict[str, list[GoldSymbol]] = {}
    problems: list[str] = []
    for question in benchmark.questions:
        symbols: list[GoldSymbol] = []
        for name in question.gold:
            if name not in found:
                problems.append(f"{question.id}: no symbol called {name}")
            # a name defined twice (an if/else at import time, say) is fine,
            # either definition is the answer
            symbols.extend(found.get(name, []))
        gold[question.id] = symbols
    return gold, problems


_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def name_parts(identifier: str) -> list[str]:
    """parse_config -> [parse, config], HttpRequest -> [http, request]."""
    return [part.lower() for chunk in identifier.split("_") for part in _CAMEL.findall(chunk)]


def leaked_names(question: Question) -> list[str]:
    """Gold identifiers that are spelled out in the question itself.

    A question that names its own answer is a lookup, not a search. Only whole
    identifiers count: asking about "sessions" when the answer is
    SessionStore.save is normal vocabulary overlap, not a leak.
    """
    text = question.question.lower()
    tokens = set(re.findall(r"\w+", text))
    leaked = []
    for qualified in question.gold:
        name = qualified.rsplit(".", 1)[-1].lower()
        stripped = name.strip("_")
        # one-word names like `login` or `save` are ordinary English
        if len(name_parts(stripped)) > 1 and (name in tokens or stripped in tokens):
            leaked.append(qualified)
    return leaked


def _same_word(part: str, token: str) -> bool:
    """`setting` and `settings`, `hash` and `hashed`: close enough to be a hint."""
    if part == token:
        return True
    short, long = sorted((part, token), key=len)
    return len(short) >= 4 and long.startswith(short)


def name_overlap(question: Question) -> float:
    """Share of the gold names' word parts that also appear in the question."""
    tokens = set(re.findall(r"[a-z]+", question.question.lower()))
    parts = {
        part
        for qualified in question.gold
        for part in name_parts(qualified.rsplit(".", 1)[-1])
        if len(part) > 2
    }
    if not parts:
        return 0.0
    return sum(1 for part in parts if any(_same_word(part, t) for t in tokens)) / len(parts)
