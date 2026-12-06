"""Score answers, not just rankings.

Three things are measured on a run:

  did it cite the right code    a kept citation lands in a gold symbol
  were the citations real       how many passed the verifier on the first
                                draft, before any repair
  did it know when to stop      questions the repo cannot answer should get
                                no answer at all

Every question's full answer is saved, with each draft the verifier saw, so
the numbers can be recomputed and any single answer read.
"""

import hashlib
import json
import random
import threading
import time
import tomllib
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
from pathlib import Path

import psycopg

from atlas.answer.claude import cost
from atlas.answer.excerpts import Excerpt
from atlas.answer.model import NO_MATCH, NOT_IN_EXCERPTS, OK, Answer, Usage
from atlas.answer.pipeline import Answerer
from atlas.eval.benchmark import Benchmark, GoldSymbol
from atlas.eval.metrics import Estimate, bootstrap

UNANSWERABLE = "unanswerable"
IMPACT = "impact"
# how many symbols from the impact gold get a "what depends on" question
IMPACT_QUESTIONS = 20


@dataclass(slots=True)
class Item:
    id: str
    track: str
    split: str
    question: str
    gold: list[GoldSymbol] = field(default_factory=list)

    @property
    def answerable(self) -> bool:
        return self.track != UNANSWERABLE


def load_unanswerable(benchmark: Benchmark) -> list[Item]:
    """Questions the repo has no answer to, if the benchmark comes with any."""
    meta = tomllib.loads((benchmark.directory / "benchmark.toml").read_text())
    name = meta.get("answers", {}).get("unanswerable")
    if not name:
        return []
    rows = tomllib.loads((benchmark.directory / name).read_text()).get("question", [])
    return [Item(row["id"], UNANSWERABLE, _split(row["id"]), row["question"]) for row in rows]


def _split(item_id: str) -> str:
    # same rule as Question.split, so a question never changes sides
    return "dev" if hashlib.sha1(item_id.encode()).digest()[0] % 2 == 0 else "test"


def impact_items(benchmark: Benchmark, count: int = IMPACT_QUESTIONS, seed: int = 0) -> list[Item]:
    """ "What depends on X" for a sample of the symbols the impact gold covers.

    Only symbols with a few dependents are asked about. With one caller there
    is nothing to explain.
    """
    meta = tomllib.loads((benchmark.directory / "benchmark.toml").read_text())
    name = meta.get("impact", {}).get("file")
    if not name:
        return []
    rows = [json.loads(line) for line in (benchmark.directory / name).read_text().splitlines()]
    names = sorted({row["symbol"] for row in rows if len(row["dependents"]) >= 3})
    chosen = random.Random(seed).sample(names, min(count, len(names)))
    return [
        Item(f"impact-{name}", IMPACT, _split(f"impact-{name}"), f"What depends on `{name}`?")
        for name in sorted(chosen)
    ]


def items_of(
    benchmark: Benchmark,
    gold: dict[str, list[GoldSymbol]],
    tracks: list[str],
    split: str | None,
) -> list[Item]:
    items = [
        Item(q.id, q.track, q.split, q.question, gold[q.id])
        for q in benchmark.questions
        if q.track in tracks
    ]
    if UNANSWERABLE in tracks:
        items += load_unanswerable(benchmark)
    if IMPACT in tracks:
        items += impact_items(benchmark)
    return [item for item in items if split is None or item.split == split]


def gold_lines(conn: psycopg.Connection, items: list[Item]) -> dict[int, tuple[str, set[int]]]:
    """symbol id -> (path, lines) that count as citing each gold symbol.

    A function is its whole span, nested helpers included, the same allowance
    retrieval scoring makes. A class is only its own lines: citing one of its
    methods is not citing the class.
    """
    symbols = {g.symbol_id: g for item in items for g in item.gold}
    own: dict[int, set[int]] = {}
    for symbol_id, numbers in conn.execute(
        "select symbol_id, line_numbers from chunks where symbol_id = any(%s)", (list(symbols),)
    ):
        own.setdefault(symbol_id, set()).update(numbers)
    lines = {}
    for symbol_id, g in symbols.items():
        if g.kind in ("function", "method"):
            lines[symbol_id] = (g.path, set(range(g.start_line, g.end_line + 1)))
        else:
            lines[symbol_id] = (g.path, own.get(symbol_id, set()))
    return lines


