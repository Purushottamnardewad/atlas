import pytest

from atlas.embedding import EmbedderError
from atlas.embedding import store as embedding_store
from atlas.embedding.hashing import HashingEmbedder
from atlas.indexing import index_repo
from atlas.retrieval import registry
from atlas.retrieval.base import Hit
from atlas.retrieval.hybrid import HybridRetriever
from atlas.retrieval.vector import VectorRetriever
from support import write_repo
from test_keyword import SHOP, names

# -- rank fusion, no database needed ---------------------------------------------


class Ranking:
    def __init__(self, name: str, symbol_ids: list[int]) -> None:
        self.name = name
        self.symbol_ids = symbol_ids
        self.asked_for = None

    def search(self, query: str, k: int) -> list[Hit]:
        self.asked_for = k
        return [Hit(s, 1.0) for s in self.symbol_ids[:k]]


def ids(hits) -> list[int]:
    return [h.symbol_id for h in hits]


def test_fusion_prefers_what_both_rankings_like():
    keyword = Ranking("keyword", [1, 2, 3, 4])
    vector = Ranking("vector", [5, 3, 2, 6])

    fused = HybridRetriever([keyword, vector]).search("q", 4)

    # 2 and 3 are near the top of both. 1 and 5 are first in one and missing in the other
    assert set(ids(fused)[:2]) == {2, 3}
    assert set(ids(fused)[2:]) == {1, 5}


def test_fusion_scores_are_reciprocal_ranks():
    fused = HybridRetriever([Ranking("a", [7, 8]), Ranking("b", [8])], rrf_k=10).search("q", 2)

    assert ids(fused) == [8, 7]
    assert fused[0].score == pytest.approx(1 / 12 + 1 / 11)
    assert fused[1].score == pytest.approx(1 / 11)


def test_fusion_looks_deeper_than_what_it_returns():
    leg = Ranking("a", list(range(500)))

    HybridRetriever([leg], depth=200).search("q", 10)

    assert leg.asked_for == 200


def test_fusion_ties_are_stable():
    fused = HybridRetriever([Ranking("a", [9]), Ranking("b", [4])]).search("q", 2)

    assert ids(fused) == [4, 9]


# -- vectors in postgres ---------------------------------------------------------


@pytest.fixture
def shop(db, tmp_path):
    root = write_repo(tmp_path / "shop", SHOP)
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    return db, repo_id, root


@pytest.mark.db
def test_embedding_a_repo_can_be_resumed(shop):
    conn, repo_id, _ = shop
    embedder = HashingEmbedder(64)
    chunks = conn.execute("select count(*) from chunks").fetchone()[0]
    assert embedding_store.pending(conn, repo_id, embedder.name) == chunks

    seen = []
    assert embedding_store.embed_repo(conn, repo_id, embedder, lambda *p: seen.append(p)) == chunks

    assert seen[-1] == (chunks, chunks)
    assert embedding_store.pending(conn, repo_id, embedder.name) == 0
    assert embedding_store.dimensions_of(conn, repo_id, embedder.name) == 64
    assert embedding_store.embed_repo(conn, repo_id, embedder) == 0
    # another model starts from nothing and doesn't disturb the first
    assert embedding_store.pending(conn, repo_id, "hashing:32") == chunks


@pytest.mark.db
def test_each_model_gets_its_own_index(shop):
    conn, repo_id, _ = shop
    for size in (32, 64):
        embedding_store.embed_repo(conn, repo_id, HashingEmbedder(size))

    indexes = {
        row[0]
        for row in conn.execute(
            "select indexname from pg_indexes"
            " where tablename = 'embeddings' and indexdef like '%hnsw%'"
        )
    }

    assert {
        embedding_store.index_name("hashing:32", 32),
        embedding_store.index_name("hashing:64", 64),
    } <= indexes


@pytest.mark.db
def test_reindexing_a_changed_file_leaves_only_its_chunks_to_embed(shop):
    conn, repo_id, root = shop
    embedder = HashingEmbedder(64)
    embedding_store.embed_repo(conn, repo_id, embedder)

    (root / "shop/orders.py").write_text("def place_order(cart):\n    return cart.checkout()\n")
    index_repo(conn, root)

    assert embedding_store.pending(conn, repo_id, embedder.name) == 1


