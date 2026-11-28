"""Check symbol extraction against CPython's own parser.

tree-sitter and `ast` are two unrelated parsers. If they agree on every def and
class in a file (kind, qualified name, first and last line) the extractor is
doing its job. The files used are this project's own source, so the check runs
anywhere without downloading anything.
"""

from pathlib import Path

import pytest

from support import symbol_mismatches

ROOT = Path(__file__).resolve().parent.parent
FILES = sorted([*ROOT.glob("src/**/*.py"), *ROOT.glob("tests/**/*.py")])


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_symbols_match_ast(path):
    assert symbol_mismatches(path.read_bytes()) == []


def test_trailing_comment_in_a_body_is_not_a_mismatch():
    source = b"""class Form:
    "docstring"

    # explains why this class is empty
    # over two lines


def after():
    pass
"""

    assert symbol_mismatches(source) == []