@dataclass(slots=True)
class Record:
    id: str
    track: str
    split: str
    status: str
    reason: str | None
    detail: str
    similarity: float | None
    claims: list[dict]
    dropped: list[dict]
    attempts: list[list[dict]]
    excerpts: list[str]
    # None for questions without gold
    gold_shown: bool | None
    gold_cited: bool | None
    calls: int
    input_tokens: int
    output_tokens: int
    seconds: float
    # code fetched after the first draft said it was missing. these are in
    # `excerpts` too, at the end
    fetched: list[str] = field(default_factory=list)
    # the search did not bring the gold and the fetch did. None without gold
    gold_fetched: bool | None = None

    @property
    def answered(self) -> bool:
        return self.status == "answered"


def record_of(
    item: Item, answer: Answer, lines: dict[int, tuple[str, set[int]]], seconds: float
) -> Record:
    gold = [lines[g.symbol_id] for g in item.gold]

    def touches(path: str, numbers) -> bool:
        return any(
            path == gold_path and not wanted.isdisjoint(numbers) for gold_path, wanted in gold
        )

    def among(excerpts: list[Excerpt]) -> bool:
        return any(touches(e.path, [n for n, _ in e.lines]) for e in excerpts)

    shown = cited = fetched = None
    if gold:
        shown = among(answer.excerpts)
        searched = answer.excerpts[: len(answer.excerpts) - len(answer.fetched)]
        fetched = shown and not among(searched)
        cited = any(
            touches(c.path, range(c.start_line, c.end_line + 1))
            for claim in answer.claims
            for c in claim.citations
        )
    return Record(
        id=item.id,
        track=item.track,
        split=item.split,
        status=answer.status,
        reason=answer.reason,
        detail=answer.detail,
        similarity=None if answer.similarity is None else round(answer.similarity, 4),
        claims=[asdict(c) for c in answer.claims],
        dropped=[asdict(c) for c in answer.dropped],
        attempts=[[asdict(c) for c in attempt] for attempt in answer.attempts],
        excerpts=[f"{e.location} {e.qualified_name}" for e in answer.excerpts],
        gold_shown=shown,
        gold_cited=cited,
        calls=answer.usage.calls,
        input_tokens=answer.usage.input_tokens,
        output_tokens=answer.usage.output_tokens,
        seconds=round(seconds, 2),
        fetched=[f"{e.location} {e.qualified_name}" for e in answer.fetched],
        gold_fetched=fetched,
    )


@dataclass(slots=True)
class AnswerRun:
    benchmark: str
    commit: str
    model: str
    retriever: str
    records: list[Record] = field(default_factory=list)

    def select(self, track: str | None = None, split: str | None = None) -> list[Record]:
        return [
            r
            for r in self.records
            if (track is None or r.track == track) and (split is None or r.split == split)
        ]

    @classmethod
    def load(cls, path: Path) -> "AnswerRun":
        data = json.loads(path.read_text())
        records = [Record(**r) for r in data.pop("records")]
        return cls(records=records, **data)

    def save(self, path: Path) -> None:
        payload = {
            "benchmark": self.benchmark,
            "commit": self.commit,
            "model": self.model,
            "retriever": self.retriever,
            "records": [asdict(r) for r in sorted(self.records, key=lambda r: (r.track, r.id))],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=1) + "\n")


def run_answers(
    make_answerer: Callable[[], Answerer],
    items: list[Item],
    lines: dict[int, tuple[str, set[int]]],
    workers: int = 4,
    on_done: Callable[[Record], None] | None = None,
) -> list[Record]:
    """Ask every question. Each worker thread gets an Answerer of its own.

    Nearly all the time goes to waiting for the model, so threads are enough.
    If a question fails the rest are abandoned and the error is raised, after
    on_done has been called for everything that did finish.
    """
    local = threading.local()

    def work(item: Item) -> Record:
        if not hasattr(local, "answerer"):
            local.answerer = make_answerer()
        started = time.perf_counter()
        # benchmark questions say which kind they are. routing is not what is tested
        mode = "impact" if item.track == IMPACT else "search"
        answer = local.answerer.ask(item.question, mode=mode)
        return record_of(item, answer, lines, time.perf_counter() - started)

    records = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(work, item) for item in items]
        try:
            for future in as_completed(futures):
                record = future.result()
                records.append(record)
                if on_done:
                    on_done(record)
        except BaseException:
            for future in futures:
                future.cancel()
            raise
    return records


