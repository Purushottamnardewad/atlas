import asyncio
import time
from datetime import UTC, datetime

import pytest

from atlas.api import app as app_module
from atlas.api.limits import Demo, OverLimit, Visitors, _key
from atlas.config import Settings
from test_answer import PRICING, Scripted, claim, draft
from test_api import client_for, events_of, shop_repo  # noqa: F401

DEMO = {"demo": True, "answer_model": "claude-sonnet-5-5"}
QUESTION = {"question": "where is tax worked out?", "mode": "search"}
KEYWORD = {"retriever": "keyword"}


def tax_draft():
    return draft(claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15)))


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# -- without a database ------------------------------------------------------


def test_visitors_are_limited_per_hour_and_per_day():
    clock = Clock()
    visitors = Visitors(per_hour=2, per_day=3, clock=clock)
    visitors.take("a")
    visitors.take("a")
    with pytest.raises(OverLimit, match="last hour"):
        visitors.take("a")
    # somebody else has their own count
    visitors.take("b")
    assert visitors.left("a") == (0, 1) and visitors.left("b") == (1, 2)

    clock.now += 3601
    visitors.take("a")
    with pytest.raises(OverLimit, match="today"):
        visitors.take("a")
    assert visitors.left("a") == (0, 0)

    clock.now += 24 * 3600
    assert visitors.left("a") == (2, 3)


def test_a_question_given_back_does_not_count():
    visitors = Visitors(per_hour=1, per_day=1, clock=Clock())
    visitors.take("a")
    visitors.give_back("a")
    visitors.take("a")
    with pytest.raises(OverLimit):
        visitors.take("a")


def test_demo_needs_a_model_with_a_price():
    with pytest.raises(ValueError, match="known price"):
        Demo(Settings(demo=True, answer_model="mystery", _env_file=None), pool=None)
    with pytest.raises(ValueError, match="at least 1"):
        Demo(Settings(**DEMO, max_model_calls=0, _env_file=None), pool=None)


@pytest.mark.parametrize(
    "link",
    [
        "https://github.com/encode/httpx",
        "github.com/encode/httpx.git",
        "https://www.github.com/encode/httpx/",
        "https://github.com/encode/httpx/tree/master/httpx",
        "https://github.com/encode/httpx?tab=readme",
    ],
)
def test_github_links(link):
    from atlas.api.limits import GITHUB

    assert GITHUB.match(link).groups() == ("encode", "httpx")


@pytest.mark.parametrize(
    "link",
    [
        "https://gitlab.com/encode/httpx",
        "https://github.com/encode",
        "https://github.com.evil.io/a/b",
    ],
)
def test_not_github_links(link):
    from atlas.api.limits import GITHUB

    assert GITHUB.match(link) is None


def test_the_same_question_typed_differently_is_kept_once():
    assert _key("  Where is TAX\n worked out?? ") == _key("where is tax worked out")


# -- through the API ---------------------------------------------------------

pytestmark_db = pytest.mark.db


@pytest.fixture
def demo_repo(shop_repo):  # noqa: F811
    db, repo_id = shop_repo
    db.execute("truncate spend")
    return db, repo_id


def spent_today(db) -> float:
    row = db.execute("select dollars from spend where day = %s", (datetime.now(UTC).date(),))
    found = row.fetchone()
    return float(found[0]) if found else 0.0


@pytestmark_db
def test_a_question_asked_again_is_answered_from_what_was_kept(demo_repo, test_db_url):
    db, _ = demo_repo
    # one draft only: a second model call would fail the test
    model = Scripted(tax_draft())
    with client_for(test_db_url, model, **DEMO) as client:
        first = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION)
        again = client.post(
            "/repos/shop/ask/stream",
            params=KEYWORD,
            json={**QUESTION, "question": "Where is TAX worked out"},
        )
        plain = client.post("/repos/shop/ask", params=KEYWORD, json=QUESTION)

    first_events, again_events = events_of(first.text), events_of(again.text)
    assert [n for n, _ in again_events] == [n for n, _ in first_events]
    assert first_events[-1][1]["saved"] is False and again_events[-1][1]["saved"] is True
    assert again_events[-1][1]["statements"] == first_events[-1][1]["statements"]
    assert plain.status_code == 200 and plain.json()["saved"] is True
    # what the one model call cost: 100 tokens in and 10 out at Sonnet's price
    assert spent_today(db) == pytest.approx((100 * 2 + 10 * 10) / 1_000_000)


