"""Run a retriever over a benchmark and score what comes back.

Symbol level is strict: a result counts only if it is the gold symbol itself.
A method of a gold class doesn't count and neither does the class around a
gold method, otherwise anything inside a 2000-line class would be a hit.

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


@dataclass(slots=True)
class QuestionResult:
    id: str
    track: str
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

    def summary(self, level: str, track: str | None = None) -> dict[str, Estimate]:
        chosen = [r for r in self.results if track is None or r.track == track]
        return summarize([getattr(r, f"{level}_ranks") for r in chosen])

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


def load_symbols(conn: psycopg.Connection, repo_id: int) -> dict[int, tuple[str, str]]:
    """symbol id -> (qualified name, file path), for everything in the repo."""
    rows = conn.execute(
        """
        select s.id, s.qualified_name, f.path
        from symbols s join files f on f.id = s.file_id
        where s.repo_id = %s
        """,
        (repo_id,),
    )
    return {symbol_id: (name, path) for symbol_id, name, path in rows}


def score_question(
    gold: list[GoldSymbol], ranked: list[tuple[int, str]]
) -> tuple[list[int | None], list[int | None]]:
    """Rank at which each gold symbol, and each gold file, first shows up.

    `ranked` is (symbol id, file path) per result, best first.
    """
    position = {g.symbol_id: i for i, g in enumerate(gold)}
    symbol_ranks: list[int | None] = [None] * len(gold)
    gold_files = sorted({g.path for g in gold})
    file_ranks: list[int | None] = [None] * len(gold_files)

    files_seen: list[str] = []
    for rank, (symbol_id, path) in enumerate(ranked, start=1):
        i = position.get(symbol_id)
        if i is not None and symbol_ranks[i] is None:
            symbol_ranks[i] = rank
        if path not in files_seen:
            files_seen.append(path)
            if path in gold_files:
                file_ranks[gold_files.index(path)] = len(files_seen)
    return symbol_ranks, file_ranks


def run_benchmark(
    benchmark: Benchmark,
    gold: dict[str, list[GoldSymbol]],
    retriever: Retriever,
    symbols: dict[int, tuple[str, str]],
    track: str | None = None,
) -> Run:
    questions = benchmark.in_track(track)
    run = Run(benchmark.name, benchmark.commit, retriever.name, 0.0)
    started = time.perf_counter()
    for question in questions:
        hits = retriever.search(question.question, DEPTH)
        ranked = [(h.symbol_id, symbols[h.symbol_id][1]) for h in hits]
        symbol_ranks, file_ranks = score_question(gold[question.id], ranked)
        run.results.append(
            QuestionResult(
                id=question.id,
                track=question.track,
                symbol_ranks=symbol_ranks,
                file_ranks=file_ranks,
                top=[symbols[h.symbol_id][0] for h in hits[:10]],
            )
        )
    if questions:
        run.seconds_per_query = (time.perf_counter() - started) / len(questions)
    return run
