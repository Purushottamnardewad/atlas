"""Build questions out of a repository's own bug-fix history.

Each fix commit gives a question nobody on this project wrote: the commit
subject says what was wrong, and the functions the fix touched are where the
answer lives. Because the benchmark is indexed at one fixed commit, only fixes
made after that commit are used, and only functions that already existed there.

The subject often names the thing being fixed ("Fixed crash in
QuerySet.bulk_create() ..."). That is how people write bug titles, so it is
left in, and the overlap is reported next to the scores.
"""

import json
import re
import subprocess
from collections import Counter
from pathlib import Path

import psycopg

from atlas.parsing import parse_python

# "[5.1.x] Fixed #35657, #35659 -- Made FileField handle db_default values."
_SUBJECT = re.compile(
    r"^(?:\[[^\]]+\]\s*)?Fixed\s+(?P<refs>(?:#\d+|CVE-\d+-\d+)(?:,\s*(?:#\d+|CVE-\d+-\d+))*)"
    r"\s+--\s+(?P<text>.+)$"
)
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")


class MiningError(Exception):
    pass


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, errors="replace"
    )
    if result.returncode != 0:
        raise MiningError(f"git {' '.join(args[:2])} failed: {result.stderr.strip()}")
    return result.stdout


def changed_lines(diff: str) -> list[tuple[int, int]]:
    """Line ranges touched in the old version of a file, from a -U0 diff.

    A hunk that only adds lines has nothing on the old side, so it is reported
    as the two lines the new code went between.
    """
    ranges = []
    for line in diff.splitlines():
        match = _HUNK.match(line)
        if not match:
            continue
        start = int(match.group(1))
        count = int(match.group(2)) if match.group(2) is not None else 1
        ranges.append((start, start + 1) if count == 0 else (start, start + count - 1))
    return ranges


def enclosing_symbols(source: bytes, module: str, ranges: list[tuple[int, int]]) -> set[str]:
    """Smallest def or class around each changed range."""
    symbols = [s for s in parse_python(source, module).symbols if s.kind != "module"]
    found = set()
    for first, last in ranges:
        around = [s for s in symbols if s.start_line <= first and last <= s.end_line]
        if around:
            found.add(min(around, key=lambda s: s.end_line - s.start_line).qualified_name)
    return found


def mine_commits(
    conn: psycopg.Connection,
    repo_id: int,
    since: str,
    until: str,
    exclude: tuple[str, ...] = ("tests/", "docs/"),
    max_gold: int = 5,
) -> tuple[list[dict], Counter]:
    root = Path(conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0])
    modules = dict(
        conn.execute("select path, module from files where repo_id = %s", (repo_id,)).fetchall()
    )
    indexed = {
        (path, name)
        for path, name in conn.execute(
            "select f.path, s.qualified_name from symbols s join files f on f.id = s.file_id"
            " where s.repo_id = %s and s.kind <> 'module'",
            (repo_id,),
        )
    }
    try:
        remote = _git(root, "config", "--get", "remote.origin.url").strip().removesuffix(".git")
    except MiningError:
        remote = ""

    questions: list[dict] = []
    stats: Counter = Counter()
    log = _git(root, "log", "--no-merges", "--reverse", "--format=%H%x00%s", f"{since}..{until}")
    for entry in log.splitlines():
        sha, _, subject = entry.partition("\0")
        stats["commits"] += 1
        match = _SUBJECT.match(subject)
        if not match:
            stats["not a fix"] += 1
            continue

        gold: set[str] = set()
        for line in _git(
            root, "diff-tree", "--no-commit-id", "-r", "--name-status", sha
        ).splitlines():
            status, _, path = line.partition("\t")
            # only files that were edited in place. new files have no old version
            # to point at, and tests are not where a bug lives
            if status != "M" or path not in modules or path.startswith(exclude):
                continue
            ranges = changed_lines(_git(root, "diff", "-U0", f"{sha}^", sha, "--", path))
            before = subprocess.run(
                ["git", "-C", str(root), "show", f"{sha}^:{path}"], capture_output=True
            ).stdout
            for name in enclosing_symbols(before, modules[path], ranges):
                if (path, name) in indexed:
                    gold.add(name)

        if not gold:
            stats["no indexed function touched"] += 1
            continue
        if len(gold) > max_gold:
            # a change spread over many functions isn't a "where is this" question
            stats["too spread out"] += 1
            continue
        stats["kept"] += 1
        questions.append(
            {
                "id": f"commit-{sha[:10]}",
                "question": match.group("text").strip(),
                "gold": sorted(gold),
                "source": f"{remote}/commit/{sha}" if remote else sha,
            }
        )
    return questions, stats


def write_jsonl(path: Path, questions: list[dict]) -> None:
    path.write_text("".join(json.dumps(q) + "\n" for q in questions))
