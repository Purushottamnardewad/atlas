"""Cut a file into the pieces that get searched.

One chunk per symbol when it fits. A symbol's chunk is its own lines only:
nested definitions are cut out and become chunks of their own, so no line of
a file is stored twice. Long symbols are split into pieces of similar size.

Each chunk keeps the line number of every line in it. The numbers can have
gaps (a class body with its methods removed), and anything that later cites
this text needs to know which lines it is really pointing at.
"""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass

from atlas.embedding.store import content_hash
from atlas.parsing import ParsedFile
from atlas.retrieval.text import code_terms, keyword_header

# about 400 tokens of code. small enough for any embedding model's window and
# for a chunk to be about one thing
MAX_CHARS = 1500


@dataclass(slots=True)
class ChunkDraft:
    symbol: int  # index into ParsedFile.symbols
    ordinal: int
    line_numbers: list[int]
    text: str
    terms: dict[str, int]  # keyword term -> how often it occurs
    token_count: int
    content_hash: str


def own_lines(start: int, end: int, children: list[tuple[int, int]]) -> list[int]:
    """Line numbers in start..end that no child span covers."""
    covered = set()
    for child_start, child_end in children:
        covered.update(range(child_start, child_end + 1))
    return [n for n in range(start, end + 1) if n not in covered]


def split_lines(
    lines: list[tuple[int, str]], max_chars: int = MAX_CHARS
) -> list[list[tuple[int, str]]]:
    """Split numbered lines into consecutive pieces of roughly equal size.

    Aiming for equal pieces instead of filling each one avoids ending on a
    two-line leftover that is useless on its own.
    """
    total = sum(len(text) + 1 for _, text in lines)
    if total <= max_chars:
        return [lines]
    target = total / math.ceil(total / max_chars)
    pieces: list[list[tuple[int, str]]] = [[]]
    size = 0.0
    for number, text in lines:
        if pieces[-1] and size + (len(text) + 1) / 2 > target * len(pieces):
            pieces.append([])
        pieces[-1].append((number, text))
        size += len(text) + 1
    return pieces


def chunk_file(source: bytes, path: str, parsed: ParsedFile) -> list[ChunkDraft]:
    file_lines = source.decode("utf-8", "replace").splitlines()
    child_spans: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for symbol in parsed.symbols:
        if symbol.parent is not None:
            child_spans[symbol.parent].append((symbol.start_line, symbol.end_line))

    chunks = []
    for index, symbol in enumerate(parsed.symbols):
        numbers = own_lines(
            symbol.start_line, min(symbol.end_line, len(file_lines)), child_spans[index]
        )
        lines = [(n, file_lines[n - 1]) for n in numbers]
        # leading and trailing blank lines carry nothing
        while lines and not lines[0][1].strip():
            lines.pop(0)
        while lines and not lines[-1][1].strip():
            lines.pop()
        if not lines:
            continue
        header = keyword_header(path, symbol.qualified_name)
        for ordinal, piece in enumerate(split_lines(lines)):
            text = "\n".join(line for _, line in piece)
            terms = Counter(code_terms(f"{header}\n{text}"))
            chunks.append(
                ChunkDraft(
                    symbol=index,
                    ordinal=ordinal,
                    line_numbers=[n for n, _ in piece],
                    text=text,
                    terms=dict(terms),
                    token_count=sum(terms.values()),
                    content_hash=content_hash(path, symbol.kind, symbol.qualified_name, text),
                )
            )
    return chunks
