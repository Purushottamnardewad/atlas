import pytest

from atlas.indexing import index_repo
from atlas.retrieval.bm25 import BM25Retriever
from atlas.retrieval.documents import Document
from atlas.retrieval.keyword import KeywordRetriever
from atlas.retrieval.text import code_query_terms, code_terms, keyword_header
from support import write_repo

pytestmark = pytest.mark.db

SHOP = {
    "shop/__init__.py": "",
    "shop/payments.py": '''
        class Gateway:
            """Talks to the card processor."""

            def capture(self, amount):
                """Take the money that was authorised earlier."""
                return self.client.capture(amount)

            def refund(self, amount):
                """Give money back to the customer."""
                return self.client.refund(amount)

        def retry_failed_payment(payment):
            """Try a declined card again after a delay."""
            payment.attempts += 1
            return Gateway().capture(payment.amount)
    ''',
    "shop/orders.py": '''
        def place_order(cart):
            """Turn a cart into an order and charge for it."""
            return cart.total()
    ''',
    "tests/test_payments.py": """
        def test_retry_failed_payment_retries_the_payment():
            payment = make_payment()
            retry_failed_payment(payment)
            retry_failed_payment(payment)
            assert payment.attempts == 2
    """,
}


@pytest.fixture
def shop(db, tmp_path):
    report = index_repo(db, write_repo(tmp_path / "shop", SHOP))
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    return db, repo_id


def names(conn, hits) -> list[str]:
    rows = dict(
        conn.execute(
            "select id, qualified_name from symbols where id = any(%s)",
            ([h.symbol_id for h in hits],),
        ).fetchall()
    )
    return [rows[h.symbol_id] for h in hits]


def test_finds_code_by_what_it_does(shop):
    conn, repo_id = shop
    retriever = KeywordRetriever(conn, repo_id)

    assert names(conn, retriever.search("where is money given back to customers", 3))[0] == (
        "shop.payments.Gateway.refund"
    )
    # "retrying" and "payments" only meet the code through stemming
    assert names(conn, retriever.search("retrying payments that failed", 3))[0] == (
        "shop.payments.retry_failed_payment"
    )


def test_name_and_path_are_searchable_even_when_the_body_does_not_say_them(shop):
    conn, repo_id = shop
    retriever = KeywordRetriever(conn, repo_id)

    # the body of place_order never says "orders", its file name does
    assert names(conn, retriever.search("orders", 1)) == ["shop.orders.place_order"]


def test_test_code_is_weighted_down_by_default(shop):
    conn, repo_id = shop
    question = "retry failed payment"
    test_name = "test_payments.test_retry_failed_payment_retries_the_payment"

    equal = names(conn, KeywordRetriever(conn, repo_id, test_weight=1.0).search(question, 2))
    default = names(conn, KeywordRetriever(conn, repo_id).search(question, 2))

    # the test says the words more often than the function it tests
    assert equal[0] == test_name
    assert default == ["shop.payments.retry_failed_payment", test_name]


def test_scores_match_a_plain_python_bm25(shop):
    """The SQL is supposed to be BM25 and nothing else. Check it against one."""
    conn, repo_id = shop
    rows = conn.execute(
        """
        select c.symbol_id, f.path, s.qualified_name, c.text
        from chunks c join symbols s on s.id = c.symbol_id join files f on f.id = c.file_id
        where c.repo_id = %s
        """,
        (repo_id,),
    ).fetchall()
    documents = [
        Document(symbol_id, "", name, path, 0, 0, f"{keyword_header(path, name)}\n{text}")
        for symbol_id, path, name, text in rows
    ]
    reference = BM25Retriever(documents, tokenize=code_terms, query_tokenize=code_query_terms)
    in_postgres = KeywordRetriever(conn, repo_id, test_weight=1.0)

    for question in ("retry a failed payment", "capture money", "gateway", "cart order total"):
        expected = reference.search(question, 20)
        actual = in_postgres.search(question, 20)
        assert len(actual) == len(expected) > 0, question
        # same scores. order can only differ between symbols that tie exactly
        assert sorted(h.score for h in actual) == pytest.approx(
            sorted(h.score for h in expected), rel=1e-9
        ), question
        assert {h.symbol_id: h.score for h in actual} == pytest.approx(
            {h.symbol_id: h.score for h in expected}, rel=1e-9
        ), question


def test_long_symbol_is_returned_once_with_its_best_chunk(db, tmp_path):
    filler = "\n".join(f"    total += step_{i}(value)" for i in range(150))
    source = f"def run(value):\n    total = 0\n{filler}\n    return finish_pipeline(total)\n"
    report = index_repo(db, write_repo(tmp_path / "long", {"job.py": source}))
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    assert db.execute("select count(*) from chunks").fetchone()[0] > 2

    hits = KeywordRetriever(db, repo_id).search("finish pipeline", 10)

    assert names(db, hits) == ["job.run"]


def test_nothing_to_search_for(shop):
    conn, repo_id = shop
    retriever = KeywordRetriever(conn, repo_id)

    assert retriever.search("where is the", 5) == []
    assert retriever.search("zebra crossing", 5) == []


def test_other_repos_are_not_searched(shop, tmp_path):
    conn, repo_id = shop
    other = index_repo(conn, write_repo(tmp_path / "other", {"x.py": "def refund():\n    pass\n"}))
    other_id = conn.execute("select id from repos where name = %s", (other.repo,)).fetchone()[0]

    assert names(conn, KeywordRetriever(conn, other_id).search("refund", 5)) == ["x.refund"]
    assert "x.refund" not in names(conn, KeywordRetriever(conn, repo_id).search("refund", 5))
