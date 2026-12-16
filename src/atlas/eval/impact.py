"""Measuring the dependency graph against an independent tool.

For a set of symbols, a reference finder is asked for every reference to each
one across the repo: jedi for Python, the TypeScript language service for
TypeScript. The symbols those references sit in are that symbol's dependents
according to the tool. Atlas' direct dependents are then compared with them.

jedi is a static analyser too and misses things of its own, mostly where code
is untyped and dynamic. So a dependent Atlas reports and jedi doesn't is not
always wrong, and the precision there is a lower bound. The TypeScript service
is the compiler, with types, so against it both numbers mean what they say.
Recall is the one this was built for: what share of the references the tool
can see does Atlas have an edge for.
"""

import json
import random
import re
import shutil
import subprocess
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import psycopg

from atlas.eval.metrics import Estimate
from atlas.graph.impact import LEVELS
from atlas.retrieval.text import is_test_path


@dataclass(slots=True)
class Target:
    symbol: str
    path: str
    line: int
    kind: str
    dependents: list[str]


def load_impact(directory: Path | str) -> tuple[dict, list[Target]]:
    directory = Path(directory)
    meta = tomllib.loads((directory / "benchmark.toml").read_text())
    path = directory / meta["impact"]["file"]
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return meta, [Target(**row) for row in rows]


def candidates(conn: psycopg.Connection, repo_id: int) -> list[tuple]:
    """Functions, methods and classes worth asking about.

    Test code is left out as a target (it can still be a dependent), and so
    are dunder methods: `Thing()` and `a + b` reach __init__ and __add__ without
    naming them, and neither tool links those.
    """
    rows = conn.execute(
        """
        select s.id, s.kind, s.name, s.qualified_name, f.path, s.start_line, s.end_line
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %s and s.kind <> 'module'
        order by f.path, s.start_line, s.id
        """,
        (repo_id,),
    ).fetchall()
    return [
        row
        for row in rows
        if not is_test_path(row[4])
        and not (row[2].startswith("__") and row[2].endswith("__"))
        # the TypeScript spellings of the same thing, and a default export that
        # has no name to look for
        and row[2] not in ("constructor", "default")
    ]


# where the script that talks to the TypeScript language service lives
TS_TOOL = Path(__file__).resolve().parents[3] / "benchmarks" / "tools" / "ts-references"


class GoldToolMissing(Exception):
    pass


def main_language(conn: psycopg.Connection, repo_id: int) -> str:
    row = conn.execute(
        "select language from files where repo_id = %s group by 1 order by count(*) desc limit 1",
        (repo_id,),
    ).fetchone()
    return row[0] if row else "python"


def build_gold(
    conn: psycopg.Connection,
    repo_id: int,
    sample: int | None = None,
    seed: int = 0,
    progress=None,
) -> tuple[list[dict], list[str]]:
    """Ask the reference finder for each target's references and map them to symbols."""
    if main_language(conn, repo_id) == "typescript":
        return _build_typescript_gold(conn, repo_id, sample, seed, progress)

    import jedi
    import jedi.inference.references as jedi_references
    import parso.cache

    # for an editor jedi gives up after 30 files that contain the name. fine for
    # "find usages" while typing, but here it silently drops most references to
    # anything popular, and every one it drops would be counted against us
    jedi_references._PARSED_FILE_LIMIT = 1_000_000
    jedi_references._OPENED_FILE_LIMIT = 1_000_000
    # and with that many files open, parso starts evicting parsed files that jedi
    # still expects to find, which surfaces as a KeyError deep inside jedi. the
    # symbols that hit it are the widely used ones, exactly the ones not to lose
    parso.cache._CACHED_SIZE_TRIGGER = 1_000_000

    root = Path(conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0])
    spans: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    definitions: set[tuple[str, int]] = set()
    for name, path, start, end, kind in conn.execute(
        """
        select s.qualified_name, f.path, s.start_line, s.end_line, s.kind
        from symbols s join files f on f.id = s.file_id where s.repo_id = %s
        """,
        (repo_id,),
    ):
        spans[path].append((start, end, name))
        if kind != "module":
            definitions.add((path, start))

    def enclosing(path: str, line: int) -> str | None:
        around = [s for s in spans.get(path, ()) if s[0] <= line <= s[1]]
        return min(around, key=lambda s: s[1] - s[0])[2] if around else None

    targets = candidates(conn, repo_id)
    if sample is not None and sample < len(targets):
        targets = sorted(random.Random(seed).sample(targets, sample), key=lambda t: (t[4], t[5]))

    project = jedi.Project(path=root)
    scripts: dict[str, object] = {}
    lines_of: dict[str, list[str]] = {}
    gold = []
    skipped: list[str] = []
    for done, (_, kind, name, qualified_name, path, start, end) in enumerate(targets, start=1):
        if path not in scripts:
            scripts[path] = jedi.Script(path=str(root / path), project=project)
            lines_of[path] = (root / path).read_text().splitlines()
        position = _name_position(lines_of[path], name, start, end)
        if position is None:
            skipped.append(qualified_name)
            continue
        try:
            references = scripts[path].get_references(*position, scope="project")
        except Exception:
            # jedi has bugs of its own. a skipped symbol is reported, because a
            # sample that quietly loses the hard cases flatters the result
            skipped.append(qualified_name)
            continue
        found = set()
        for ref in references:
            if ref.module_path is None:
                continue
            try:
                ref_path = Path(ref.module_path).relative_to(root).as_posix()
            except ValueError:
                continue
            # the definition itself, and same-named definitions elsewhere that
            # jedi lists for overridden methods, are not uses
            if ref.is_definition() and _is_def_line(lines_of, root, ref_path, ref.line, name):
                continue
            holder = enclosing(ref_path, ref.line)
            if holder and holder != qualified_name:
                found.add(holder)
        gold.append(
            {
                "symbol": qualified_name,
                "path": path,
                "line": position[0],
                "kind": kind,
                "dependents": sorted(found),
            }
        )
        if progress and done % 50 == 0:
            progress(done, len(targets))
    return gold, skipped


