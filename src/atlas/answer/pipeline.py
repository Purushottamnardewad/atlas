"""From a question to an answer whose citations have been checked.

    route      is this "where is X" or "what depends on X"
    retrieve   search, or walk the graph
    gate       give up early when nothing in the index is close
    generate   the model writes statements with citations
    verify     every citation is checked against the repository
    repair     one more try if something failed, with the failures spelled out
    settle     drop what still fails

The model is asked at most twice. What it says is never shown unchecked.
"""

from collections.abc import Callable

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
from atlas.answer.route import Route, route
from atlas.answer.verify import check_claims, clean_path, has_problems, known_files, settle
from atlas.graph.impact import Dependent, dependents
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
CHECKED = "checked"

Progress = Callable[[str, Answer], None]


def _quiet(stage: str, answer: Answer) -> None:
    pass


# dependents the model gets code for. the rest are counted, and the caller
# still has the full list from the graph
MAX_DEPENDENTS_SHOWN = 25
# lines kept on each side of the line where a dependent uses the target
AROUND = 3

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
        return self._grounded(answer, prompt.SEARCH_SYSTEM, message, tell)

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

    def _grounded(self, answer: Answer, system: str, message: str, tell: Progress) -> Answer:
        tell(WRITING, answer)
        first = self._generator.generate(system, message)
        answer.usage.add(first.usage)
        draft = first.draft
        if draft is None:
            answer.reason = DECLINED
            answer.detail = f"the model returned nothing usable (stopped on {first.stop_reason})"
            return answer
        if not draft.answerable or not draft.claims:
            answer.reason = NOT_IN_EXCERPTS
            answer.detail = draft.missing
            return answer

        checked = self._check(draft, answer.excerpts)
        answer.attempts.append(checked)
        tell(CHECKED, answer)
        missing = draft.missing
        if has_problems(checked):
            tell(WRITING, answer)
            second = self._generator.generate(system, f"{message}\n\n{prompt.repair_note(checked)}")
            answer.usage.add(second.usage)
            again = second.draft
            if again is not None and again.answerable and again.claims:
                rechecked = self._check(again, answer.excerpts)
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

    def _check(self, draft: Draft, excerpts: list[Excerpt]) -> list[CheckedClaim]:
        cited = sorted({clean_path(c.path) for claim in draft.claims for c in claim.citations})
        files = known_files(self._conn, self._repo_id, cited)
        return check_claims(draft.claims, excerpts, files)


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
        # all is close, not what should rank first
        nearest = VectorRetriever(context.conn, context.repo_id, context.embedder, test_weight=1.0)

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
    )
