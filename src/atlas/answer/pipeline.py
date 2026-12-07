"""From a question to an answer whose citations have been checked.

    route      is this "where is X" or "what depends on X"
    retrieve   search, or walk the graph
    gate       give up early when nothing in the index is close
    generate   the model writes statements with citations
    fetch      if it names code it was not shown, get that code and ask again
    verify     every citation is checked against the repository
    repair     one more try if something failed, with the failures spelled out
    settle     drop what still fails

The model is asked at most three times: once, once more if there was something
to fetch, and once more if the check failed. What it says is never shown
unchecked.
"""

from collections.abc import Callable, Iterable

import psycopg

from atlas.answer import prompt
from atlas.answer.claude import Generator
from atlas.answer.excerpts import Excerpt, load_excerpts, symbol_lines
from atlas.answer.model import (
    AMBIGUOUS,
    DECLINED,
    NO_MATCH,
    NOT_IN_EXCERPTS,
    UNVERIFIABLE,
    Answer,
    CheckedClaim,
    Draft,
)
from atlas.answer.route import Route, named_symbols, route
from atlas.answer.verify import check_claims, clean_path, has_problems, known_files, settle
from atlas.graph.impact import Dependent, dependents
from atlas.graph.queries import lookup_symbol
from atlas.retrieval import registry
from atlas.retrieval.base import Retriever
from atlas.retrieval.vector import VectorRetriever

# symbols handed to the model for a search question
TOP_K = 10

# the stages an answer goes through, for anyone who wants to watch. each is
# reported with the answer as it stands at that point
ROUTED = "routed"
RETRIEVED = "retrieved"
WRITING = "writing"
FETCHED = "fetched"
CHECKED = "checked"

Progress = Callable[[str, Answer], None]


def _quiet(stage: str, answer: Answer) -> None:
    pass


# dependents the model gets code for. the rest are counted, and the caller
# still has the full list from the graph
MAX_DEPENDENTS_SHOWN = 25
# lines kept on each side of the line where a dependent uses the target
AROUND = 3

# symbols fetched because a draft said their code was missing
MAX_FETCHED = 4
# a name that fits more symbols than this is too vague to go and get
MAX_PER_NAME = 3
# the fetched code together, on top of what the search brought
FETCH_CHARS = 12000
# a class's excerpt leaves its methods out. when a draft points at a class,
# this many of its methods come along, the ones the search ranks highest
MEMBERS_PER_NAME = 2
# how far down the search's ranking those are looked for
MEMBER_POOL = 100

# cosine similarity of the closest chunk below which a question is taken to be
# about something the repo doesn't have. tuned per embedding model on the dev
# half of the benchmark: the highest value that turned away no answerable
# question. a model that is not listed gets no gate
MIN_SIMILARITY = {
    "local:BAAI/bge-small-en-v1.5": 0.65,
}


