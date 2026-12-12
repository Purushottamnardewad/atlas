"""What the API sends back, and how the internal types turn into it."""

from pydantic import BaseModel, Field

from atlas.answer.claude import cost
from atlas.answer.excerpts import Excerpt
from atlas.answer.model import Answer, CheckedClaim
from atlas.graph.impact import Dependent
from atlas.graph.queries import Repo, SymbolHit
from atlas.retrieval.text import is_test_path

MAX_QUESTION = 2000


class RepoOut(BaseModel):
    name: str
    commit: str | None
    files: int
    symbols: int
    # embedding models every chunk of this repo has a vector from. empty means
    # keyword search only, which is also what a repo half way through embedding gets
    embedded_with: list[str]
    # the folder it was indexed from, and whether Atlas cloned it there itself.
    # empty in demo mode, where the server's folders are nobody's business
    root_path: str
    cloned: bool


class AddRepoIn(BaseModel):
    # one or the other: a folder on this machine, or a git URL to clone
    path: str | None = Field(default=None, max_length=1000)
    url: str | None = Field(default=None, max_length=1000)
    # defaults to the folder's name, or the last part of the URL
    name: str | None = Field(default=None, max_length=100)
    # build vectors for meaning-based search after indexing. the slow part
    embed: bool = True


class RefreshIn(BaseModel):
    embed: bool = True


class JobOut(BaseModel):
    id: str
    action: str
    repo: str
    source: str
    embed: bool
    state: str
    stage: str
    done: int
    total: int
    detail: str
    files: int | None
    symbols: int | None
    started: float
    finished: float | None
    stopping: bool


class SymbolOut(BaseModel):
    kind: str
    qualified_name: str
    path: str
    start_line: int
    end_line: int
    signature: str | None = None

    @classmethod
    def of(cls, hit: SymbolHit) -> "SymbolOut":
        return cls(
            kind=hit.kind,
            qualified_name=hit.qualified_name,
            path=hit.path,
            start_line=hit.start_line,
            end_line=hit.end_line,
            signature=hit.signature,
        )


class SearchHit(SymbolOut):
    score: float
    in_tests: bool


class SearchOut(BaseModel):
    question: str
    retriever: str
    hits: list[SearchHit]


class DependentOut(BaseModel):
    symbol: SymbolOut
    # 1 uses the target itself, 2 uses something that does
    distance: int
    confidence: str
    relation: str
    # where the use is written, and which symbol one step closer it points at
    path: str
    line: int
    via: str
    in_tests: bool

    @classmethod
    def of(cls, d: Dependent) -> "DependentOut":
        return cls(
            symbol=SymbolOut.of(d.symbol),
            distance=d.distance,
            confidence=d.confidence,
            relation=d.kind,
            path=d.path,
            line=d.line,
            via=d.via,
            in_tests=is_test_path(d.path),
        )


class ImpactOut(BaseModel):
    target: SymbolOut
    depth: int
    min_confidence: str
    dependents: list[DependentOut]
    direct: int
    files: int
    in_tests: int


class Line(BaseModel):
    number: int
    text: str


class SourceOut(BaseModel):
    path: str
    start_line: int
    end_line: int
    # how long the file is, so a viewer knows whether there is more
    line_count: int
    lines: list[Line]


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=MAX_QUESTION)
    # auto lets the question decide between search and impact
    mode: str = Field(default="auto", pattern="^(auto|search|impact)$")


class CitationOut(BaseModel):
    path: str
    start_line: int
    end_line: int
    status: str
    symbols: list[str]


class StatementOut(BaseModel):
    text: str
    citations: list[CitationOut]
    # names in the text that are not in the cited lines. a reader should check these
    unsupported: list[str]

    @classmethod
    def of(cls, claim: CheckedClaim) -> "StatementOut":
        return cls(
            text=claim.text,
            citations=[
                CitationOut(
                    path=c.path,
                    start_line=c.start_line,
                    end_line=c.end_line,
                    status=c.status,
                    symbols=c.symbols,
                )
                for c in claim.citations
            ],
            unsupported=claim.unsupported,
        )