def _name_position(lines: list[str], name: str, start: int, end: int) -> tuple[int, int] | None:
    pattern = re.compile(rf"\b(?:def|class)\s+({re.escape(name)})\b")
    # the symbol starts at its first decorator, and a click command can have
    # a hundred of those before the def
    for number in range(start, end + 1):
        match = pattern.search(lines[number - 1]) if number <= len(lines) else None
        if match:
            return number, match.start(1)
    return None


def _is_def_line(lines_of: dict, root: Path, path: str, line: int, name: str) -> bool:
    if path not in lines_of:
        try:
            lines_of[path] = (root / path).read_text().splitlines()
        except OSError:
            return False
    lines = lines_of[path]
    if not 0 < line <= len(lines):
        return False
    return re.search(rf"\b(?:def|class)\s+{re.escape(name)}\b", lines[line - 1]) is not None


@dataclass(slots=True)
class Tally:
    """Counts for one target: what Atlas said, what jedi said, what both said."""

    kind: str
    predicted: int
    expected: int
    both: int


def tally(
    conn: psycopg.Connection, repo_id: int, targets: list[Target], min_confidence: str = "low"
) -> list[Tally]:
    allowed = list(LEVELS[: LEVELS.index(min_confidence) + 1])
    out = []
    for target in targets:
        row = conn.execute(
            """
            select s.id from symbols s join files f on f.id = s.file_id
            where s.repo_id = %s and s.qualified_name = %s and f.path = %s
            order by s.id limit 1
            """,
            (repo_id, target.symbol, target.path),
        ).fetchone()
        ours: set[str] = set()
        if row:
            ours = {
                r[0]
                for r in conn.execute(
                    """
                    select distinct s.qualified_name
                    from edges e join symbols s on s.id = e.src_id
                    where e.dst_id = %s and e.src_id <> e.dst_id and e.confidence = any(%s)
                    """,
                    (row[0], allowed),
                )
            }
        expected = set(target.dependents)
        out.append(Tally(target.kind, len(ours), len(expected), len(ours & expected)))
    return out


# decorators that turn a method into something read like an attribute
_READ_AS_ATTRIBUTE = {"property", "cached_property", "getter", "setter", "deleter"}

# in the order they are reported
DECORATION_GROUPS = ("plain functions", "plain methods", "properties", "other decorated")


