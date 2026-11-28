"""The code that is put in front of the model.

An excerpt is a symbol's own lines as the index stored them, each with its
real line number. The verifier later accepts a citation only if every line in
it was part of some excerpt, so this module is also the record of what the
model was allowed to know.
"""

from collections import defaultdict
from dataclasses import dataclass, field

import psycopg

from atlas.graph.queries import symbols_by_id

# a symbol longer than this is cut off, with a note saying which lines are gone
PER_SYMBOL_CHARS = 6000
# all excerpts together. about 10k tokens of code
TOTAL_CHARS = 36000


@dataclass(slots=True)
class Excerpt:
    path: str
    kind: str
    qualified_name: str
    lines: list[tuple[int, str]]
    # (first, last) line of the rest of the symbol when it does not end where
    # the shown lines do: it was too long, or it ends in nested definitions
    cut: tuple[int, int] | None = None
    # extra facts for the label, e.g. how a dependent uses the target
    notes: dict[str, str] = field(default_factory=dict)

    @property
    def start_line(self) -> int:
        return self.lines[0][0]

    @property
    def end_line(self) -> int:
        return self.lines[-1][0]

    @property
    def location(self) -> str:
        return f"{self.path}:{self.start_line}-{self.end_line}"


def symbol_lines(conn: psycopg.Connection, symbol_ids: list[int]) -> dict[int, list[list]]:
    """Each symbol's stored chunks, as lists of (line number, text)."""
    chunks: dict[int, list[list]] = defaultdict(list)
    for symbol_id, numbers, text in conn.execute(
        "select symbol_id, line_numbers, text from chunks"
        " where symbol_id = any(%s) order by symbol_id, ordinal",
        (symbol_ids,),
    ):
        chunks[symbol_id].append(list(zip(numbers, text.split("\n"), strict=True)))
    return chunks


def load_excerpts(
    conn: psycopg.Connection,
    symbol_ids: list[int],
    per_symbol: int = PER_SYMBOL_CHARS,
    total: int = TOTAL_CHARS,
) -> list[Excerpt]:
    """Excerpts for these symbols, in the order given, until the budget runs out."""
    info = symbols_by_id(conn, symbol_ids)
    chunks = symbol_lines(conn, symbol_ids)
    excerpts: list[Excerpt] = []
    used = 0
    for symbol_id in symbol_ids:
        pieces = chunks.get(symbol_id)
        if not pieces:
            continue
        shown: list[tuple[int, str]] = []
        size = 0
        cut = None
        for piece in pieces:
            piece_size = sum(len(text) + 1 for _, text in piece)
            if shown and size + piece_size > per_symbol:
                cut = (piece[0][0], pieces[-1][-1][0])
                break
            shown += piece
            size += piece_size
        if excerpts and used + size > total:
            break
        used += size
        symbol = info[symbol_id]
        if cut is None and symbol.end_line > shown[-1][0]:
            # a class that ends in methods: its own lines stop early
            cut = (shown[-1][0] + 1, symbol.end_line)
        excerpts.append(
            Excerpt(
                path=symbol.path,
                kind=symbol.kind,
                qualified_name=symbol.qualified_name,
                lines=shown,
                cut=cut,
            )
        )
    return excerpts


def render(excerpts: list[Excerpt]) -> str:
    """The excerpts as the model reads them."""
    blocks = []
    for excerpt in excerpts:
        attributes = {
            "file": excerpt.path,
            "lines": f"{excerpt.start_line}-{excerpt.end_line}",
            "symbol": excerpt.qualified_name,
            "kind": excerpt.kind,
            **excerpt.notes,
        }
        label = " ".join(f'{key}="{value}"' for key, value in attributes.items())
        body = []
        previous = None
        for number, text in excerpt.lines:
            # nested definitions are cut out of their parent and leave a gap
            if previous is not None and number > previous + 1:
                body.append(f"[lines {previous + 1}-{number - 1} are not shown]")
            body.append(f"{number}: {text}")
            previous = number
        if excerpt.cut:
            body.append(f"[lines {excerpt.cut[0]}-{excerpt.cut[1]} are not shown]")
        blocks.append(f"<excerpt {label}>\n" + "\n".join(body) + "\n</excerpt>")
    return "\n\n".join(blocks)


def shown_lines(excerpts: list[Excerpt]) -> dict[str, dict[int, str]]:
    """path -> line number -> text, over everything the model saw."""
    shown: dict[str, dict[int, str]] = defaultdict(dict)
    for excerpt in excerpts:
        shown[excerpt.path].update(excerpt.lines)
    return shown