# rough size of one question, for saying what a run will cost before it starts.
# measured on the Django benchmark with Opus 5.5, over all three kinds of
# question: about 7,000 tokens in and 620 out a question, second tries included
TOKENS_IN = 6000
TOKENS_OUT = 550
CALLS = 1.15


def estimated_cost(model: str, questions: int) -> float | None:
    calls = round(questions * CALLS)
    return cost(model, Usage(calls, calls * TOKENS_IN, calls * TOKENS_OUT))


# -- numbers -----------------------------------------------------------------


def _share(flags: list[bool]) -> Estimate:
    return bootstrap([1.0 if flag else 0.0 for flag in flags])


@dataclass(slots=True)
class DraftStats:
    """Citations and statements as first written, before repair or dropping."""

    citations: int = 0
    by_status: Counter = field(default_factory=Counter)
    statements: int = 0
    verified: int = 0
    flagged: int = 0  # cites real lines that don't contain what it names

    @property
    def valid(self) -> float:
        return self.by_status[OK] / self.citations if self.citations else 0.0


def draft_stats(records: list[Record], attempt: int = 0) -> DraftStats:
    stats = DraftStats()
    for record in records:
        if len(record.attempts) <= attempt:
            continue
        for claim in record.attempts[attempt]:
            stats.statements += 1
            statuses = [c["status"] for c in claim["citations"]]
            stats.citations += len(statuses)
            stats.by_status.update(statuses)
            clean = bool(statuses) and all(s == OK for s in statuses)
            if clean and not claim["unsupported"]:
                stats.verified += 1
            elif clean:
                stats.flagged += 1
    return stats


@dataclass(slots=True)
class Missed:
    """Answerable questions whose gold was not among the excerpts.

    The model could not have answered these properly. What matters is whether
    the reader was told: by no answer at all, or by a note on what is missing.
    """

    declined: int = 0
    noted: int = 0  # answered from nearby code and said what it could not find
    silent: int = 0  # answered as if nothing was missing

    @property
    def total(self) -> int:
        return self.declined + self.noted + self.silent


def missed(records: list["Record"]) -> Missed:
    out = Missed()
    for r in records:
        if r.gold_shown is None or r.gold_shown:
            continue
        if not r.answered:
            out.declined += 1
        elif r.detail:
            out.noted += 1
        else:
            out.silent += 1
    return out


@dataclass(slots=True)
class Summary:
    questions: int
    answered: Estimate
    # answerable questions only
    gold_cited: Estimate | None
    gold_shown: Estimate | None
    # what happened when the search did not bring back the right code
    missed: "Missed"
    reasons: Counter
    first_draft: DraftStats
    fetched: int  # questions where code a draft said was missing was fetched
    fetched_gold: int  # of those, how many got the right code that way
    repaired: int  # answers that went back to the model once
    repaired_clean: int  # of those, how many ended with nothing flagged or dropped
    kept: int
    flagged: int
    dropped: int
    usage: Usage
    seconds: float

    def cost(self, model: str) -> float | None:
        return cost(model, self.usage)


def summarize(records: list[Record]) -> Summary:
    usage = Usage()
    for r in records:
        usage.add(Usage(r.calls, r.input_tokens, r.output_tokens))
    with_gold = [r for r in records if r.gold_cited is not None]
    repaired = [r for r in records if len(r.attempts) > 1]
    return Summary(
        questions=len(records),
        answered=_share([r.answered for r in records]),
        gold_cited=_share([bool(r.gold_cited) for r in with_gold]) if with_gold else None,
        gold_shown=_share([bool(r.gold_shown) for r in with_gold]) if with_gold else None,
        missed=missed(records),
        reasons=Counter(r.reason for r in records if not r.answered),
        first_draft=draft_stats(records),
        fetched=sum(1 for r in records if r.fetched),
        fetched_gold=sum(1 for r in records if r.gold_fetched),
        repaired=len(repaired),
        repaired_clean=sum(
            1
            for r in repaired
            if r.answered and not r.dropped and not any(c["unsupported"] for c in r.claims)
        ),
        kept=sum(len(r.claims) for r in records),
        flagged=sum(1 for r in records for c in r.claims if c["unsupported"]),
        dropped=sum(len(r.dropped) for r in records),
        usage=usage,
        seconds=sum(r.seconds for r in records),
    )