@pytest.mark.db
def test_reindexing_keeps_vectors_of_chunks_whose_text_is_unchanged(shop):
    conn, repo_id, root = shop
    embedder = HashingEmbedder(64)
    embedding_store.embed_repo(conn, repo_id, embedder)
    before = dict(
        conn.execute(
            "select c.content_hash, e.embedding::text from embeddings e"
            " join chunks c on c.id = e.chunk_id"
        ).fetchall()
    )

    # one function changes, the other two chunks of the file stay word for word
    payments = root / "shop/payments.py"
    payments.write_text(payments.read_text().replace("payment.attempts += 1", "payment.tries += 1"))
    report = index_repo(conn, root)

    assert report.files_parsed == 1
    assert report.embeddings_kept == 3
    assert embedding_store.pending(conn, repo_id, embedder.name) == 1
    after = dict(
        conn.execute(
            "select c.content_hash, e.embedding::text from embeddings e"
            " join chunks c on c.id = e.chunk_id"
        ).fetchall()
    )
    assert after.items() <= before.items()


@pytest.mark.db
def test_content_hash_is_the_one_the_migration_backfills(shop):
    conn, _, _ = shop

    # 0004 computes the hash in sql for chunks that existed before the column
    # did. if this ever disagrees with python, upgraded repos lose their vectors
    mismatched = conn.execute(
        """
        select count(*) from chunks c
        join symbols s on s.id = c.symbol_id join files f on f.id = c.file_id
        where c.content_hash <> md5(
            f.path || E'\n' || s.kind || ' ' || s.qualified_name || E'\n\n' || c.text
        )
        """
    ).fetchone()[0]

    assert conn.execute("select count(*) from chunks").fetchone()[0] > 0
    assert mismatched == 0


@pytest.mark.db
def test_vector_search_finds_the_closest_symbol(shop):
    conn, repo_id, _ = shop
    embedder = HashingEmbedder()
    embedding_store.embed_repo(conn, repo_id, embedder)

    for exact in (False, True):
        retriever = VectorRetriever(conn, repo_id, embedder, exact=exact)
        found = names(conn, retriever.search("refund money to the customer", 3))
        assert found[0] == "shop.payments.Gateway.refund", exact


@pytest.mark.db
def test_vector_search_weights_test_code_down(shop):
    conn, repo_id, _ = shop
    embedder = HashingEmbedder()
    embedding_store.embed_repo(conn, repo_id, embedder)
    question = "test retry failed payment retries the payment"
    test_name = "test_payments.test_retry_failed_payment_retries_the_payment"

    equal = VectorRetriever(conn, repo_id, embedder, test_weight=1.0).search(question, 5)
    default = VectorRetriever(conn, repo_id, embedder).search(question, 5)

    assert names(conn, equal)[0] == test_name
    assert names(conn, default)[0] != test_name
    assert test_name in names(conn, default)


@pytest.mark.db
def test_vector_search_only_sees_its_own_repo_and_model(shop, tmp_path):
    conn, repo_id, _ = shop
    embedder = HashingEmbedder()
    embedding_store.embed_repo(conn, repo_id, embedder)
    other = index_repo(conn, write_repo(tmp_path / "other", {"x.py": "def refund():\n    pass\n"}))
    other_id = conn.execute("select id from repos where name = %s", (other.repo,)).fetchone()[0]
    embedding_store.embed_repo(conn, other_id, embedder)

    found = names(conn, VectorRetriever(conn, repo_id, embedder).search("refund", 50))

    assert "x.refund" not in found
    assert "shop.payments.Gateway.refund" in found


@pytest.mark.db
def test_vector_search_without_embeddings_says_what_to_do(shop):
    conn, repo_id, _ = shop

    with pytest.raises(EmbedderError, match="run `atlas embed` first"):
        VectorRetriever(conn, repo_id, HashingEmbedder())


@pytest.mark.db
def test_registry_builds_every_retriever(shop):
    conn, repo_id, _ = shop
    embedding_store.embed_repo(conn, repo_id, HashingEmbedder())
    context = registry.Context(conn, repo_id, HashingEmbedder)

    for name in registry.RETRIEVERS:
        retriever = registry.build(name, context)
        assert retriever.name == name
        hits = retriever.search("refund money to the customer", 3)
        assert "shop.payments.Gateway.refund" in names(conn, hits), name

    assert set(registry.RETRIEVERS) > registry.NEEDS_EMBEDDINGS
    with pytest.raises(ValueError, match="unknown retriever 'magic'"):
        registry.build("magic", context)


@pytest.mark.db
def test_registry_does_not_load_what_is_not_needed(shop):
    conn, repo_id, _ = shop

    def no_embedder():
        raise AssertionError("keyword search should not need an embedder")

    context = registry.Context(conn, repo_id, no_embedder)

    assert registry.build("keyword", context).search("refund", 1)
    assert context._documents is None
