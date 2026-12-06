"""Check a draft answer against the repository. No model involved.

A citation passes when three things hold:

  1. the file is in the index,
  2. the line range exists in it,
  3. every line of the range was in an excerpt the model was given.

The third one is the strict part. A range the model never saw is a guess,
even when it happens to land on the right function, and a guess that looks
like a citation is exactly what this is here to stop. Blank lines between two
shown stretches are let through, since nothing can be claimed about them.

A statement is then checked against the lines it cites: every identifier it
names has to occur in them, in the name of the symbol they belong to, or in
the path. This does not prove the statement is true. It catches the common way
of being wrong, which is describing one function and pointing at another.
"""

import keyword
import re
from dataclasses import dataclass

import psycopg

from atlas.answer.excerpts import Excerpt, shown_lines
from atlas.answer.model import (
    NO_SUCH_FILE,
    NO_SUCH_LINES,
    NOT_SHOWN,
    OK,
    CheckedCitation,
    CheckedClaim,
    Claim,
)

_CODE_SPAN = re.compile(r"`([^`]+)`")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
# "%s__iexact" names __iexact, not s__iexact. the directive goes, and the name
# inside a %(name)s stays
_FORMAT_DIRECTIVE = re.compile(r"%(?:\((\w+)\))?[sdrif]")
# outside backticks only names with an underscore are taken to be code.
# CamelCase would catch JavaScript and PostgreSQL
_SNAKE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+\b")

# words that turn up in code spans without naming anything in particular
_NOT_NAMES = set(keyword.kwlist) | {"self", "cls", "py", "args", "kwargs"}


@dataclass(slots=True)
class KnownFile:
    line_count: int
    # every line the index has text for. lines missing here are blank
    text: dict[int, str]


def known_files(conn: psycopg.Connection, repo_id: int, paths: list[str]) -> dict[str, KnownFile]:
    """What the index knows about these paths. Paths it has never seen are left out."""
    files = {
        path: KnownFile(line_count, {})
        for path, line_count in conn.execute(
            "select path, line_count from files where repo_id = %s and path = any(%s)",
            (repo_id, paths),
        )
    }
    for path, numbers, text in conn.execute(
        "select f.path, c.line_numbers, c.text from chunks c join files f on f.id = c.file_id"
        " where f.repo_id = %s and f.path = any(%s)",
        (repo_id, list(files)),
    ):
        files[path].text.update(zip(numbers, text.split("\n"), strict=True))
    return files


def clean_path(path: str) -> str:
    path = path.strip().strip("`")
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


def named_identifiers(text: str) -> list[str]:
    """The code names a statement mentions, in the order they appear."""
    found: list[str] = []
    spans = _CODE_SPAN.findall(text)
    prose = _CODE_SPAN.sub(" ", text)
    for chunk in spans:
        found += _IDENTIFIER.findall(chunk)
    found += [match.group(0) for match in _SNAKE.finditer(prose)]
    names = []
    for name in found:
        if len(name) > 1 and name not in _NOT_NAMES and name not in names:
            names.append(name)
    return names


def check_claims(
    claims: list[Claim], excerpts: list[Excerpt], files: dict[str, KnownFile]
) -> list[CheckedClaim]:
    shown = shown_lines(excerpts)
    checked = []
    for claim in claims:
        citations = []
        evidence: set[str] = set()
        for citation in claim.citations:
            path = clean_path(citation.path)
            first, last = citation.start_line, citation.end_line
            status = _status(path, first, last, shown, files)
            symbols = []
            if status == OK:
                for excerpt in excerpts:
                    if excerpt.path == path and any(first <= n <= last for n, _ in excerpt.lines):
                        symbols.append(excerpt.qualified_name)
                cited = "\n".join(shown[path].get(n, "") for n in range(first, last + 1))
                evidence.update(_IDENTIFIER.findall(cited))
                evidence.update(_IDENTIFIER.findall(_FORMAT_DIRECTIVE.sub(r" \1 ", cited)))
                evidence.update(_IDENTIFIER.findall(path))
                for name in symbols:
                    evidence.update(name.split("."))
            citations.append(CheckedCitation(path, first, last, status, symbols))
        unsupported = []
        if evidence:
            unsupported = [n for n in named_identifiers(claim.text) if n not in evidence]
        checked.append(CheckedClaim(claim.text, citations, unsupported))
    return checked


def _status(
    path: str,
    first: int,
    last: int,
    shown: dict[str, dict[int, str]],
    files: dict[str, KnownFile],
) -> str:
    known = files.get(path)
    if known is None:
        return NO_SUCH_FILE
    if not 1 <= first <= last <= known.line_count:
        return NO_SUCH_LINES
    seen = shown.get(path, {})
    cited = range(first, last + 1)
    if not any(n in seen for n in cited):
        return NOT_SHOWN
    for n in cited:
        if n not in seen and known.text.get(n, "").strip():
            return NOT_SHOWN
    return OK


def has_problems(claims: list[CheckedClaim]) -> bool:
    return any(not claim.verified for claim in claims)


def settle(claims: list[CheckedClaim]) -> tuple[list[CheckedClaim], list[CheckedClaim]]:
    """What is left once nothing more will be fixed: (kept, dropped).

    Citations that failed are removed. A statement with none left is dropped.
    A statement that keeps a citation but names things its lines don't contain
    stays, marked through `unsupported`, so the reader is told to look twice.
    """
    kept, dropped = [], []
    for claim in claims:
        good = [c for c in claim.citations if c.status == OK]
        if good:
            kept.append(CheckedClaim(claim.text, good, claim.unsupported))
        else:
            dropped.append(claim)
    return kept, dropped