class Answerer:
    def __init__(
        self,
        conn: psycopg.Connection,
        repo_id: int,
        retriever: Retriever,
        generator: Generator,
        closeness: Callable[[str], float] | None = None,
        min_similarity: float = 0.0,
        k: int = TOP_K,
        depth: int = 2,
        min_confidence: str = "medium",
        fetch_missing: bool = True,
        max_calls: int | None = None,
    ) -> None:
        self._conn = conn
        self._repo_id = repo_id
        self._retriever = retriever
        self._generator = generator
        # how close the nearest piece of code is to a question, 0 to 1
        self._closeness = closeness
        self._min_similarity = min_similarity
        self._k = k
        self._depth = depth
        self._min_confidence = min_confidence
        # search questions only: go back for code the first draft names as missing
        self._fetch_missing = fetch_missing
        # the most model calls one question may make. None is no limit: the
        # first draft, a second after a fetch and a repair make three
        self._max_calls = max_calls

    def _room(self, answer: Answer) -> bool:
        return self._max_calls is None or answer.usage.calls < self._max_calls

    def ask(self, question: str, mode: str = "auto", progress: Progress | None = None) -> Answer:
        """mode is auto, search or impact. auto lets the question decide.

        progress is called at each stage with the answer so far. Nothing the
        model wrote is in it until it has been checked.
        """
        if mode not in ("auto", "search", "impact"):
            raise ValueError("mode must be auto, search or impact")
        tell = progress or _quiet
        if mode == "search":
            chosen = Route("search")
        else:
            chosen = route(self._conn, self._repo_id, question, assume_dependents=mode == "impact")
        if chosen.mode == "impact":
            return self._impact(question, chosen, tell)
        if mode == "impact":
            answer = Answer(question, "impact", "abstained", AMBIGUOUS)
            answer.detail = "the question does not name a symbol the index knows"
            return answer
        return self._search(question, tell)

    def _search(self, question: str, tell: Progress) -> Answer:
        answer = Answer(question, "search", "abstained", model=self._generator.name)
        tell(ROUTED, answer)
        if self._closeness is not None and self._min_similarity > 0:
            answer.similarity = self._closeness(question)
            if answer.similarity < self._min_similarity:
                answer.reason = NO_MATCH
                answer.detail = "nothing in the index is close to this question"
                return answer
        hits = self._retriever.search(question, self._k)
        answer.excerpts = load_excerpts(self._conn, [hit.symbol_id for hit in hits])
        if not answer.excerpts:
            answer.reason = NO_MATCH
            answer.detail = "the search found nothing"
            return answer
        tell(RETRIEVED, answer)
        message = prompt.search_message(question, answer.excerpts)
        return self._grounded(answer, prompt.SEARCH_SYSTEM, message, tell, fetch_for=question)

    def _impact(self, question: str, chosen: Route, tell: Progress) -> Answer:
        answer = Answer(question, "impact", "abstained", model=self._generator.name)
        if chosen.ambiguous:
            answer.reason = AMBIGUOUS
            answer.detail = "more than one symbol has that name"
            answer.candidates = chosen.matches
            return answer
        target = chosen.matches[0]
        answer.target = target
        tell(ROUTED, answer)
        answer.dependents = dependents(
            self._conn, target.id, depth=self._depth, min_confidence=self._min_confidence
        )
        if not answer.dependents:
            # a fact from the graph. there is nothing for a model to explain
            answer.status = "answered"
            answer.detail = "nothing in this repo depends on it, as far as the graph can tell"
            return answer
        direct = [d for d in answer.dependents if d.distance == 1]
        uses = reference_excerpts(self._conn, direct[:MAX_DEPENDENTS_SHOWN])
        own = load_excerpts(self._conn, [target.id], per_symbol=3000)
        answer.excerpts = own + uses
        tell(RETRIEVED, answer)
        message = prompt.impact_message(
            question, target, answer.excerpts, answer.dependents, len(uses)
        )
        return self._grounded(answer, prompt.IMPACT_SYSTEM, message, tell)

    def _grounded(
        self,
        answer: Answer,
        system: str,
        message: str,
        tell: Progress,
        fetch_for: str | None = None,
    ) -> Answer:
        """fetch_for is the question, when missing code may be fetched for it."""
        tell(WRITING, answer)
        first = self._generator.generate(system, message)
        answer.usage.add(first.usage)
        draft = first.draft
        if draft is None:
            answer.reason = DECLINED
            answer.detail = f"the model returned nothing usable (stopped on {first.stop_reason})"
            return answer
        # what the draft being checked was written from. a draft is never
        # checked against code that was fetched after it was written
        shown = answer.excerpts
        if fetch_for is not None and self._fetch_missing and self._room(answer):
            draft, shown, message = self._second_look(
                answer, fetch_for, system, message, draft, tell
            )
        if not _usable(draft):
            answer.reason = NOT_IN_EXCERPTS
            answer.detail = draft.missing
            return answer

        checked = self._check(draft, shown)
        answer.attempts.append(checked)
        tell(CHECKED, answer)
        missing = draft.missing
        if has_problems(checked) and self._room(answer):
            tell(WRITING, answer)
            second = self._generator.generate(system, f"{message}\n\n{prompt.repair_note(checked)}")
            answer.usage.add(second.usage)
            again = second.draft
            if again is not None and _usable(again):
                rechecked = self._check(again, shown)
                answer.attempts.append(rechecked)
                tell(CHECKED, answer)
                # a second try can also make things worse. keep the better one
                if _standing(rechecked) >= _standing(checked):
                    checked, missing = rechecked, again.missing

        answer.claims, answer.dropped = settle(checked)
        if not answer.claims:
            answer.reason = UNVERIFIABLE
            answer.detail = "the model answered, but none of its citations could be verified"
            return answer
        answer.status = "answered"
        answer.detail = missing
        return answer

    def _second_look(
        self,
        answer: Answer,
        question: str,
        system: str,
        message: str,
        draft: Draft,
        tell: Progress,
    ) -> tuple[Draft, list[Excerpt], str]:
        """Get the code a draft says it was not shown and ask the question again.

        Returns the draft to go on with, the excerpts it was written from and
        the message that produced it. That is the first draft, unchanged, when
        there was nothing to fetch or the second one is no use.
        """
        before = answer.excerpts

        def ranking() -> list[int]:
            return [hit.symbol_id for hit in self._retriever.search(question, MEMBER_POOL)]

        wanted = named_but_not_shown(
            self._conn, self._repo_id, draft.missing, before, ranking=ranking
        )
        more = load_excerpts(self._conn, wanted, total=FETCH_CHARS) if wanted else []
        if not more:
            return draft, before, message
        answer.fetched = more
        answer.excerpts = before + more
        tell(FETCHED, answer)
        wider = prompt.search_message(question, answer.excerpts)
        tell(WRITING, answer)
        second = self._generator.generate(system, wider)
        answer.usage.add(second.usage)
        again = second.draft
        if again is None:
            return draft, before, message
        if not _usable(draft):
            # no answer before. whatever comes back now is at least as good,
            # and if it is still no answer its note is about the wider set
            return again, answer.excerpts, wider
        if _usable(again) and settle(self._check(again, answer.excerpts))[0]:
            return again, answer.excerpts, wider
        return draft, before, message

    def _check(self, draft: Draft, excerpts: list[Excerpt]) -> list[CheckedClaim]:
        cited = sorted({clean_path(c.path) for claim in draft.claims for c in claim.citations})
        files = known_files(self._conn, self._repo_id, cited)
        return check_claims(draft.claims, excerpts, files)