class ExcerptOut(BaseModel):
    path: str
    start_line: int
    end_line: int
    kind: str
    qualified_name: str

    @classmethod
    def of(cls, excerpt: Excerpt) -> "ExcerptOut":
        return cls(
            path=excerpt.path,
            start_line=excerpt.start_line,
            end_line=excerpt.end_line,
            kind=excerpt.kind,
            qualified_name=excerpt.qualified_name,
        )


class UsageOut(BaseModel):
    model: str | None
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float | None


class AnswerOut(BaseModel):
    question: str
    mode: str
    status: str  # answered | abstained
    # why there is no answer: no_match, not_in_excerpts, unverifiable, declined, ambiguous
    reason: str | None
    # for an answer, what it does not cover. for no answer, why not
    detail: str
    statements: list[StatementOut]
    # statements the model wrote that failed the check and were left out
    dropped: int
    # true when the first draft failed the check and the model was asked again
    repaired: bool
    # the code the model was given to answer from
    excerpts: list[ExcerptOut]
    # names of the excerpts at the end of that list that the search did not
    # find: code the first draft said was missing, fetched by name
    fetched: list[str]
    similarity: float | None
    # dependency questions: what was asked about and what the graph found
    target: SymbolOut | None
    dependents: list[DependentOut]
    # when the name in the question fits more than one symbol
    candidates: list[SymbolOut]
    usage: UsageOut
    # a demo answer kept from an earlier asking of the same question. usage is
    # what that asking cost: this one made no model call
    saved: bool = False

    @classmethod
    def of(cls, answer: Answer) -> "AnswerOut":
        return cls(
            question=answer.question,
            mode=answer.mode,
            status=answer.status,
            reason=answer.reason,
            detail=answer.detail or "",
            statements=[StatementOut.of(c) for c in answer.claims],
            dropped=len(answer.dropped),
            repaired=answer.repaired,
            excerpts=[ExcerptOut.of(e) for e in answer.excerpts],
            fetched=[e.qualified_name for e in answer.fetched],
            similarity=answer.similarity,
            target=SymbolOut.of(answer.target) if answer.target else None,
            dependents=[DependentOut.of(d) for d in answer.dependents],
            candidates=[SymbolOut.of(c) for c in answer.candidates],
            usage=UsageOut(
                model=answer.model,
                calls=answer.usage.calls,
                input_tokens=answer.usage.input_tokens,
                output_tokens=answer.usage.output_tokens,
                cost_usd=cost(answer.model, answer.usage),
            ),
        )


class Problem(BaseModel):
    detail: str


class LimitsOut(BaseModel):
    demo: bool
    # whether repositories can be added, refreshed and removed through the API
    manage_repos: bool
    # whether repositories can be added at all, and from a folder on the server
    add_repos: bool
    add_paths: bool
    # demo mode only: questions the caller may still send to the model
    asks_left_hour: int | None = None
    asks_left_today: int | None = None
    # demo mode only: true once today's budget for questions is used up
    budget_reached: bool = False
    max_question: int | None = None
    # demo mode only: public GitHub repos the caller may still add today, how
    # long one stays and how big it may be
    adds_left_today: int | None = None
    repo_hours: int | None = None
    max_repo_mb: int | None = None
    # demo mode with Turnstile on: the public key the page shows the check with
    turnstile_site_key: str | None = None


class AmbiguousSymbol(Problem):
    candidates: list[SymbolOut]


def repo_out(
    repo: Repo, files: int, symbols: int, models: list[str], cloned: bool, show_path: bool = True
) -> RepoOut:
    return RepoOut(
        name=repo.name,
        commit=repo.head_commit,
        files=files,
        symbols=symbols,
        embedded_with=models,
        root_path=repo.root_path if show_path else "",
        cloned=cloned,
    )