def test_a_shared_link_shows_a_kept_answer_and_never_asks(demo_repo, test_db_url):
    # one draft only: a second model call would fail the test
    model = Scripted(tax_draft())
    shared = {**KEYWORD, "kept_only": "true"}
    with client_for(test_db_url, model, **DEMO) as client:
        before = client.post("/repos/shop/ask/stream", params=shared, json=QUESTION)
        client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION)
        after = client.post("/repos/shop/ask/stream", params=shared, json=QUESTION)

    assert before.status_code == 404 and "nobody has asked" in before.json()["detail"]
    assert after.status_code == 200 and events_of(after.text)[-1][1]["saved"] is True
    assert len(model.messages) == 1


def test_a_shared_link_off_the_demo_never_asks(shop_repo, test_db_url):  # noqa: F811
    model = Scripted()
    with client_for(test_db_url, model) as client:
        reply = client.post(
            "/repos/shop/ask/stream", params={**KEYWORD, "kept_only": "true"}, json=QUESTION
        )
    assert reply.status_code == 404 and model.messages == []


def test_a_kept_answer_replays_its_steps_over_the_set_time(monkeypatch):
    monkeypatch.setattr(app_module, "REPLAY_SECONDS", 0.3)
    kept = [("routed", {}), ("retrieved", {}), ("checked", {}), ("answer", {"saved": False})]

    async def read() -> tuple[list[str], float]:
        start = time.monotonic()
        chunks = [chunk async for chunk in app_module._replay(kept).body_iterator]
        return chunks, time.monotonic() - start

    chunks, took = asyncio.run(read())
    assert [c.split("\n")[0] for c in chunks] == [f"event: {n}" for n, _ in kept]
    assert '"saved": true' in chunks[-1]
    assert 0.3 <= took < 1.0


@pytestmark_db
def test_a_kept_answer_is_dropped_once_the_repo_is_indexed_again(demo_repo, test_db_url):
    db, repo_id = demo_repo
    model = Scripted(tax_draft(), tax_draft())
    with client_for(test_db_url, model, **DEMO) as client:
        client.post("/repos/shop/ask", params=KEYWORD, json=QUESTION)
        db.execute("update repos set indexed_at = now() where id = %s", (repo_id,))
        fresh = client.post("/repos/shop/ask", params=KEYWORD, json=QUESTION)

    assert fresh.json()["saved"] is False and fresh.json()["usage"]["calls"] == 1


@pytestmark_db
def test_each_visitor_has_a_limit(demo_repo, test_db_url):
    model = Scripted(tax_draft(), tax_draft())
    settings = {**DEMO, "asks_per_hour": 1, "client_ip_header": "CF-Connecting-IP"}
    alice = {"CF-Connecting-IP": "203.0.113.1"}
    with client_for(test_db_url, model, **settings) as client:
        first = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION, headers=alice)
        other = {**QUESTION, "question": "how is money rounded?"}
        refused = client.post("/repos/shop/ask/stream", params=KEYWORD, json=other, headers=alice)
        # a question already kept costs nothing, so it is not limited
        kept = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION, headers=alice)
        bob = client.post(
            "/repos/shop/ask/stream",
            params=KEYWORD,
            json=other,
            headers={"CF-Connecting-IP": "203.0.113.2"},
        )
        left = client.get("/limits", headers=alice).json()

    assert first.status_code == 200
    assert refused.status_code == 429 and "last hour" in refused.json()["detail"]
    assert kept.status_code == 200 and events_of(kept.text)[-1][1]["saved"] is True
    assert bob.status_code == 200 and events_of(bob.text)[-1][1]["status"] == "answered"
    assert left["demo"] is True and left["asks_left_hour"] == 0 and left["asks_left_today"] == 19


@pytestmark_db
def test_a_question_that_made_no_model_call_is_not_counted(demo_repo, test_db_url):
    model = Scripted(tax_draft())
    nothing = {"question": "what depends on `no_such_thing`?", "mode": "impact"}
    with client_for(test_db_url, model, **DEMO, asks_per_hour=1) as client:
        for _ in range(3):
            turned_away = client.post("/repos/shop/ask", params=KEYWORD, json=nothing)
            assert turned_away.status_code == 200
            assert turned_away.json()["usage"]["calls"] == 0
        real = client.post("/repos/shop/ask", params=KEYWORD, json=QUESTION)

    assert real.status_code == 200 and real.json()["status"] == "answered"


