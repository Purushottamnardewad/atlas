import pytest

from atlas.indexing import index_repo
from atlas.retrieval import registry
from atlas.retrieval.bm25 import BM25Retriever
from atlas.retrieval.documents import Document, StaleIndex, load_documents, own_lines
from atlas.retrieval.grep import GrepRetriever
from atlas.retrieval.text import query_terms, words
from support import write_repo


def doc(symbol_id: int, text: str) -> Document:
    return Document(symbol_id, "function", f"m.f{symbol_id}", "m.py", 1, 1, text)


def ids(hits) -> list[int]:
    return [h.symbol_id for h in hits]


# -- text --------------------------------------------------------------------


def test_words_keep_identifiers_whole():
    assert words("def parse_config(path): return HttpRequest()") == [
        "def",
        "parse_config",
        "path",
        "return",
        "httprequest",
    ]


def test_query_terms_drop_filler_and_repeats():
    assert query_terms("Where is the cache key built, and how is the key hashed?") == [
        "cache",
        "key",
        "built",
        "hashed",
    ]


def test_query_terms_keep_words_that_matter_in_code():
    assert query_terms("how do I get or set it") == ["get", "set"]


# -- documents ---------------------------------------------------------------


def test_own_lines_leave_out_children():
    assert own_lines(1, 10, [(3, 5), (8, 9)]) == [1, 2, 6, 7, 10]
    assert own_lines(4, 6, []) == [4, 5, 6]


SOURCE = """
import os

LIMIT = 3

class Basket:
    \"\"\"Holds items.\"\"\"

    size = 0

    def add(self, item):
        self.size += 1

def total(basket):
    return basket.size
"""


@pytest.mark.db
def test_every_line_lands_in_exactly_one_document(db, tmp_path):
    root = write_repo(tmp_path / "shop", {"shop.py": SOURCE})
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]

    documents = {d.qualified_name: d for d in load_documents(db, repo_id)}

    assert documents["shop"].text.split() == ["import", "os", "LIMIT", "=", "3"]
    assert "def add" not in documents["shop.Basket"].text
    assert "size = 0" in documents["shop.Basket"].text
    assert documents["shop.Basket.add"].text.strip().startswith("def add(self, item):")
    assert documents["shop.total"].kind == "function"

    source_lines = [line for line in (root / "shop.py").read_text().splitlines() if line.strip()]
    document_lines = [
        line for d in documents.values() for line in d.text.splitlines() if line.strip()
    ]
    assert sorted(document_lines) == sorted(source_lines)


@pytest.mark.db
def test_file_edited_after_indexing_is_refused(db, tmp_path):
    root = write_repo(tmp_path / "shop", {"shop.py": SOURCE})
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]

    (root / "shop.py").write_text("# everything moved\n" + SOURCE)

    with pytest.raises(StaleIndex, match="shop.py changed"):
        load_documents(db, repo_id)


# -- grep --------------------------------------------------------------------


def test_grep_ranks_by_how_many_keywords_match():
    retriever = GrepRetriever(
        [
            doc(1, "def send(): open_socket()"),
            doc(2, "def retry_payment(): charge(); retry()"),
            doc(3, "def payment(): pass"),
        ]
    )

    assert ids(retriever.search("where is payment retry handled", 10)) == [2, 3]


def test_grep_matches_inside_identifiers_and_ignores_case():
    retriever = GrepRetriever([doc(1, "class CsrfViewMiddleware: pass"), doc(2, "x = 1")])

    assert ids(retriever.search("csrf middleware", 10)) == [1]


def test_grep_breaks_ties_by_number_of_occurrences():
    retriever = GrepRetriever([doc(1, "token"), doc(2, "token token token")])

    assert ids(retriever.search("token", 10)) == [2, 1]


def test_grep_with_nothing_to_search_for():
    retriever = GrepRetriever([doc(1, "anything")])

    assert retriever.search("where is the", 10) == []
    assert retriever.search("zebra", 10) == []


# -- bm25 --------------------------------------------------------------------


def test_bm25_weights_rare_words_above_common_ones():
    filler = [doc(i, "request response handler") for i in range(10, 30)]
    retriever = BM25Retriever(
        [
            doc(1, "request request request handler"),
            doc(2, "request throttle"),
            *filler,
        ]
    )

    # `request` is everywhere, `throttle` is in one place
    assert ids(retriever.search("request throttle", 1)) == [2]


def test_bm25_prefers_the_shorter_document_for_the_same_match():
    padding = " ".join(f"word{i}" for i in range(200))
    retriever = BM25Retriever([doc(1, f"throttle {padding}"), doc(2, "throttle limit")])

    assert ids(retriever.search("throttle", 2)) == [2, 1]


def test_bm25_does_not_look_inside_identifiers():
    # the gap that identifier splitting closes later
    retriever = BM25Retriever([doc(1, "def get_host(): pass"), doc(2, "host = 1")])

    assert ids(retriever.search("host", 10)) == [2]


def test_bm25_unknown_words_and_empty_corpus():
    assert BM25Retriever([doc(1, "alpha")]).search("zebra", 5) == []
    assert BM25Retriever([]).search("alpha", 5) == []


def test_bm25_ties_are_stable():
    retriever = BM25Retriever([doc(i, "same text") for i in (5, 3, 9)])

    assert ids(retriever.search("same", 3)) == [5, 3, 9]


def test_registry():
    documents = [doc(1, "alpha")]

    assert registry.build("grep", documents).name == "grep"
    assert registry.build("bm25", documents).name == "bm25"
    with pytest.raises(ValueError, match="choose from: bm25, grep"):
        registry.build("magic", documents)
