import json
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from atlas.answer.claude import Generation, GeneratorError, Usage
from atlas.api import create_app
from atlas.config import Settings
from atlas.embedding import get_embedder
from atlas.embedding import store as embedding_store
from atlas.indexing import index_repo
from support import commit_all, write_repo
from test_answer import PRICING, SHOP, Scripted, claim, draft

pytestmark = pytest.mark.db


@pytest.fixture
def shop_repo(db, tmp_path):
    root = write_repo(tmp_path / "shop", SHOP)
    commit_all(root, "first")
    report = index_repo(db, root)
    repo_id = db.execute("select id from repos where name = %s", (report.repo,)).fetchone()[0]
    return db, repo_id


def client_for(test_db_url, generator=None, verify_person=None, **settings) -> TestClient:
    def make_generator(model: str):
        if generator is None:
            raise GeneratorError("no Claude API key. Put ANTHROPIC_API_KEY in .env.")
        return generator

    app = create_app(
        Settings(database_url=test_db_url, embedder="hashing", _env_file=None, **settings),
        make_generator=make_generator,
        make_embedder=lambda: get_embedder("hashing"),
        verify_person=verify_person,
    )
    return TestClient(app)


def events_of(text: str) -> list[tuple[str, dict]]:
    found = []
    for block in text.strip().split("\n\n"):
        name, data = block.split("\n", 1)
        found.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return found


def test_health_and_repos(shop_repo, test_db_url):
    with client_for(test_db_url) as client:
        health = client.get("/health").json()
        repos = client.get("/repos").json()

    assert health["status"] == "ok" and health["database"] == "ok"
    assert [r["name"] for r in repos] == ["shop"]
    assert repos[0]["symbols"] > 0 and repos[0]["embedded_with"] == []


def test_health_says_so_when_the_database_is_down():
    # port 1 is never going to have postgres on it
    with client_for("postgresql://atlas:atlas@127.0.0.1:1/atlas") as client:
        health = client.get("/health")
        repos = client.get("/repos")

    assert health.status_code == 200 and health.json()["database"] == "unreachable"
    assert repos.status_code == 503


def test_keyword_search_needs_no_model(shop_repo, test_db_url):
    with client_for(test_db_url) as client:
        found = client.get("/repos/shop/search", params={"q": "tax owed", "retriever": "keyword"})
        vector = client.get("/repos/shop/search", params={"q": "tax owed", "retriever": "vector"})
        unknown = client.get("/repos/shop/search", params={"q": "tax", "retriever": "magic"})
        nowhere = client.get("/repos/other/search", params={"q": "tax"})

    hit = found.json()["hits"][0]
    assert hit["qualified_name"] == "shop.pricing.tax" and hit["path"] == PRICING
    assert hit["in_tests"] is False and hit["score"] > 0
    # nothing has been embedded yet, and the reply says what to do about it
    assert vector.status_code == 503 and "atlas embed" in vector.json()["detail"]
    assert unknown.status_code == 422 and "unknown retriever" in unknown.json()["detail"]
    assert nowhere.status_code == 404


def test_hybrid_search_once_the_repo_is_embedded(shop_repo, test_db_url):
    conn, repo_id = shop_repo
    embedding_store.embed_repo(conn, repo_id, get_embedder("hashing"))

    with client_for(test_db_url) as client:
        found = client.get("/repos/shop/search", params={"q": "tax owed on an amount", "k": 3})
        repos = client.get("/repos").json()

    assert found.status_code == 200, found.text
    assert "shop.pricing.tax" in [h["qualified_name"] for h in found.json()["hits"]]
    assert len(repos[0]["embedded_with"]) == 1


def test_impact_lists_dependents_from_the_graph(shop_repo, test_db_url):
    with client_for(test_db_url) as client:
        found = client.get("/repos/shop/impact", params={"symbol": "pricing.tax"})
        missing = client.get("/repos/shop/impact", params={"symbol": "nothing_like_this"})
        symbols = client.get("/repos/shop/symbols", params={"q": "tax"})

    body = found.json()
    assert body["target"]["qualified_name"] == "shop.pricing.tax"
    direct = [d for d in body["dependents"] if d["distance"] == 1]
    assert [d["symbol"]["qualified_name"] for d in direct] == ["shop.pricing.total"]
    assert direct[0]["relation"] == "calls" and body["direct"] == 1
    # further out are the things that use total
    assert len(body["dependents"]) > 1
    assert missing.status_code == 404
    assert "shop.pricing.tax" in [s["qualified_name"] for s in symbols.json()]


def test_source_comes_from_the_index(shop_repo, test_db_url):
    with client_for(test_db_url) as client:
        some = client.get("/repos/shop/source", params={"path": PRICING, "start": 13, "end": 15})
        missing = client.get("/repos/shop/source", params={"path": "../../etc/passwd"})
        past = client.get("/repos/shop/source", params={"path": PRICING, "start": 9999})

    body = some.json()
    assert [line["number"] for line in body["lines"]] == [13, 14, 15]
    assert body["lines"][0]["text"] == "def tax(amount: Money):"
    assert missing.status_code == 404 and past.status_code == 422