@pytestmark_db
def test_no_question_starts_once_the_days_budget_could_be_passed(demo_repo, test_db_url):
    db, _ = demo_repo
    # the most a question could cost at Sonnet's price with two calls is $0.26
    db.execute("insert into spend (day, dollars) values (%s, 0.8)", (datetime.now(UTC).date(),))
    model = Scripted(tax_draft())
    with client_for(test_db_url, model, **DEMO, daily_budget=1.0) as client:
        refused = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION)
        left = client.get("/limits").json()
        search = client.get("/repos/shop/search", params={"q": "tax", "retriever": "keyword"})

    assert refused.status_code == 429 and "budget" in refused.json()["detail"]
    assert left["budget_reached"] is True
    assert search.status_code == 200
    assert model.messages == []


@pytestmark_db
def test_two_model_calls_at_most(demo_repo, test_db_url):
    tax = claim("`tax` multiplies by `TAX_RATE`.", (PRICING, 13, 15))
    wrong = claim("`tax` also emails the customer.", (PRICING, 90, 95))
    # the fetch takes the second call, so the failed citation is dropped and
    # not sent back for a third
    model = Scripted(
        draft(tax, missing="The body of `Money.rounded` is not shown."),
        draft(tax, wrong),
    )
    with client_for(test_db_url, model, **DEMO) as client:
        reply = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION)

    events = events_of(reply.text)
    assert [n for n, _ in events] == [
        "routed",
        "retrieved",
        "writing",
        "fetched",
        "writing",
        "checked",
        "answer",
    ]
    answer = events[-1][1]
    assert answer["usage"]["calls"] == 2 and answer["dropped"] == 1
    assert [s["text"] for s in answer["statements"]] == [tax.text]


@pytestmark_db
def test_demo_turns_off_repo_management_and_long_questions(demo_repo, test_db_url, tmp_path):
    with client_for(test_db_url, Scripted(), **DEMO, demo_question_chars=50) as client:
        add = client.post("/repos", json={"path": str(tmp_path)})
        refresh = client.post("/repos/shop/refresh", json={})
        remove = client.delete("/repos/shop")
        long = client.post(
            "/repos/shop/ask", params=KEYWORD, json={**QUESTION, "question": "x" * 51}
        )
        left = client.get("/limits").json()
        repos = client.get("/repos").json()

    # a folder on the server never: only a GitHub link, below
    assert add.status_code == 422
    assert refresh.status_code == 403 and remove.status_code == 403
    assert long.status_code == 422 and "50 characters" in long.json()["detail"]
    assert left["manage_repos"] is False and left["max_question"] == 50
    # where the server keeps its repos is not shown
    assert repos and all(repo["root_path"] == "" for repo in repos)


@pytestmark_db
def test_limits_outside_demo_mode(demo_repo, test_db_url):
    with client_for(test_db_url) as client:
        left = client.get("/limits").json()

    assert left == {
        "demo": False,
        "manage_repos": True,
        "add_repos": True,
        "add_paths": True,
        "asks_left_hour": None,
        "asks_left_today": None,
        "budget_reached": False,
        "max_question": None,
        "adds_left_today": None,
        "repo_hours": None,
        "max_repo_mb": None,
        "turnstile_site_key": None,
    }


# -- visitors adding GitHub repos ---------------------------------------------

ALICE = {"CF-Connecting-IP": "203.0.113.1"}
BOB = {"CF-Connecting-IP": "203.0.113.2"}
ADDING = {**DEMO, "client_ip_header": "CF-Connecting-IP"}


@pytest.fixture
def github(tmp_path, monkeypatch):
    """GitHub as a dict of repos, each cloned from a folder."""
    from atlas.api import limits, manage
    from support import commit_all, write_repo
    from test_answer import SHOP

    known: dict[str, dict] = {}

    def publish(owner, name, size_kb=10, private=False):
        root = write_repo(tmp_path / "github" / owner / name, SHOP)
        commit_all(root, "first")
        # GitHub ignores case in names
        known[f"{owner}/{name}".lower()] = {
            "owner": {"login": owner},
            "name": name,
            "size": size_kb,
            "private": private,
        }
        return root

    monkeypatch.setattr(
        limits, "github_lookup", lambda owner, name: known.get(f"{owner}/{name}".lower())
    )
    monkeypatch.setattr(
        limits, "clone_url", lambda owner, name: f"file://{tmp_path / 'github' / owner / name}"
    )
    # file:// is refused for real, so let these tests clone from a folder
    monkeypatch.setattr(manage, "URL", manage.re.compile(r"^file://"))
    return publish


