"""The shapes an answer goes through.

Draft is what the model writes: statements, each with the lines it says back
them up. Nothing in a Draft is trusted. The Checked* classes are the same
thing after the verifier has looked at every citation, and Answer is what the
caller gets back.
"""

from dataclasses import dataclass, field

from pydantic import BaseModel, ConfigDict, Field

from atlas.answer.excerpts import Excerpt
from atlas.graph.impact import Dependent
from atlas.graph.queries import SymbolHit


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(description="File path, copied from the label of the excerpt.")
    start_line: int = Field(description="First line of the range, as numbered in the excerpt.")
    end_line: int = Field(description="Last line of the range. Same as start_line for one line.")


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(description="One or two sentences. Identifiers in backticks.")
    citations: list[Citation] = Field(description="The lines that show what the text says.")


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answerable: bool = Field(
        description="False when the excerpts do not show what the question asks about."
    )
    claims: list[Claim] = Field(description="The answer. Empty when answerable is false.")
    missing: str = Field(
        description="What the excerpts do not cover, in a sentence. Empty when nothing is missing."
    )


# what the verifier can say about one citation
OK = "ok"
NO_SUCH_FILE = "no_such_file"
NO_SUCH_LINES = "no_such_lines"
NOT_SHOWN = "not_shown"


@dataclass(slots=True)
class CheckedCitation:
    path: str
    start_line: int
    end_line: int
    status: str
    # the symbols the range falls in, for showing next to the location
    symbols: list[str] = field(default_factory=list)

    @property
    def location(self) -> str:
        if self.start_line == self.end_line:
            return f"{self.path}:{self.start_line}"
        return f"{self.path}:{self.start_line}-{self.end_line}"


@dataclass(slots=True)
class CheckedClaim:
    text: str
    citations: list[CheckedCitation]
    # identifiers the text names that are nowhere in the lines it cites
    unsupported: list[str] = field(default_factory=list)

    @property
    def grounded(self) -> bool:
        return any(c.status == OK for c in self.citations)

    @property
    def verified(self) -> bool:
        return (
            bool(self.citations)
            and all(c.status == OK for c in self.citations)
            and not self.unsupported
        )


@dataclass(slots=True)
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: "Usage") -> None:
        self.calls += other.calls
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens


# why there is no answer
NO_MATCH = "no_match"  # nothing in the index is close to the question
NOT_IN_EXCERPTS = "not_in_excerpts"  # the model read the excerpts and said so
UNVERIFIABLE = "unverifiable"  # it answered, but no statement survived the check
DECLINED = "declined"  # the model refused or produced nothing usable
AMBIGUOUS = "ambiguous"  # a dependency question about a name several symbols share


@dataclass(slots=True)
class Answer:
    question: str
    mode: str  # search | impact
    status: str  # answered | abstained
    reason: str | None = None
    detail: str = ""
    claims: list[CheckedClaim] = field(default_factory=list)
    dropped: list[CheckedClaim] = field(default_factory=list)
    excerpts: list[Excerpt] = field(default_factory=list)
    # the excerpts at the end of that list that the search did not find: code
    # the first draft said was missing, fetched by name
    fetched: list[Excerpt] = field(default_factory=list)
    # every draft as the verifier saw it, in order. two when a repair was asked
    # for. a first draft that was replaced after a fetch is not among them
    attempts: list[list[CheckedClaim]] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    model: str | None = None
    similarity: float | None = None
    # dependency questions only: what was asked about and what the graph says
    target: SymbolHit | None = None
    dependents: list[Dependent] = field(default_factory=list)
    candidates: list[SymbolHit] = field(default_factory=list)

    @property
    def answered(self) -> bool:
        return self.status == "answered"

    @property
    def repaired(self) -> bool:
        return len(self.attempts) > 1
