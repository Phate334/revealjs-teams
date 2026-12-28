import pytest
from fastapi.testclient import TestClient

from revealjs_teams import config
from revealjs_teams.app import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA", data)
    monkeypatch.setattr(config, "ROOT", data / "workspaces")
    monkeypatch.setattr(config, "VENDOR", data / "reveal")
    monkeypatch.setattr(config, "STATE_DIR", data / "state")
    (data / "reveal/dist").mkdir(parents=True)
    (data / "reveal/dist/reveal.js").write_text("// fake reveal")
    (data / "reveal/dist/reveal.css").write_text("/* css */")
    with TestClient(app) as c:
        yield c


def make(client, slug="demo", title="示範簡報"):
    r = client.post("/api/projects", json={"slug": slug, "title": title, "creator": "小明"})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_list_and_slug_validation(client):
    make(client)
    assert (
        client.post("/api/projects", json={"slug": "demo", "title": "重複", "creator": "乙"}).status_code
        == 409
    )
    assert (
        client.post("/api/projects", json={"slug": "../evil", "title": "x", "creator": "乙"}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/projects", json={"slug": "Bad_Slug", "title": "x", "creator": "乙"}
        ).status_code
        == 422
    )
    projects = client.get("/api/projects").json()
    assert [p["slug"] for p in projects] == ["demo"]
    assert projects[0]["title"] == "示範簡報" and projects[0]["slide_count"] == 0


def test_play_cache_download_and_references_isolation(client):
    make(client)
    r = client.get("/p/demo/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert client.get("/p/demo/../etc/passwd").status_code in (404, 422)
    assert client.get("/p/demo/references").status_code == 404

    upload = client.post(
        "/api/projects/demo/references/upload",
        data={"category": "images", "author": "小明"},
        files={"file": ("secret.png", b"fake-png")},
    )
    assert upload.status_code == 201
    assert (
        client.get("/api/projects/demo/references").json()[0]["path"] == "references/images/secret.png"
    )

    with client.stream("GET", "/api/projects/demo/download") as resp:
        assert resp.status_code == 200
        import io
        import zipfile

        names = zipfile.ZipFile(io.BytesIO(b"".join(resp.iter_bytes()))).namelist()
    assert all(n.startswith("demo/") for n in names)
    assert "demo/index.html" in names
    assert not any(
        "references" in n or "AGENTS" in n or "/.git/" in n or n.endswith("/.git") for n in names
    )


def test_state_and_rules_custom_preserved(client):
    make(client)
    rules = client.get("/api/projects/demo/agents").json()
    assert rules["custom"] == ""
    r = client.put(
        "/api/projects/demo/agents",
        json={"custom": "用繁體中文，黑底風格。", "author": {"name": "小明", "anon_id": "a1"}},
    )
    assert r.status_code == 200 and "黑底風格" in r.json()["custom"]


def test_reference_only_change_preserves_deck_revision(client):
    make(client)
    base = "/api/projects/demo"
    before = client.get(base + "/state").json()
    response = client.post(
        base + "/references/upload",
        data={"category": "documents", "author": "甲"},
        files={"file": ("source.txt", b"hello")},
    )
    assert response.is_success
    after = client.get(base + "/state").json()
    assert after["revision"] != before["revision"]
    assert after["deck_revision"] == before["deck_revision"]