def test_ask_returns_checked_statements(shop_repo, test_db_url):
    model = Scripted(
        draft(
            claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15)),
            claim("`tax` also logs the amount.", (PRICING, 90, 95)),
        ),
        # the second try drops what it could not cite
        draft(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))),
    )
    with client_for(test_db_url, model) as client:
        reply = client.post(
            "/repos/shop/ask",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
        )

    assert reply.status_code == 200, reply.text
    body = reply.json()
    assert body["status"] == "answered" and body["repaired"] is True
    assert [s["text"] for s in body["statements"]] == ["`tax` multiplies by `TAX_RATE`."]
    assert body["statements"][0]["citations"][0]["status"] == "ok"
    assert body["usage"] == {
        "model": "scripted",
        "calls": 2,
        "input_tokens": 200,
        "output_tokens": 20,
        "cost_usd": None,
    }
    assert PRICING in [e["path"] for e in body["excerpts"]]


def test_ask_without_a_key_is_a_clear_503(shop_repo, test_db_url):
    with client_for(test_db_url) as client:
        reply = client.post("/repos/shop/ask", json={"question": "where is tax worked out?"})
        empty = client.post("/repos/shop/ask", json={"question": ""})
        odd = client.post("/repos/shop/ask", json={"question": "x", "mode": "guess"})

    assert reply.status_code == 503 and "ANTHROPIC_API_KEY" in reply.json()["detail"]
    assert empty.status_code == 422 and odd.status_code == 422


def test_stream_reports_each_stage_and_never_a_draft(shop_repo, test_db_url):
    unchecked = "`tax` also emails the customer."
    model = Scripted(
        draft(
            claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15)),
            claim(unchecked, (PRICING, 90, 95)),
        ),
        draft(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))),
    )
    with client_for(test_db_url, model) as client:
        reply = client.post(
            "/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
        )

    assert reply.headers["content-type"].startswith("text/event-stream")
    events = events_of(reply.text)
    assert [name for name, _ in events] == [
        "routed",
        "retrieved",
        "writing",
        "checked",
        "writing",
        "checked",
        "answer",
    ]
    by_name = dict(events)
    first_check = events[3][1]
    assert first_check["passed"] is False and first_check["failed_citations"] == 1
    assert events[5][1] == {
        "attempt": 2,
        "statements": 1,
        "citations": 1,
        "failed_citations": 0,
        "flagged_statements": 0,
        "passed": True,
    }
    assert by_name["answer"]["status"] == "answered"
    # the statement that failed the check appears nowhere in what was sent
    assert unchecked not in reply.text


def test_stream_says_when_missing_code_is_fetched(shop_repo, test_db_url):
    tax = claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))
    model = Scripted(
        draft(tax, missing="The body of `Money.rounded` is not shown."),
        draft(tax, claim("`rounded` rounds `cents`.", (PRICING, 10, 11))),
    )
    with client_for(test_db_url, model) as client:
        reply = client.post(
            "/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
        )

    events = events_of(reply.text)
    names = [name for name, _ in events]
    assert names == ["routed", "retrieved", "writing", "fetched", "writing", "checked", "answer"]
    assert events[3][1] == {"symbols": ["shop.pricing.Money.rounded"]}
    # numbered by calls to the model: the draft that was replaced was the first
    assert events[2][1]["attempt"] == 1 and events[4][1]["attempt"] == 2
    assert events[5][1]["attempt"] == 2 and events[5][1]["passed"] is True
    answer = events[-1][1]
    assert answer["fetched"] == ["shop.pricing.Money.rounded"]
    assert answer["excerpts"][-1]["qualified_name"] == "shop.pricing.Money.rounded"
    assert answer["repaired"] is False and len(answer["statements"]) == 2


def test_stream_for_a_dependency_question(shop_repo, test_db_url):
    model = Scripted(draft(claim("`total` passes `cart.subtotal` to `tax`.", (PRICING, 17, 18))))
    with client_for(test_db_url, model) as client:
        reply = client.post(
            "/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "What depends on `shop.pricing.tax`?"},
        )

    events = dict(events_of(reply.text))
    assert events["routed"]["mode"] == "impact"
    assert events["routed"]["target"]["qualified_name"] == "shop.pricing.tax"
    assert events["retrieved"]["dependents"] == len(events["answer"]["dependents"]) > 0
    assert events["answer"]["dependents"][0]["symbol"]["qualified_name"] == "shop.pricing.total"


