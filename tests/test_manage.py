"""Adding, refreshing and removing repositories through the API."""

import json
import subprocess
import threading
import time

import pytest
from fastapi.testclient import TestClient

from atlas.api import create_app, manage
from atlas.config import Settings
from atlas.embedding import get_embedder
from support import commit_all, write_repo
from test_answer import SHOP

pytestmark = pytest.mark.db

LOCAL = ("127.0.0.1", 50000)


def client_for(test_db_url, tmp_path, embedder=None, where=LOCAL, **settings) -> TestClient:
    app = create_app(
        Settings(
            database_url=test_db_url,
            embedder="hashing",
            clone_dir=tmp_path / "clones",
            _env_file=None,
            **settings,
        ),
        make_embedder=lambda: embedder or get_embedder("hashing"),
    )
    return TestClient(app, base_url="http://127.0.0.1", client=where)


def finished(client: TestClient, job: dict, seconds: float = 30) -> dict:
    deadline = time.monotonic() + seconds
    while job["state"] == "running":
        assert time.monotonic() < deadline, f"job still {job['stage']}"
        time.sleep(0.05)
        job = client.get(f"/jobs/{job['id']}").json()
    return job


def shop(tmp_path, name="shop"):
    root = write_repo(tmp_path / name, SHOP)
    commit_all(root, "first")
    return root


def test_a_local_folder_is_indexed_and_embedded(db, test_db_url, tmp_path):
    root = shop(tmp_path)
    with client_for(test_db_url, tmp_path) as client:
        started = client.post("/repos", json={"path": str(root)})
        assert started.status_code == 202 and started.json()["stage"] in ("starting", "indexing")
        job = finished(client, started.json())
        repos = client.get("/repos").json()
        hits = client.get("/repos/shop/search", params={"q": "tax", "retriever": "hybrid"})

    assert job["state"] == "done" and job["detail"] == ""
    assert job["files"] == len(SHOP) and job["symbols"] > 0
    assert job["total"] == job["done"] > 0
    (repo,) = repos
    assert repo["name"] == "shop" and repo["root_path"] == str(root.resolve())
    assert repo["cloned"] is False and repo["embedded_with"] == ["hashing:256"]
    assert hits.status_code == 200 and hits.json()["hits"]


def test_keyword_only_when_asked_not_to_embed(db, test_db_url, tmp_path):
    root = shop(tmp_path)
    with client_for(test_db_url, tmp_path) as client:
        job = finished(
            client, client.post("/repos", json={"path": str(root), "embed": False}).json()
        )
        repos = client.get("/repos").json()
    assert job["state"] == "done" and job["total"] == 0
    assert repos[0]["embedded_with"] == []


def test_a_git_url_is_cloned_refreshed_and_removed(db, test_db_url, tmp_path, monkeypatch):
    origin = shop(tmp_path, "origin")
    # file:// is refused for real, so let this one test clone from a folder
    monkeypatch.setattr(manage, "URL", manage.re.compile(r"^file://"))
    with client_for(test_db_url, tmp_path) as client:
        job = finished(
            client, client.post("/repos", json={"url": f"file://{origin}", "name": "shop"}).json()
        )
        clone = tmp_path / "clones" / "shop"
        before = client.get("/repos").json()[0]

        (origin / "shop" / "extra.py").write_text("def extra():\n    return 1\n")
        newer = commit_all(origin, "second")
        refreshed = finished(
            client, client.post("/repos/shop/refresh", json={"embed": False}).json()
        )
        after = client.get("/repos").json()[0]

        removed = client.delete("/repos/shop")
        left = client.get("/repos").json()

    assert job["state"] == "done", job["detail"]
    assert before["cloned"] is True and before["root_path"] == str(clone.resolve())
    # a shallow clone: one commit is all Atlas needs
    count = subprocess.run(
        ["git", "-C", str(clone), "rev-list", "--count", "HEAD"], capture_output=True, text=True
    )
    assert count.stdout.strip() == "1" or not clone.exists()
    assert refreshed["state"] == "done", refreshed["detail"]
    assert after["commit"] == newer and after["files"] == before["files"] + 1
    assert removed.status_code == 204 and left == []
    assert not clone.exists()
    # the folder it was cloned from is untouched
    assert (origin / "shop" / "extra.py").exists()


def test_removing_a_local_folder_keeps_the_folder(db, test_db_url, tmp_path):
    root = shop(tmp_path)
    with client_for(test_db_url, tmp_path) as client:
        finished(client, client.post("/repos", json={"path": str(root), "embed": False}).json())
        assert client.delete("/repos/shop").status_code == 204
        assert client.get("/repos").json() == []
    assert (root / "shop" / "pricing.py").exists()


