import json
import math
import sys

import httpx
import pytest

from atlas.embedding import EmbedderError, get_embedder
from atlas.embedding.hashing import HashingEmbedder
from atlas.embedding.remote import OpenAICompatibleEmbedder
from atlas.embedding.store import embedding_text, vector_literal


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


# -- hashing -----------------------------------------------------------------


def test_hashing_is_repeatable_and_normalised():
    embedder = HashingEmbedder(64)

    first = embedder.embed_query("retry a failed payment")
    second = embedder.embed_query("retry a failed payment")

    assert first == second
    assert len(first) == 64
    assert math.sqrt(sum(x * x for x in first)) == pytest.approx(1.0)


def test_hashing_puts_texts_with_shared_words_closer():
    embedder = HashingEmbedder()
    question = embedder.embed_query("refund the customer's payment")
    related, unrelated = embedder.embed_documents(
        ["def refund_payment(customer): ...", "def parse_template(source): ..."]
    )

    assert cosine(question, related) > cosine(question, unrelated)


def test_hashing_of_nothing_is_a_zero_vector():
    assert HashingEmbedder(8).embed_query("") == [0.0] * 8


# -- building from a spec ----------------------------------------------------


def test_specs():
    assert get_embedder("hashing").name == "hashing:256"
    assert get_embedder("hashing:32").name == "hashing:32"
    assert get_embedder("openai:text-embedding-3-small").name == "openai:text-embedding-3-small"


@pytest.mark.parametrize("spec", ["magic", "local", "openai:", "voyage:code"])
def test_unknown_spec(spec):
    with pytest.raises(EmbedderError, match="don't know how to build"):
        get_embedder(spec)


def test_local_model_without_the_extra_packages_says_how_to_get_them(monkeypatch):
    # None in sys.modules makes the import fail, as if it were not installed
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(EmbedderError, match="uv sync --extra local"):
        get_embedder("local:some/model")


# -- openai compatible -------------------------------------------------------


def fake_server(handler) -> httpx.Client:
    return httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(handler))


def vectors_for(texts: list[str]) -> list[dict]:
    return [{"index": i, "embedding": [float(len(t)), float(i)]} for i, t in enumerate(texts)]


def test_remote_sends_batches_and_keeps_order():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append((request.url.path, body["model"], body["input"]))
        # answer in reverse, the client has to sort by index
        return httpx.Response(200, json={"data": vectors_for(body["input"])[::-1]})

    embedder = OpenAICompatibleEmbedder("small", batch_size=2, client=fake_server(handler))
    vectors = embedder.embed_documents(["a", "bb", "ccc"])

    assert vectors == [[1.0, 0.0], [2.0, 1.0], [3.0, 0.0]]
    assert seen == [("/v1/embeddings", "small", ["a", "bb"]), ("/v1/embeddings", "small", ["ccc"])]
    assert embedder.embed_query("four") == [4.0, 0.0]


def test_remote_sends_the_api_key(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer secret"
        assert str(request.url) == "https://x.test/v1/embeddings"
        return httpx.Response(200, json={"data": vectors_for(["x"])})

    real_client = httpx.Client
    # built without a client, so it makes its own. give that one a fake transport
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **options: real_client(transport=httpx.MockTransport(handler), **options),
    )
    embedder = OpenAICompatibleEmbedder("small", base_url="https://x.test/v1", api_key="secret")

    assert embedder.embed_query("x") == [1.0, 0.0]


def test_remote_retries_when_rate_limited():
    answers = iter([429, 503, 200])

    def handler(request: httpx.Request) -> httpx.Response:
        status = next(answers)
        return httpx.Response(status, json={"data": vectors_for(["x"])} if status == 200 else {})

    embedder = OpenAICompatibleEmbedder("small", backoff=0, client=fake_server(handler))

    assert embedder.embed_query("x") == [1.0, 0.0]


def test_remote_gives_up_after_its_retries():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, text="boom")

    embedder = OpenAICompatibleEmbedder("small", retries=2, backoff=0, client=fake_server(handler))

    with pytest.raises(EmbedderError, match="failed with 500: boom"):
        embedder.embed_query("x")
    assert len(calls) == 3


def test_remote_does_not_retry_a_bad_request():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401, text="bad key")

    embedder = OpenAICompatibleEmbedder("small", backoff=0, client=fake_server(handler))

    with pytest.raises(EmbedderError, match="401"):
        embedder.embed_query("x")
    assert len(calls) == 1


def test_remote_reports_an_unreachable_server():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("nobody home")

    embedder = OpenAICompatibleEmbedder("small", retries=1, backoff=0, client=fake_server(handler))

    with pytest.raises(EmbedderError, match="could not reach"):
        embedder.embed_query("x")


# -- what gets stored --------------------------------------------------------


def test_embedding_text_says_where_and_what_before_the_code():
    text = embedding_text("shop/pay.py", "method", "shop.pay.Gateway.refund", "def refund(): ...")

    assert text == "shop/pay.py\nmethod shop.pay.Gateway.refund\n\ndef refund(): ..."


def test_vector_literal():
    assert vector_literal([0.5, -1.0, 0.0]) == "[0.5,-1,0]"
