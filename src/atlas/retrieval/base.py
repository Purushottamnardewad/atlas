from dataclasses import dataclass
from typing import Protocol


@dataclass(slots=True, frozen=True)
class Hit:
    symbol_id: int
    score: float


class Retriever(Protocol):
    """Anything that can rank symbols for a question.

    Every retriever returns symbol ids, best first. Keeping the unit the same
    for all of them is what makes their scores comparable.
    """

    name: str

    def search(self, query: str, k: int) -> list[Hit]: ...
