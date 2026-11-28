"""The text each symbol is searched by.

A symbol's document is its own lines with nested definitions cut out: a class
is its header, docstring and attributes, and each method is a document of its
own. The module gets whatever is left at the top level (imports, constants).
So every line of a file lands in exactly one document, and a match always
points at the smallest symbol that contains it.
"""

from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import psycopg

from atlas.indexing.discover import blob_sha


class StaleIndex(Exception):
    pass


@dataclass(slots=True)
class Document:
    symbol_id: int
    kind: str
    qualified_name: str
    path: str
    start_line: int
    end_line: int
    text: str


def own_lines(start: int, end: int, children: list[tuple[int, int]]) -> list[int]:
    """Line numbers in start..end that no child span covers."""
    covered = set()
    for child_start, child_end in children:
        covered.update(range(child_start, child_end + 1))
    return [n for n in range(start, end + 1) if n not in covered]


def load_documents(conn: psycopg.Connection, repo_id: int) -> list[Document]:
    root_path = conn.execute("select root_path from repos where id = %s", (repo_id,)).fetchone()[0]
    root = Path(root_path)

    files = conn.execute(
        "select id, path, blob_sha from files where repo_id = %s order by path", (repo_id,)
    ).fetchall()
    by_file: dict[int, list[tuple]] = defaultdict(list)
    for row in conn.execute(
        "select id, file_id, parent_id, kind, qualified_name, start_line, end_line"
        " from symbols where repo_id = %s order by id",
        (repo_id,),
    ):
        by_file[row[1]].append(row)

    documents = []
    for file_id, path, sha in files:
        try:
            data = (root / path).read_bytes()
        except FileNotFoundError:
            data = None
        if data is None or blob_sha(data) != sha:
            # line numbers in the index would point at the wrong text
            raise StaleIndex(f"{path} changed since it was indexed, run `atlas index` again")
        lines = data.decode("utf-8", "replace").splitlines()

        symbols = by_file[file_id]
        child_spans: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for _, _, parent_id, _, _, start, end in symbols:
            if parent_id is not None:
                child_spans[parent_id].append((start, end))

        for symbol_id, _, _, kind, qualified_name, start, end in symbols:
            numbers = own_lines(start, min(end, len(lines)), child_spans[symbol_id])
            text = "\n".join(lines[n - 1] for n in numbers)
            if text.strip():
                documents.append(Document(symbol_id, kind, qualified_name, path, start, end, text))
    return documents
