from atlas.indexing.chunker import MAX_CHARS, chunk_file, split_lines
from atlas.parsing import parse_python


def numbered(texts: list[str], start: int = 1) -> list[tuple[int, str]]:
    return list(enumerate(texts, start=start))


def test_short_text_is_one_piece():
    lines = numbered(["def f():", "    return 1"])

    assert split_lines(lines) == [lines]


def test_long_text_is_split_into_similar_sized_pieces():
    lines = numbered([f"    value_{i} = compute({i})" for i in range(200)])

    pieces = split_lines(lines)

    sizes = [sum(len(text) + 1 for _, text in piece) for piece in pieces]
    assert len(pieces) > 1
    assert max(sizes) <= MAX_CHARS * 1.1
    # no runt at the end
    assert min(sizes) > max(sizes) * 0.7
    # nothing lost, nothing reordered
    assert [line for piece in pieces for line in piece] == lines


def test_a_single_huge_line_is_not_dropped():
    lines = numbered(["x = '" + "a" * 5000 + "'", "y = 1"])

    pieces = split_lines(lines)

    assert [line for piece in pieces for line in piece] == lines


SOURCE = b'''"""Module doc."""

import os

LIMIT = 3


class Basket:
    """Holds items."""

    size = 0

    def add(self, item):
        self.size += 1

    def clear(self):
        self.size = 0


def total(basket):
    return basket.size
'''


def chunks_by_name(source: bytes, path: str = "shop/basket.py"):
    parsed = parse_python(source, "shop.basket")
    chunks = chunk_file(source, path, parsed)
    return {parsed.symbols[c.symbol].qualified_name: c for c in chunks}, chunks


def test_each_symbol_gets_its_own_lines_only():
    by_name, chunks = chunks_by_name(SOURCE)

    assert set(by_name) == {
        "shop.basket",
        "shop.basket.Basket",
        "shop.basket.Basket.add",
        "shop.basket.Basket.clear",
        "shop.basket.total",
    }
    assert "def add" not in by_name["shop.basket.Basket"].text
    assert by_name["shop.basket.Basket"].text.splitlines()[0] == "class Basket:"
    assert by_name["shop.basket.Basket.add"].text == (
        "    def add(self, item):\n        self.size += 1"
    )
    assert all(c.ordinal == 0 for c in chunks)


def test_line_numbers_follow_the_text_and_can_have_gaps():
    by_name, _ = chunks_by_name(SOURCE)

    module = by_name["shop.basket"]
    # the module keeps its docstring, import and constant. the class and the
    # function in between are other chunks
    assert module.line_numbers == [1, 2, 3, 4, 5]
    assert by_name["shop.basket.Basket.add"].line_numbers == [13, 14]
    assert by_name["shop.basket.total"].line_numbers == [20, 21]
    for chunk in by_name.values():
        assert len(chunk.line_numbers) == len(chunk.text.splitlines())


def test_every_line_of_code_is_in_exactly_one_chunk():
    _, chunks = chunks_by_name(SOURCE)

    numbers = [n for c in chunks for n in c.line_numbers]
    source_lines = SOURCE.decode().splitlines()
    code_lines = [i for i, line in enumerate(source_lines, start=1) if line.strip()]

    assert len(numbers) == len(set(numbers))
    assert set(code_lines) <= set(numbers)


def test_terms_include_the_path_and_name():
    by_name, _ = chunks_by_name(SOURCE)

    add = by_name["shop.basket.Basket.add"]
    # `basket` is in the path, the module and the class name, not in the body
    assert add.terms["basket"] >= 3
    assert add.terms["size"] == 1
    assert add.token_count == sum(add.terms.values())


def test_long_function_becomes_several_chunks():
    body = "\n".join(f"    total += step_{i}(value)" for i in range(150))
    source = f"def run(value):\n    total = 0\n{body}\n    return total\n".encode()

    _, chunks = chunks_by_name(source)

    assert len(chunks) >= 3
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    assert chunks[0].text.startswith("def run(value):")
    assert chunks[-1].text.endswith("return total")
    # consecutive and complete
    numbers = [n for c in chunks for n in c.line_numbers]
    assert numbers == list(range(1, len(source.decode().splitlines()) + 1))


def test_symbol_with_nothing_of_its_own_gets_no_chunk():
    source = b"def only():\n    pass\n"

    by_name, _ = chunks_by_name(source)

    # the module's text is entirely the function
    assert set(by_name) == {"shop.basket.only"}