def test_what_is_refused_and_why(db, test_db_url, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    root = shop(tmp_path)
    with client_for(test_db_url, tmp_path) as client:
        answers = {
            "relative": client.post("/repos", json={"path": "shop"}),
            "missing": client.post("/repos", json={"path": str(tmp_path / "nope")}),
            "not git": client.post("/repos", json={"path": str(plain)}),
            "neither": client.post("/repos", json={}),
            "both": client.post("/repos", json={"path": str(root), "url": "https://x.org/a"}),
            "file url": client.post("/repos", json={"url": "file:///etc"}),
            "ext url": client.post("/repos", json={"url": "ext::sh -c touch% /tmp/pwned"}),
            "option url": client.post("/repos", json={"url": "--upload-pack=touch /tmp/x"}),
            "odd name": client.post("/repos", json={"path": str(root), "name": "../up"}),
        }
        finished(client, client.post("/repos", json={"path": str(root), "embed": False}).json())
        other = shop(tmp_path / "elsewhere")
        clash = client.post("/repos", json={"path": str(other)})
        again = finished(
            client, client.post("/repos", json={"path": str(root), "embed": False}).json()
        )

    assert {k: r.status_code for k, r in answers.items()} == dict.fromkeys(answers, 422)
    assert "full path" in answers["relative"].json()["detail"]
    assert "is not a git repository" in answers["not git"].json()["detail"]
    assert "https://" in answers["file url"].json()["detail"]
    assert clash.status_code == 409 and "another name" in clash.json()["detail"]
    # the same folder again is just indexed again
    assert again["state"] == "done"


def test_only_this_machine_may_change_repos(db, test_db_url, tmp_path):
    root = shop(tmp_path)
    body = {"path": str(root)}
    with client_for(test_db_url, tmp_path, where=("192.168.1.20", 50000)) as client:
        remote = client.post("/repos", json=body)
        # reading is fine from anywhere the server is reachable
        assert client.get("/repos").status_code == 200
    with client_for(test_db_url, tmp_path) as client:
        # a page from another name that resolves here: DNS rebinding
        rebound = client.post("/repos", json=body, headers={"host": "evil.example"})
        # what a plain form on another site can send: JSON, labelled as text
        form = client.post(
            "/repos", content=json.dumps(body), headers={"content-type": "text/plain"}
        )
    with client_for(test_db_url, tmp_path, manage_repos=False) as client:
        off = client.post("/repos", json=body)

    assert remote.status_code == rebound.status_code == off.status_code == 403
    assert form.status_code == 415
    assert "switched off" in off.json()["detail"]


class Held:
    """The hashing embedder, held at its first batch until the test lets go."""

    def __init__(self) -> None:
        self.inner = get_embedder("hashing")
        self.name = self.inner.name
        self.started = threading.Event()
        self.release = threading.Event()

    def embed_documents(self, texts):
        self.started.set()
        self.release.wait(5)
        return self.inner.embed_documents(texts)

    def embed_query(self, text):
        return self.inner.embed_query(text)


def test_one_job_at_a_time_and_stopping_keeps_the_index(db, test_db_url, tmp_path, monkeypatch):
    # small batches, so a stop lands with some of the repo still to embed
    monkeypatch.setattr(manage.embedding_store, "ROUND", 2)
    root, other = shop(tmp_path), shop(tmp_path, "other")
    held = Held()
    with client_for(test_db_url, tmp_path, embedder=held) as client:
        job = client.post("/repos", json={"path": str(root)}).json()
        assert held.started.wait(10)
        second = client.post("/repos", json={"path": str(other)})
        locked = client.delete("/repos/shop")
        stopping = client.delete(f"/jobs/{job['id']}").json()
        held.release.set()
        stopped = finished(client, stopping)
        repos = client.get("/repos").json()
        listed = client.get("/jobs").json()

    assert second.status_code == 409 and "being worked on" in second.json()["detail"]
    assert locked.status_code == 409
    assert stopping["stopping"] is True
    assert stopped["state"] == "cancelled" and "keyword search works" in stopped["detail"]
    # indexed, but not counted as embedded until every chunk has a vector
    assert repos[0]["name"] == "shop" and repos[0]["embedded_with"] == []
    assert listed[0]["id"] == job["id"]


def test_a_failed_clone_leaves_nothing_behind(db, test_db_url, tmp_path, monkeypatch):
    monkeypatch.setattr(manage, "URL", manage.re.compile(r"^file://"))
    with client_for(test_db_url, tmp_path) as client:
        job = finished(
            client, client.post("/repos", json={"url": f"file://{tmp_path}/missing"}).json()
        )
        repos = client.get("/repos").json()
    assert job["state"] == "failed" and job["detail"].startswith("git clone failed:")
    assert repos == [] and not (tmp_path / "clones" / "missing").exists()


def test_a_clone_made_by_hand_is_never_reset_or_deleted(db, test_db_url, tmp_path):
    # the benchmark repos sit in the clone folder too, cloned there by hand
    by_hand = tmp_path / "clones" / "shop"
    by_hand.parent.mkdir()
    shop(tmp_path / "clones")
    with client_for(test_db_url, tmp_path) as client:
        finished(client, client.post("/repos", json={"path": str(by_hand), "embed": False}).json())
        listed = client.get("/repos").json()[0]
        refreshed = finished(
            client, client.post("/repos/shop/refresh", json={"embed": False}).json()
        )
        assert client.delete("/repos/shop").status_code == 204

    assert listed["cloned"] is False
    # refreshed by indexing again, with no git fetch or reset
    assert refreshed["state"] == "done"
    assert (by_hand / "shop" / "pricing.py").exists()
