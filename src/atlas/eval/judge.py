"""Ask a model whether the cited lines actually say what a statement says.

The verifier proves a citation points at real lines the model was shown, and
that the names in the statement occur there. It cannot tell whether the
statement is a fair description of those lines. That takes reading, so a
second model reads: it gets one statement and only the lines cited for it,
and says whether the lines back it up.

A model grading a model is not ground truth. The verdicts are saved with
their reasons so a sample can be read by a person, and docs/evaluation.md says
how often that person agreed.
"""

import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

import psycopg
from pydantic import BaseModel, ConfigDict, Field

from atlas.answer.claude import ClaudeGenerator
from atlas.answer.model import Usage
from atlas.answer.verify import known_files
from atlas.eval.answers import Record

SYSTEM = """\
You check statements about source code. You are given one statement and the \
lines of code that were cited as evidence for it. Decide whether those lines \
show what the statement says.

Judge only from the lines you are given. The statement was written by someone \
who could see more of the file than you can, so it may be true and still not \
be shown here, and that difference is the thing being measured.

- `yes`: everything the statement says can be seen in these lines.
- `partly`: the lines are the right place and show the main point, but some \
detail in the statement cannot be seen in them.
- `no`: the lines do not show the main point, or they contradict it.

Reading a name for what it plainly means is fine: a call to `save_session()` \
shows that the session is saved. Give the reason in one sentence, naming the \
detail that is missing or wrong when the verdict is not `yes`."""


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supported: Literal["yes", "partly", "no"]
    reason: str = Field(description="One sentence.")


@dataclass(slots=True)
class Judged:
    id: str
    statement: int  # position in the answer
    text: str
    cited: list[str]
    supported: str
    reason: str


def statement_message(claim: dict, text: dict[str, dict[int, str]]) -> str:
    blocks = []
    for citation in claim["citations"]:
        path, first, last = citation["path"], citation["start_line"], citation["end_line"]
        lines = "\n".join(f"{n}: {text[path].get(n, '')}" for n in range(first, last + 1))
        symbol = ", ".join(citation["symbols"])
        blocks.append(
            f'<cited file="{path}" lines="{first}-{last}" symbol="{symbol}">\n{lines}\n</cited>'
        )
    return "\n\n".join(blocks) + f"\n\nStatement: {claim['text']}"


def judge_records(
    conn: psycopg.Connection,
    repo_id: int,
    judge: ClaudeGenerator,
    records: list[Record],
    workers: int = 4,
) -> tuple[list[Judged], Usage]:
    """A verdict for every statement that made it into a final answer."""
    paths = sorted({c["path"] for r in records for claim in r.claims for c in claim["citations"]})
    text = {path: known.text for path, known in known_files(conn, repo_id, paths).items()}
    jobs = [
        (record.id, index, claim) for record in records for index, claim in enumerate(record.claims)
    ]

    def work(job) -> tuple[Judged | None, Usage]:
        record_id, index, claim = job
        verdict, _, usage = judge.complete(SYSTEM, statement_message(claim, text), Verdict)
        if verdict is None:
            return None, usage
        cited = [f"{c['path']}:{c['start_line']}-{c['end_line']}" for c in claim["citations"]]
        judged = Judged(record_id, index, claim["text"], cited, verdict.supported, verdict.reason)
        return judged, usage

    total = Usage()
    judged = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for result, usage in pool.map(work, jobs):
            total.add(usage)
            if result is not None:
                judged.append(result)
    return judged, total


def save(path: Path, model: str, judged: list[Judged], answers: set[str]) -> list[Judged]:
    """Write the verdicts, keeping what the file already has for other answers.

    answers is every answer that was just judged, so one that lost all its
    statements since last time loses its old verdicts too. Verdicts from a
    different judge are thrown away: two graders in one file would not add up
    to anything.
    """
    kept: list[Judged] = []
    if path.is_file():
        earlier_model, earlier = load(path)
        if earlier_model == model:
            kept = [j for j in earlier if j.id not in answers]
    everything = sorted(kept + judged, key=lambda j: (j.id, j.statement))
    payload = {"judge": model, "statements": [asdict(j) for j in everything]}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1) + "\n")
    return everything


def load(path: Path) -> tuple[str, list[Judged]]:
    data = json.loads(path.read_text())
    return data["judge"], [Judged(**j) for j in data["statements"]]


def _shares(judged: list[Judged]) -> str:
    counts = Counter(j.supported for j in judged)
    total = len(judged) or 1
    return "   ".join(f"{v} {counts[v] / total:.1%}" for v in ("yes", "partly", "no"))


def report(judged: list[Judged], tracks: dict[str, str] | None = None) -> str:
    """tracks says which track each answer belongs to, for a line per track."""
    counts = Counter(j.supported for j in judged)
    total = len(judged) or 1
    answers: dict[str, list[str]] = {}
    for j in judged:
        answers.setdefault(j.id, []).append(j.supported)
    clean = sum(1 for verdicts in answers.values() if all(v == "yes" for v in verdicts))
    lines = [f"{len(judged)} statements in {len(answers)} answers"]
    for verdict in ("yes", "partly", "no"):
        lines.append(f"  {verdict:<7} {counts[verdict]:>4}  {counts[verdict] / total:.1%}")
    by_track: dict[str, list[Judged]] = {}
    for j in judged:
        by_track.setdefault((tracks or {}).get(j.id, ""), []).append(j)
    if len(by_track) > 1:
        for track in sorted(by_track):
            group = by_track[track]
            lines.append(f"  {track:<10} {len(group):>4} statements   {_shares(group)}")
    lines.append(f"answers with every statement backed by its lines: {clean} of {len(answers)}")
    return "\n".join(lines)
