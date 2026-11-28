"""Run a retriever over a benchmark and score what comes back.

A result counts for a gold symbol when it is that symbol, or when it is
defined inside a gold function or method. A closure is part of the function
that contains it: you cannot point at `inner` in a decorator without pointing
into the decorator.

Classes get no such allowance. A method of a gold class doesn't count and
neither does the class around a gold method, otherwise anything inside a
2000-line class would be a hit.

File level uses the same ranking with repeats of a file removed, so it
answers the easier question "did it get me to the right file".
"""

import json
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import psycopg

from atlas.eval.benchmark import Benchmark, GoldSymbol
from atlas.eval.metrics import Estimate, summarize
from atlas.retrieval.base import Retriever

# deep enough that ten distinct files are still there after collapsing
DEPTH = 100


@dataclass(slots=True, frozen=True)
class Located:
    """A symbol and where it sits."""

    symbol_id: int
    name: str
    path: str
    start_line: int
    end_line: int


@dataclass(slots=True)
class QuestionResult:
    id: str
    track: str
    split: str
    symbol_ranks: list[int | None]
    file_ranks: list[int | None]
    top: list[str]


@dataclass(slots=True)
class Run:
    benchmark: str
    commit: str
    retriever: str
    seconds_per_query: float
    results: list[QuestionResult] = field(default_factory=list)

    def select(self, track: str | None = None, split: str | None = None) -> list[QuestionResult]:
        return [
            r
            for r in self.results
            if (track is None or r.track == track) and (split is None or r.split == split)
        ]

    def summary(
        self, level: str, track: str | None = None, split: str | None = None
    ) -> dict[str, Estimate]:
        return summarize([getattr(r, f"{level}_ranks") for r in self.select(track, split)])

    @classmethod
    def load(cls, path: Path) -> "Run":
        data = json.loads(path.read_text())
        results = [QuestionResult(**r) for r in data.pop("results")]
        return cls(results=results, **data)

    def save(self, path: Path) -> None:
        payload = {
            "benchmark": self.benchmark,
            "commit": self.commit,
            "retriever": self.retriever,
            "seconds_per_query": round(self.seconds_per_query, 4),
            "results": [asdict(r) for r in self.results],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=1) + "\n")


def load_symbols(conn: psycopg.Connection, repo_id: int) -> dict[int, Located]:
    rows = conn.execute(
        """
        select s.id, s.qualified_name, f.path, s.start_line, s.end_line
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %s
        """,
        (repo_id,),
    )
    return {row[0]: Located(*row) for row in rows}


def _answers(hit: Located, gold: GoldSymbol) -> bool:
    if hit.symbol_id == gold.symbol_id:
        return True
    return (
        gold.kind in ("function", "method")
        and hit.path == gold.path
        and gold.start_line <= hit.start_line
        and hit.end_line <= gold.end_line
    )


def score_question(
    gold: list[GoldSymbol], ranked: list[Located]
) -> tuple[list[int | None], list[int | None]]:
    """Rank at which each gold symbol, and each gold file, first shows up."""
    symbol_ranks: list[int | None] = [None] * len(gold)
    gold_files = sorted({g.path for g in gold})
    file_ranks: list[int | None] = [None] * len(gold_files)

    files_seen: list[str] = []
    for rank, hit in enumerate(ranked, start=1):
        for i, g in enumerate(gold):
            if symbol_ranks[i] is None and _answers(hit, g):
                symbol_ranks[i] = rank
        if hit.path not in files_seen:
            files_seen.append(hit.path)
            if hit.path in gold_files:
                file_ranks[gold_files.index(hit.path)] = len(files_seen)
    return symbol_ranks, file_ranks


def run_benchmark(
    benchmark: Benchmark,
    gold: dict[str, list[GoldSymbol]],
    retriever: Retriever,
    symbols: dict[int, Located],
    track: str | None = None,
) -> Run:
    questions = benchmark.in_track(track)
    run = Run(benchmark.name, benchmark.commit, retriever.name, 0.0)
    started = time.perf_counter()
    for question in questions:
        hits = retriever.search(question.question, DEPTH)
        ranked = [symbols[h.symbol_id] for h in hits]
        symbol_ranks, file_ranks = score_question(gold[question.id], ranked)
        run.results.append(
            QuestionResult(
                id=question.id,
                track=question.track,
                split=question.split,
                symbol_ranks=symbol_ranks,
                file_ranks=file_ranks,
                top=[hit.name for hit in ranked[:10]],
            )
        )
    if questions:
        run.seconds_per_query = (time.perf_counter() - started) / len(questions)
    return run