def decoration_groups(
    conn: psycopg.Connection, repo_id: int, targets: list[Target]
) -> list[str | None]:
    """Which of DECORATION_GROUPS each target is in. None for classes and types.

    Read from the source. The stored references leave out a decorator that is
    kept in a variable, `csrf_protect_m = method_decorator(csrf_protect)`.
    """
    root = Path(conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0])
    lines_of: dict[str, list[str]] = {}
    out: list[str | None] = []
    for target in targets:
        if target.kind not in ("function", "method"):
            out.append(None)
            continue
        # a symbol starts at its first decorator and a target's line is its def.
        # a property's getter and setter share a name, the line tells them apart
        row = conn.execute(
            """
            select s.start_line from symbols s join files f on f.id = s.file_id
            where s.repo_id = %s and s.qualified_name = %s and f.path = %s
              and %s between s.start_line and s.end_line
            order by s.id limit 1
            """,
            (repo_id, target.symbol, target.path, target.line),
        ).fetchone()
        if target.path not in lines_of:
            lines_of[target.path] = (root / target.path).read_text().splitlines()
        above = lines_of[target.path][(row[0] if row else target.line) - 1 : target.line]
        # `@functools.cached_property` and `@size.setter`: the last part says what it is
        names = {
            match.group(1).rsplit(".", 1)[-1]
            for line in above
            if (match := re.match(r"\s*@\s*([\w.]+)", line))
        }
        if names & _READ_AS_ATTRIBUTE:
            out.append("properties")
        elif names:
            out.append("other decorated")
        else:
            out.append(f"plain {target.kind}s")
    return out


def precision_recall(
    tallies: list[Tally], resamples: int = 1000, seed: int = 0
) -> tuple[Estimate, Estimate]:
    """Precision and recall pooled over targets, with intervals from resampling targets."""

    def ratios(rows: list[Tally]) -> tuple[float, float]:
        predicted = sum(t.predicted for t in rows)
        expected = sum(t.expected for t in rows)
        both = sum(t.both for t in rows)
        return (both / predicted if predicted else 0.0, both / expected if expected else 0.0)

    if not tallies:
        zero = Estimate(0.0, 0.0, 0.0)
        return zero, zero
    rng = random.Random(seed)
    draws = sorted(
        (ratios(rng.choices(tallies, k=len(tallies))) for _ in range(resamples)),
        key=lambda pair: pair[0],
    )
    precisions = [p for p, _ in draws]
    recalls = sorted(r for _, r in draws)
    low, high = int(0.025 * resamples), int(0.975 * resamples) - 1
    precision, recall = ratios(tallies)
    return (
        Estimate(precision, precisions[low], precisions[high]),
        Estimate(recall, recalls[low], recalls[high]),
    )


def _build_typescript_gold(
    conn: psycopg.Connection,
    repo_id: int,
    sample: int | None,
    seed: int,
    progress=None,
) -> tuple[list[dict], list[str]]:
    """The same as the jedi path, with the TypeScript language service doing the finding."""
    if shutil.which("node") is None or not (TS_TOOL / "node_modules").is_dir():
        raise GoldToolMissing(f"this needs node, and `npm ci` run once in {TS_TOOL}")

    root = Path(conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0])
    spans: dict[str, list[tuple[int, int, str]]] = defaultdict(list)
    for name, path, start, end in conn.execute(
        """
        select s.qualified_name, f.path, s.start_line, s.end_line
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %s and f.language = 'typescript'
        """,
        (repo_id,),
    ):
        spans[path].append((start, end, name))

    def enclosing(path: str, line: int) -> str | None:
        around = [s for s in spans.get(path, ()) if s[0] <= line <= s[1]]
        return min(around, key=lambda s: s[1] - s[0])[2] if around else None

    # an overloaded function is one symbol per signature here and one thing to
    # the compiler. ask once
    targets, seen = [], set()
    for row in candidates(conn, repo_id):
        if (row[3], row[4]) not in seen and row[4] in spans:
            seen.add((row[3], row[4]))
            targets.append(row)
    if sample is not None and sample < len(targets):
        targets = sorted(random.Random(seed).sample(targets, sample), key=lambda t: (t[4], t[5]))

    request = {
        "root": str(root),
        "files": sorted(spans),
        "targets": [
            {"id": i, "path": path, "name": name, "start": start, "end": end}
            for i, (_, _, name, _, path, start, end) in enumerate(targets)
        ],
    }
    process = subprocess.Popen(
        ["node", str(TS_TOOL / "references.mjs")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    process.stdin.write(json.dumps(request))
    process.stdin.close()

    gold, skipped = [], []
    for done, line in enumerate(process.stdout, start=1):
        answer = json.loads(line)
        _, kind, _, qualified_name, path, start, _ = targets[answer["id"]]
        if answer["references"] is None:
            skipped.append(qualified_name)
            continue
        found = set()
        for ref_path, ref_line in answer["references"]:
            holder = enclosing(ref_path, ref_line)
            if holder and holder != qualified_name:
                found.add(holder)
        gold.append(
            {
                "symbol": qualified_name,
                "path": path,
                "line": start,
                "kind": kind,
                "dependents": sorted(found),
            }
        )
        if progress and done % 50 == 0:
            progress(done, len(targets))
    if process.wait() != 0:
        raise GoldToolMissing("the TypeScript reference script failed, see its output above")
    return gold, skipped