def added(client, url, headers, seconds=30):
    import time

    reply = client.post("/repos", json={"url": url}, headers=headers)
    if reply.status_code != 202:
        return reply.status_code, reply.json()
    job = reply.json()
    deadline = time.monotonic() + seconds
    while job["state"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.05)
        job = client.get(f"/jobs/{job['id']}").json()
    return 202, job


def names(client, headers):
    return [r["name"] for r in client.get("/repos", headers=headers).json()]


@pytestmark_db
def test_a_visitor_adds_a_github_repo_that_only_they_see(demo_repo, github, test_db_url, tmp_path):
    github("Acme", "Shop")
    with client_for(test_db_url, None, **ADDING, clone_dir=tmp_path / "clones") as client:
        status, job = added(client, "https://github.com/Acme/Shop", ALICE)
        alice, bob = names(client, ALICE), names(client, BOB)
        hits = client.get("/repos/acme-shop/search", params={"q": "tax"}, headers=ALICE)
        alice_jobs = client.get("/jobs", headers=ALICE).json()
        bob_jobs = client.get("/jobs", headers=BOB).json()
        # the same repo added again is shared, not cloned twice
        status_again, again = added(client, "github.com/acme/shop.git", BOB)
        bob_after = names(client, BOB)
        left = client.get("/limits", headers=ALICE).json()

    assert status == 202 and job["state"] == "done", job["detail"]
    assert job["repo"] == "acme-shop" and job["embed"] is True
    assert alice == ["acme-shop", "shop"] and bob == ["shop"]
    assert hits.status_code == 200 and hits.json()["hits"]
    assert [j["repo"] for j in alice_jobs] == ["acme-shop"] and bob_jobs == []
    assert status_again == 202 and again["state"] == "done" and "already added" in again["detail"]
    assert again["files"] == job["files"] and again["symbols"] == job["symbols"]
    assert bob_after == ["acme-shop", "shop"]
    assert left["add_repos"] is True and left["add_paths"] is False
    assert left["adds_left_today"] == 1 and left["repo_hours"] == 24


@pytestmark_db
def test_what_a_visitor_cannot_add(demo_repo, github, test_db_url, tmp_path):
    github("acme", "big", size_kb=60 * 1024)
    github("acme", "secret", private=True)
    github("acme", "one")
    github("acme", "two")
    with client_for(
        test_db_url, None, **ADDING, demo_adds_per_day=1, clone_dir=tmp_path / "clones"
    ) as client:
        path = client.post("/repos", json={"path": str(tmp_path)}, headers=ALICE)
        elsewhere = added(client, "https://gitlab.com/acme/one", ALICE)
        big = added(client, "https://github.com/acme/big", ALICE)
        secret = added(client, "https://github.com/acme/secret", ALICE)
        missing = added(client, "https://github.com/acme/nothing", ALICE)
        one = added(client, "https://github.com/acme/one", ALICE)
        two = added(client, "https://github.com/acme/two", ALICE)
        refresh = client.post("/repos/acme-one/refresh", json={}, headers=ALICE)
        remove = client.delete("/repos/acme-one", headers=ALICE)

    assert path.status_code == 422 and "GitHub link" in path.json()["detail"]
    assert elsewhere[0] == 422 and "GitHub link" in elsewhere[1]["detail"]
    assert big[0] == 422 and "60 MB" in big[1]["detail"]
    assert secret[0] == 422 and missing[0] == 422
    assert one[0] == 202 and one[1]["state"] == "done"
    assert two[0] == 429
    assert refresh.status_code == 403 and remove.status_code == 403


@pytestmark_db
def test_an_add_that_fails_does_not_count(demo_repo, github, test_db_url, tmp_path):
    github("acme", "shop")
    settings = {**ADDING, "demo_adds_per_day": 1, "demo_max_files": 1}
    with client_for(test_db_url, None, **settings, clone_dir=tmp_path / "clones") as client:
        status, job = added(client, "https://github.com/acme/shop", ALICE)
        left = client.get("/limits", headers=ALICE).json()

    assert status == 202 and job["state"] == "failed"
    assert "Up to 1 can be added" in job["detail"]
    assert left["adds_left_today"] == 1
    assert not (tmp_path / "clones" / "acme-shop").exists()