def test_stream_errors_arrive_as_http_or_as_an_event(shop_repo, test_db_url):
    class Broken:
        name = "broken"

        def generate(self, system, message):
            raise GeneratorError("the Claude API returned 529: overloaded")

    with client_for(test_db_url) as client:
        no_key = client.post("/repos/shop/ask/stream", json={"question": "where is tax?"})
        no_repo = client.post("/repos/other/ask/stream", json={"question": "where is tax?"})
    with client_for(test_db_url, Broken()) as client:
        mid = client.post(
            "/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
        )

    # before the stream has started a failure is an ordinary status code
    assert no_key.status_code == 503 and no_repo.status_code == 404
    # after that the status is already sent, so it has to be an event
    events = events_of(mid.text)
    assert events[-1] == ("error", {"detail": "the Claude API returned 529: overloaded"})
    assert "answer" not in dict(events)


# the second way is how it runs behind the proxy, so the layer in front of the
# app must not hide that the reader has gone
@pytest.mark.parametrize(
    ("front", "prefix", "headers"),
    [
        ({}, "", {}),
        ({"base_path": "/atlas", "proxy_secret": "s"}, "/atlas", {"X-Atlas-Proxy": "s"}),
    ],
)
def test_stream_makes_no_further_model_call_once_the_reader_has_gone(
    shop_repo, test_db_url, front, prefix, headers
):
    class Slow:
        """Holds its first draft back until the test lets go of it."""

        name = "slow"

        def __init__(self) -> None:
            self.calls = 0
            self.started = threading.Event()
            self.release = threading.Event()

        def generate(self, system, message):
            self.calls += 1
            self.started.set()
            self.release.wait(5)
            # cites lines that are not there, so a second call would follow
            bad = draft(claim("`tax` also emails the customer.", (PRICING, 90, 95)))
            return Generation(bad, "end_turn", Usage(1, 100, 10))

    model = Slow()
    app = client_for(test_db_url, model, **front).app
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        with httpx.stream(
            "POST",
            f"http://127.0.0.1:{port}{prefix}/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
            headers=headers,
            timeout=5,
        ) as reply:
            assert reply.status_code == 200
            assert model.started.wait(5)
        # the reader has hung up while the first call is still out
        time.sleep(0.5)
        model.release.set()
        time.sleep(0.5)
    finally:
        server.should_exit = True
        thread.join(5)

    assert model.calls == 1


def test_cors_is_off_unless_asked_for(shop_repo, test_db_url):
    origin = {"Origin": "http://localhost:5173"}
    with client_for(test_db_url) as client:
        closed = client.get("/repos", headers=origin)
    with client_for(test_db_url, cors_origins=["http://localhost:5173"]) as client:
        opened = client.get("/repos", headers=origin)

    assert "access-control-allow-origin" not in closed.headers
    assert opened.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_serves_the_web_ui_when_it_has_been_built(shop_repo, test_db_url, tmp_path):
    (tmp_path / "index.html").write_text("<title>Atlas</title>")
    with client_for(test_db_url, web_dir=tmp_path / "nothing-here") as client:
        assert client.get("/").status_code == 404
    with client_for(test_db_url, web_dir=tmp_path) as client:
        page = client.get("/")
        repos = client.get("/repos")

    assert "<title>Atlas</title>" in page.text
    # the page does not get in the way of the API
    assert repos.json()[0]["name"] == "shop"


@pytest.mark.parametrize("base", ["/atlas", "atlas", "/atlas/"])
def test_served_under_a_base_path(shop_repo, test_db_url, tmp_path, base):
    (tmp_path / "index.html").write_text("<title>Atlas</title>")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "app.js").write_text("// the page")
    with client_for(test_db_url, web_dir=tmp_path, base_path=base) as client:
        bare = client.get("/atlas?x=1", follow_redirects=False)
        page = client.get("/atlas/")
        script = client.get("/atlas/assets/app.js")
        repos = client.get("/atlas/repos")
        search = client.get("/atlas/repos/shop/search", params={"q": "tax", "retriever": "keyword"})
        # straight to the server, without the path, still works
        direct = client.get("/repos")

    assert bare.status_code == 308 and bare.headers["location"] == "/atlas/?x=1"
    assert "<title>Atlas</title>" in page.text and script.text == "// the page"
    assert repos.json()[0]["name"] == "shop" and search.json()["hits"]
    assert direct.status_code == 200


def test_a_proxy_secret_shuts_out_everyone_without_it(shop_repo, test_db_url):
    model = Scripted(draft(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))))
    with client_for(test_db_url, model, proxy_secret="s3cret", base_path="/atlas") as client:
        none = client.get("/atlas/repos")
        wrong = client.get("/atlas/repos", headers={"X-Atlas-Proxy": "guess"})
        health = client.get("/health")
        right = client.get("/atlas/repos", headers={"X-Atlas-Proxy": "s3cret"})
        stream = client.post(
            "/atlas/repos/shop/ask/stream",
            params={"retriever": "keyword"},
            json={"question": "where is tax worked out?", "mode": "search"},
            headers={"X-Atlas-Proxy": "s3cret"},
        )

    assert none.status_code == wrong.status_code == health.status_code == 403
    assert right.status_code == 200
    assert events_of(stream.text)[-1][1]["status"] == "answered"
