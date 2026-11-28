"""Decide which of the two questions is being asked.

"Where is X done" goes to search. "What depends on X" is answered from the
graph, which knows it exactly, instead of hoping search turns up every caller.
A question only takes the graph route when it both reads like a dependency
question and names a symbol the index has. Everything else is a search.
"""

import re
from dataclasses import dataclass, field

import psycopg

from atlas.graph.queries import SymbolHit, lookup_symbol

_INTENT = re.compile(
    r"""
      \b(depends?|depending|relies|rely)\s+on\b
    | \b(who|what|which\s+\w+)\s+(calls?|uses?|imports?|references?|subclass(es)?|overrides?
                                 |inherits?\s+from|extends?)\b
    | \b(callers?|users?|usages?|uses|dependents?|subclasses|references?)\s+(of|to)\b
    | \bwhere\s+(is|are)\b.*\b(used|called|referenced|imported|subclassed|overridden)\b
    | \b(is|are)\b.*\b(used|called|referenced)\s+anywhere\b
    | \bwhat\s+(would|will|could|might|can|does)\s+.*\b(break|affect)
    | \b(impact|blast\s+radius)\s+of\b
    | \bif\s+(i|we|you)\s+(change|remove|delete|rename|touch)
    | \bsafe\s+to\s+(change|remove|delete|rename)\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

_BACKTICKED = re.compile(r"`([^`]+)`")
_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*[A-Za-z0-9_]")


@dataclass(slots=True)
class Route:
    mode: str  # search | impact
    # impact only: what the name in the question could be. more than one
    # distinct symbol means the question has to be more specific
    matches: list[SymbolHit] = field(default_factory=list)

    @property
    def ambiguous(self) -> bool:
        return len({(m.qualified_name, m.path) for m in self.matches}) > 1


def asks_about_dependents(question: str) -> bool:
    return _INTENT.search(question) is not None


def named_symbols(question: str) -> list[str]:
    """Things in the question that look like code names, most explicit first."""
    names = [span.strip().removesuffix("()") for span in _BACKTICKED.findall(question)]
    prose = _BACKTICKED.sub(" ", question)
    for index, token in enumerate(_TOKEN.findall(prose)):
        looks_like_code = (
            "_" in token
            or "." in token
            or any(c.isupper() for c in token[1:])
            # a capitalised word in the middle of a sentence: Paginator
            or (token[0].isupper() and index > 0)
        )
        if looks_like_code and token not in names:
            names.append(token)
    return names


def route(
    conn: psycopg.Connection, repo_id: int, question: str, assume_dependents: bool = False
) -> Route:
    """assume_dependents skips the wording test, for callers that already know."""
    if not assume_dependents and not asks_about_dependents(question):
        return Route("search")
    names = named_symbols(question)
    if assume_dependents:
        # the whole thing may just be a name: `atlas ask --mode impact Paginator`
        names.insert(0, question.strip().strip("`"))
    for name in names:
        matches = lookup_symbol(conn, repo_id, name)
        if matches:
            return Route("impact", matches)
    return Route("search")