def _estimate(value: Estimate) -> str:
    return f"{value.mean:.2f} [{value.low:.2f}, {value.high:.2f}]"


def report(run: AnswerRun, split: str | None = None) -> str:
    """The numbers for one run, a block per track."""
    out = []
    for track in sorted({r.track for r in run.records}, key=lambda t: (t == UNANSWERABLE, t)):
        records = run.select(track, split)
        if not records:
            continue
        s = summarize(records)
        which = f"{track} {split}" if split else track
        out.append(f"{which} ({s.questions} questions)")
        if track == UNANSWERABLE:
            declined = Estimate(1 - s.answered.mean, 1 - s.answered.high, 1 - s.answered.low)
            out.append(f"  declined, as it should           {_estimate(declined)}")
            out.append(f"    stopped before asking the model  {s.reasons[NO_MATCH]}")
            out.append(f"    the model said it is not there   {s.reasons[NOT_IN_EXCERPTS]}")
            other = sum(s.reasons.values()) - s.reasons[NO_MATCH] - s.reasons[NOT_IN_EXCERPTS]
            if other:
                out.append(f"    other                            {other}")
            out.append(f"  answered anyway                  {round(s.answered.mean * s.questions)}")
        else:
            out.append(f"  answered                         {_estimate(s.answered)}")
            if s.gold_cited is not None:
                out.append(f"  cites the right code             {_estimate(s.gold_cited)}")
                out.append(f"  right code was in the excerpts   {_estimate(s.gold_shown)}")
                if s.fetched:
                    by_search = sum(1 for r in records if r.gold_shown and not r.gold_fetched)
                    out.append(f"    found by the search              {by_search}")
                    out.append(f"    fetched after the first draft    {s.fetched_gold}")
            if s.missed.total:
                m = s.missed
                out.append(f"  when it was not ({m.total} questions)")
                out.append(f"    no answer given                  {m.declined}")
                out.append(f"    answered, said what is missing   {m.noted}")
                out.append(f"    answered without saying so       {m.silent}")
            for reason, count in sorted(s.reasons.items()):
                out.append(f"  no answer ({reason}): {count}")
        if s.fetched:
            out.append(f"  went back for missing code: {s.fetched} questions")
        d = s.first_draft
        if d.citations:
            out.append(
                f"  first draft: {d.citations} citations, {d.valid:.1%} valid;"
                f" {d.statements} statements, {d.verified} verified, {d.flagged} flagged"
            )
            bad = {k: v for k, v in d.by_status.items() if k != OK}
            if bad:
                out.append("    failed: " + ", ".join(f"{k} {v}" for k, v in sorted(bad.items())))
            out.append(
                f"  sent back for repair: {s.repaired}, clean afterwards: {s.repaired_clean}"
            )
            out.append(
                f"  final: {s.kept} statements kept ({s.flagged} flagged), {s.dropped} dropped"
            )
        spent = s.cost(run.model)
        per = f", ${spent / s.questions:.3f} a question" if spent is not None else ""
        out.append(
            f"  {s.usage.input_tokens / s.questions:,.0f} tokens in and"
            f" {s.usage.output_tokens / s.questions:,.0f} out a question{per},"
            f" {s.seconds / s.questions:.1f} s"
        )
        out.append("")
    total = Usage()
    for r in run.select(split=split):
        total.add(Usage(r.calls, r.input_tokens, r.output_tokens))
    spent = cost(run.model, total)
    if spent is not None:
        out.append(f"{run.model}: {total.calls} calls, ${spent:.2f} in total")
    return "\n".join(out)