@pytestmark_db
def test_added_repos_go_after_their_time_and_are_capped(demo_repo, github, test_db_url, tmp_path):
    db, _ = demo_repo
    github("acme", "one")
    github("acme", "two")
    settings = {**ADDING, "demo_max_repos": 1}
    with client_for(test_db_url, None, **settings, clone_dir=tmp_path / "clones") as client:
        added(client, "https://github.com/acme/one", ALICE)
        full = added(client, "https://github.com/acme/two", BOB)
        db.execute("update visitor_repos set added_at = now() - interval '25 hours'")
        after = names(client, ALICE)
        room = added(client, "https://github.com/acme/two", BOB)

    assert full[0] == 409 and "1 added repositories" in full[1]["detail"]
    assert after == ["shop"]
    assert not (tmp_path / "clones" / "acme-one").exists()
    assert room[0] == 202 and room[1]["state"] == "done"


@pytestmark_db
def test_adding_can_be_switched_off_in_demo_mode(demo_repo, github, test_db_url, tmp_path):
    github("acme", "shop")
    with client_for(test_db_url, None, **ADDING, demo_adds_per_day=0) as client:
        refused = client.post("/repos", json={"url": "https://github.com/acme/shop"}, headers=ALICE)
        left = client.get("/limits", headers=ALICE).json()

    assert refused.status_code == 403
    assert left["add_repos"] is False and left["adds_left_today"] == 0


# -- Turnstile ---------------------------------------------------------------

TURNSTILE = {
    **DEMO,
    "turnstile_site_key": "site-key",
    "turnstile_secret": "secret",
    "client_ip_header": "CF-Connecting-IP",
}
VISITOR = {"CF-Connecting-IP": "203.0.113.7"}


class Cloudflare:
    """Stands in for Turnstile's check: only the token "good" passes."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []

    def __call__(self, token: str, ip: str) -> bool:
        self.asked.append((token, ip))
        return token == "good"


@pytestmark_db
def test_turnstile_guards_questions_that_call_the_model(demo_repo, test_db_url):
    cloudflare = Cloudflare()
    # one draft only: a second model call would fail the test
    model = Scripted(tax_draft())
    with client_for(test_db_url, model, verify_person=cloudflare, **TURNSTILE) as client:
        limits = client.get("/limits", headers=VISITOR).json()
        refused = client.post(
            "/repos/shop/ask/stream", params=KEYWORD, json=QUESTION, headers=VISITOR
        )
        bad = client.post(
            "/repos/shop/ask",
            params=KEYWORD,
            json=QUESTION,
            headers={**VISITOR, "X-Turnstile-Token": "forged"},
        )
        good = client.post(
            "/repos/shop/ask",
            params=KEYWORD,
            json=QUESTION,
            headers={**VISITOR, "X-Turnstile-Token": "good"},
        )
        # the same question again is answered from what was kept, so nothing is checked
        kept = client.post("/repos/shop/ask/stream", params=KEYWORD, json=QUESTION, headers=VISITOR)
        left = client.get("/limits", headers=VISITOR).json()

    assert limits["turnstile_site_key"] == "site-key"
    assert refused.status_code == 403 and "person" in refused.json()["detail"]
    assert bad.status_code == 403
    assert good.status_code == 200 and good.json()["saved"] is False
    assert events_of(kept.text)[-1][1]["saved"] is True
    # Cloudflare was asked about each token with the visitor's address
    assert cloudflare.asked == [
        ("", "203.0.113.7"),
        ("forged", "203.0.113.7"),
        ("good", "203.0.113.7"),
    ]
    # refused questions are not counted against the visitor
    assert left["asks_left_hour"] == limits["asks_left_hour"] - 1


@pytestmark_db
def test_turnstile_guards_repo_adds(demo_repo, test_db_url, tmp_path):
    cloudflare = Cloudflare()
    settings = {**TURNSTILE, "clone_dir": tmp_path / "clones"}
    with client_for(test_db_url, None, verify_person=cloudflare, **settings) as client:
        refused = client.post(
            "/repos", json={"url": "https://github.com/encode/httpx"}, headers=VISITOR
        )
        left = client.get("/limits", headers=VISITOR).json()

    assert refused.status_code == 403 and "person" in refused.json()["detail"]
    assert left["adds_left_today"] == 2


@pytestmark_db
def test_turnstile_is_off_without_both_keys(demo_repo, test_db_url):
    cloudflare = Cloudflare()
    model = Scripted(tax_draft())
    settings = {**DEMO, "turnstile_site_key": "site-key"}
    with client_for(test_db_url, model, verify_person=cloudflare, **settings) as client:
        limits = client.get("/limits").json()
        asked = client.post("/repos/shop/ask", params=KEYWORD, json=QUESTION)

    assert limits["turnstile_site_key"] is None
    assert asked.status_code == 200 and cloudflare.asked == []