def _usable(draft: Draft) -> bool:
    return draft.answerable and bool(draft.claims)


def named_but_not_shown(
    conn: psycopg.Connection,
    repo_id: int,
    note: str,
    excerpts: list[Excerpt],
    limit: int = MAX_FETCHED,
    ranking: Callable[[], Iterable[int]] | None = None,
) -> list[int]:
    """Ids of the symbols a draft's note on what is missing names, in its order.

    The note is prose, so most of what looks like a name in it is not one and
    finds nothing. A name that fits several symbols is taken to mean the ones
    in files the model is already reading, and is skipped if that still leaves
    too many. Symbols the model was shown are left out: fetching them again
    would change nothing.

    A class is shown without its methods, so naming a class, shown or not,
    usually means something inside it. `ranking` gives symbol ids in the
    order the search puts them for the question. With it, the best-ranked few
    of what is defined inside a named symbol follow it.
    """
    have = {(e.path, e.qualified_name) for e in excerpts}
    reading = {e.path for e in excerpts}
    wanted: list[int] = []
    ranked: list[int] | None = None

    def want(symbol_id: int, path: str, qualified_name: str) -> None:
        if (path, qualified_name) not in have and symbol_id not in wanted:
            wanted.append(symbol_id)

    for name in named_symbols(note):
        matches = lookup_symbol(conn, repo_id, name)
        matches = [m for m in matches if m.path in reading] or matches
        if len(matches) > MAX_PER_NAME:
            continue
        for match in matches:
            want(match.id, match.path, match.qualified_name)
            if ranking is None:
                continue
            inside = _defined_inside(conn, repo_id, match.path, match.qualified_name)
            inside = {i: n for i, n in inside.items() if (match.path, n) not in have}
            if not inside:
                continue
            if ranked is None:
                ranked = list(ranking())
            for symbol_id in [i for i in ranked if i in inside][:MEMBERS_PER_NAME]:
                want(symbol_id, match.path, inside[symbol_id])
    return wanted[:limit]


def _defined_inside(
    conn: psycopg.Connection, repo_id: int, path: str, qualified_name: str
) -> dict[int, str]:
    """id -> name of everything defined inside a symbol: methods, nested functions."""
    rows = conn.execute(
        "select s.id, s.qualified_name from symbols s join files f on f.id = s.file_id"
        " where s.repo_id = %s and f.path = %s and starts_with(s.qualified_name, %s)",
        (repo_id, path, qualified_name + "."),
    )
    return dict(rows.fetchall())


def _standing(claims: list[CheckedClaim]) -> tuple[int, int]:
    """How much of a draft survives: (fully verified statements, statements kept)."""
    kept, _ = settle(claims)
    return sum(1 for claim in kept if not claim.unsupported), len(kept)


def reference_excerpts(
    conn: psycopg.Connection, found: list[Dependent], around: int = AROUND
) -> list[Excerpt]:
    """A few lines around the place each dependent uses the target."""
    chunks = symbol_lines(conn, [d.symbol.id for d in found])
    excerpts = []
    for d in found:
        lines = [pair for piece in chunks.get(d.symbol.id, []) for pair in piece]
        window = [(n, text) for n, text in lines if abs(n - d.line) <= around]
        if not window:
            continue
        excerpts.append(
            Excerpt(
                path=d.path,
                kind=d.symbol.kind,
                qualified_name=d.symbol.qualified_name,
                lines=window,
                notes={
                    "relation": d.kind,
                    "to": d.via,
                    "at": str(d.line),
                    "confidence": d.confidence,
                },
            )
        )
    return excerpts


def build_answerer(
    context: registry.Context,
    generator: Generator,
    retriever: str = "hybrid",
    min_similarity: float | None = None,
    k: int = TOP_K,
    fetch_missing: bool = True,
    max_calls: int | None = None,
) -> Answerer:
    """An Answerer over one indexed repo, with the gate set up for its embedder."""
    built = registry.build(retriever, context)
    closeness = None
    threshold = 0.0
    if retriever in registry.NEEDS_EMBEDDINGS:
        threshold = min_similarity
        if threshold is None:
            threshold = MIN_SIMILARITY.get(context.embedder.name, 0.0)
    if threshold > 0:
        # test code counts in full here: the question is whether anything at
        # all is close, not what should rank first. and it is an exact scan:
        # the index is approximate, and when it hands back a chunk that is
        # not the nearest, a question with its answer in the repo is refused
        nearest = VectorRetriever(
            context.conn, context.repo_id, context.embedder, test_weight=1.0, exact=True
        )

        def closeness(question: str) -> float:
            hits = nearest.search(question, 1)
            return hits[0].score if hits else 0.0

    return Answerer(
        context.conn,
        context.repo_id,
        built,
        generator,
        closeness=closeness,
        min_similarity=threshold,
        k=k,
        fetch_missing=fetch_missing,
        max_calls=max_calls,
    )
