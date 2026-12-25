import json
import time

import pytest
from fastapi.testclient import TestClient

import app as app_module


@pytest.fixture()
def client(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(app_module, "DATA", data)
    monkeypatch.setattr(app_module, "ROOT", data / "workspaces")
    monkeypatch.setattr(app_module, "VENDOR", data / "reveal")
    monkeypatch.setattr(app_module, "STATE_DIR", data / "state")
    monkeypatch.setattr(app_module.settings, "teams_agent_backend", "local")
    (data / "reveal/dist").mkdir(parents=True)
    (data / "reveal/dist/reveal.js").write_text("// fake reveal")
    (data / "reveal/dist/reveal.css").write_text("/* css */")
    with TestClient(app_module.app) as c:
        yield c


def make(client, slug="demo", title="示範簡報"):
    r = client.post("/api/projects", json={"slug": slug, "title": title, "creator": "小明"})
    assert r.status_code == 201, r.text
    return r.json()


def wait_done(client, slug, cmd_id, timeout=15):
    deadline = time.time() + timeout
    while time.time() < deadline:
        cmd = client.get(f"/api/projects/{slug}/commands/{cmd_id}").json()
        if cmd["status"] in ("done", "failed", "needs_confirmation", "cancelled"):
            return cmd
        time.sleep(0.2)
    raise AssertionError(f"command {cmd_id} not finished: {cmd}")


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
        client.post("/api/projects", json={"slug": "Bad_Slug", "title": "x", "creator": "乙"}).status_code
        == 422
    )
    projects = client.get("/api/projects").json()
    assert [p["slug"] for p in projects] == ["demo"]
    assert projects[0]["title"] == "示範簡報" and projects[0]["slide_count"] == 2


def test_slides_queue_add_and_manual(client):
    make(client)
    slides = client.get("/api/projects/demo/slides").json()
    assert [s["id"] for s in slides["slides"]] == ["cover", "start"]
    author = {"name": "小明", "anon_id": "a1"}

    r = client.post(
        "/api/projects/demo/commands",
        json={
            "kind": "add_slide",
            "content": "新頁面",
            "after_slide_id": "cover",
            "base_revision": slides["revision"],
            "author": author,
        },
    )
    assert r.status_code == 202
    assert wait_done(client, "demo", r.json()["id"])["status"] == "done"

    slides = client.get("/api/projects/demo/slides").json()
    assert [s["id"] for s in slides["slides"]] == ["cover", slides["slides"][1]["id"], "start"]
    new_id = slides["slides"][1]["id"]
    assert new_id.startswith("s-")

    # 冪等：重送同一 client id 不重複執行
    r2 = client.post(
        "/api/projects/demo/commands",
        json={
            "id": "client-1",
            "kind": "add_slide",
            "content": "不應出現",
            "base_revision": slides["revision"],
            "author": author,
        },
    )
    assert r2.status_code == 202
    dup = client.post(
        "/api/projects/demo/commands",
        json={
            "id": "client-1",
            "kind": "add_slide",
            "content": "不應出現",
            "base_revision": slides["revision"],
            "author": author,
        },
    )
    assert dup.status_code == 200 and dup.json()["id"] == "client-1"
    wait_done(client, "demo", "client-1")
    assert len(client.get("/api/projects/demo/slides").json()["slides"]) == 4

    # 頁碼轉 Slide ID：改第 3 頁（start）應命中正確 ID
    r3 = client.post(
        "/api/projects/demo/commands",
        json={
            "kind": "manual",
            "slide_id": "start",
            "content": "## 手動修改\n",
            "base_revision": slides["revision"],
            "author": author,
        },
    )
    assert wait_done(client, "demo", r3.json()["id"])["status"] == "done"
    by_id = {s["id"]: s for s in client.get("/api/projects/demo/slides").json()["slides"]}
    assert by_id["start"]["content"] == "## 手動修改\n"


def test_conflict_when_target_modified_after_base(client):
    make(client)
    slides = client.get("/api/projects/demo/slides").json()
    author = {"name": "乙", "anon_id": "b1"}
    first = client.post(
        "/api/projects/demo/commands",
        json={
            "kind": "manual",
            "slide_id": "start",
            "content": "## 第一次\n",
            "base_revision": slides["revision"],
            "author": author,
        },
    ).json()
    assert wait_done(client, "demo", first["id"])["status"] == "done"
    # 第二筆仍用舊 base_revision：目標已變更，應暫停確認而非覆蓋
    second = client.post(
        "/api/projects/demo/commands",
        json={
            "kind": "manual",
            "slide_id": "start",
            "content": "## 第二次\n",
            "base_revision": slides["revision"],
            "author": author,
        },
    ).json()
    assert wait_done(client, "demo", second["id"])["status"] == "needs_confirmation"
    assert client.get("/api/projects/demo/slides").json()["slides"][-1]["content"] == "## 第一次\n"
    # 確認重試後以最新版本執行成功
    r = client.post(
        f"/api/projects/demo/commands/{second['id']}/confirm",
        json={
            "decision": "retry",
            "anon_id": "b1",
            "base_revision": client.get("/api/projects/demo/slides").json()["revision"],
        },
    )
    assert r.status_code == 200
    assert wait_done(client, "demo", second["id"])["status"] == "done"


def test_local_agent_edit_and_research(client):
    make(client)
    r = client.post(
        "/api/projects/demo/commands",
        json={
            "kind": "agent",
            "text": "把這一頁改成重點整理",
            "slide_ids": ["start"],
            "author": {"name": "小明", "anon_id": "a1"},
        },
    )
    cmd = wait_done(client, "demo", r.json()["id"])
    assert cmd["status"] == "done" and cmd["commit_sha"]
    by_id = {s["id"]: s for s in client.get("/api/projects/demo/slides").json()["slides"]}
    assert "把這一頁改成重點整理" in by_id["start"]["content"]
    # 只有研究時不應有新提交
    before = client.get("/api/projects/demo").json()["git_revision"]
    r2 = client.post(
        "/api/projects/demo/commands",
        json={"kind": "agent", "text": "研究一下參考資料", "author": {"name": "小明", "anon_id": "a1"}},
    )
    cmd2 = wait_done(client, "demo", r2.json()["id"])
    assert cmd2["status"] == "done" and not cmd2["commit_sha"]
    assert client.get("/api/projects/demo").json()["git_revision"] == before


def test_play_cache_download_and_references_isolation(client):
    make(client)
    r = client.get("/p/demo/")
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert "start" in r.text
    assert client.get("/p/demo/../etc/passwd").status_code in (404, 422)
    assert client.get("/p/demo/references").status_code == 404

    upload = client.post(
        "/api/projects/demo/references/upload",
        data={"category": "images", "author": "小明"},
        files={"file": ("secret.png", b"fake-png")},
    )
    assert upload.status_code == 201
    assert client.get("/api/projects/demo/references").json()[0]["path"] == "references/images/secret.png"

    with client.stream("GET", "/api/projects/demo/download") as resp:
        assert resp.status_code == 200
        import io
        import zipfile

        names = zipfile.ZipFile(io.BytesIO(b"".join(resp.iter_bytes()))).namelist()
    assert all(n.startswith("demo/") for n in names)
    assert "demo/index.html" in names and "demo/slides/start.md" in names
    assert not any(
        "references" in n or "AGENTS" in n or "/.git/" in n or n.endswith("/.git") for n in names
    )


def test_state_and_rules_custom_preserved(client):
    make(client)
    assert client.get("/api/projects/demo/state").json()["slide_count"] == 2
    rules = client.get("/api/projects/demo/agents").json()
    assert "teams:custom:start" in rules["content"]
    r = client.put(
        "/api/projects/demo/agents",
        json={"custom": "用繁體中文，黑底風格。", "author": {"name": "小明", "anon_id": "a1"}},
    )
    assert r.status_code == 200 and "黑底風格" in r.json()["content"]


def test_sse_replay(client):
    # HTTPX TestClient buffers an endless SSE response. Read the generator directly.
    import asyncio

    from starlette.requests import Request

    make(client)
    app_module.emit("demo", "test")

    async def read():
        request = Request({"type": "http", "headers": [(b"last-event-id", b"1")]})
        response = await app_module.events("demo", request)
        assert response.media_type == "text/event-stream"
        stream = response.body_iterator
        try:
            message = await asyncio.wait_for(anext(stream), 2)
            assert message.startswith("id: 2\n")
            assert json.loads(message.split("data: ")[1])["type"] == "test"
        finally:
            await stream.aclose()

    asyncio.run(read())


BASE = "/api/projects/demo"
AUTHOR = {"name": "小明", "anon_id": "alpha"}


def submit(client, kind, **fields):
    response = client.post(BASE + "/commands", json={"kind": kind, "author": AUTHOR, **fields})
    assert response.status_code == 202, response.text
    return wait_done(client, "demo", response.json()["id"])


def test_order_is_versioned_and_old_page_numbers_follow_ids(client):
    make(client)
    original = client.get(BASE + "/slides").json()
    insert = submit(client, "add_slide", after_slide_id="cover")
    before = client.get(BASE + "/slides").json()
    moved = submit(client, "move_slide", slide_id="start", to_index=0)
    result = client.get(BASE + "/slides").json()
    assert result["revision"] == moved["commit_sha"] != before["revision"]
    assert [p["id"] for p in result["slides"]] == ["start", "cover", insert["new_slide_id"]]
    cmd = submit(client, "agent", pages=[2], base_revision=original["revision"], text="舊版第二頁")
    assert cmd["targets"] == ["start"] and cmd["status"] == "done"
    assert "舊版第二頁" in client.get("/p/demo/slides/start.md").text
    deleted = submit(client, "delete_slide", slide_id="start", base_revision=before["revision"])
    assert deleted["status"] == "needs_confirmation"
    assert submit(client, "delete_slide", slide_id="start")["status"] == "done"
    missing = submit(client, "agent", pages=[2], base_revision=original["revision"], text="不可改到其他頁")
    assert missing["status"] == "needs_confirmation"
    assert "不可改到其他頁" not in client.get("/p/demo/slides/cover.md").text


def test_confirmation_identity_and_revision(client):
    make(client)
    before = client.get(BASE + "/slides").json()["revision"]
    first = submit(client, "manual", slide_id="start", content="甲")
    second = submit(client, "manual", slide_id="start", content="乙", base_revision=before)
    url = BASE + "/commands/" + second["id"] + "/confirm"
    assert client.post(url, json={"decision": "cancel", "anon_id": "beta"}).status_code == 403
    assert (
        client.post(
            url, json={"decision": "retry", "anon_id": "alpha", "base_revision": before}
        ).status_code
        == 409
    )
    assert client.post(
        url, json={"decision": "retry", "anon_id": "alpha", "base_revision": first["commit_sha"]}
    ).is_success
    assert wait_done(client, "demo", second["id"])["status"] == "done"


def test_history_noop_and_recovery(client):
    make(client)
    work = app_module.workspace("demo")
    cmd = submit(client, "add_slide", content="新內容", id="full-command-id")
    entry = client.get(BASE + "/history").json()[0]
    assert entry["sha"] == cmd["commit_sha"] and entry["author"] == "小明"
    assert "Command-Id: full-command-id" in app_module.git(work, "log", "-1", "--format=%B").stdout
    app_module.update_command("demo", cmd["id"], status="running", commit_sha=None)
    app_module.recover("demo")
    recovered = wait_done(client, "demo", cmd["id"])
    assert recovered["commit_sha"] == cmd["commit_sha"]
    assert client.get(BASE + "/state").json()["slide_count"] == 3
    no_op = submit(client, "manual", slide_id=cmd["new_slide_id"], content="## 新內容\n")
    assert no_op["status"] == "done" and not no_op["commit_sha"]
    assert len(client.get(BASE + "/history").json()) == 2


def test_preserves_unrelated_changes_and_failed_agent_edits(client, monkeypatch):
    make(client)
    work = app_module.workspace("demo")
    original = client.get(BASE + "/slides").json()
    unrelated = work / "references/documents/notes.txt"
    unrelated.write_text("不可清除")
    app_module.git(work, "add", "references")
    assert submit(client, "manual", slide_id="start", content="不應套用")["status"] == "failed"
    assert unrelated.read_text() == "不可清除"
    assert (
        app_module.git(work, "diff", "--cached", "--name-only").stdout.strip()
        == "references/documents/notes.txt"
    )
    app_module.git(work, "commit", "-qm", "Team notes")

    def fail(draft, *args):
        (draft / "presentation/slides/start.md").write_text("半成品")
        raise ValueError("中斷")

    monkeypatch.setitem(app_module.BACKENDS, "local", fail)
    assert submit(client, "agent", text="測試")["status"] == "failed"
    assert client.get(BASE + "/slides").json()["slides"] == original["slides"]
    assert unrelated.read_text() == "不可清除"
    assert not app_module.git(work, "status", "--porcelain").stdout


def test_writes_serialize_and_projects_are_independent(client, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    make(client)
    make(client, "other")
    started, release = threading.Event(), threading.Event()

    def slow(draft, *args):
        (draft / "presentation/slides/start.md").write_text("完成後才可見")
        started.set()
        assert release.wait(8)
        return "已完成"

    monkeypatch.setitem(app_module.BACKENDS, "local", slow)
    task = client.post(BASE + "/commands", json={"author": AUTHOR, "kind": "agent", "text": "更新"}).json()
    assert started.wait(4)
    with ThreadPoolExecutor() as pool:
        upload = pool.submit(
            client.post,
            BASE + "/references/upload",
            data={"category": "images", "author": "乙"},
            files={"file": ("photo.jpg", b"image")},
        )
        try:
            assert client.delete(BASE).status_code == 409
            assert "完成後才可見" not in client.get("/p/demo/slides/start.md").text
            assert client.patch(
                "/api/projects/other", json={"title": "另一份", "author": AUTHOR}
            ).is_success
            assert not upload.done()
        finally:
            release.set()
        assert upload.result().is_success
    cmd = wait_done(client, "demo", task["id"])
    work = app_module.workspace("demo")

    def changed(ref):
        return app_module.git(work, "show", "--pretty=", "--name-only", ref).stdout.strip()

    assert changed(cmd["commit_sha"]) == "presentation/slides/start.md"
    assert changed("HEAD") == "references/images/photo.jpg"
    assert client.get("/api/projects/other/references").json() == []


def test_invalid_agent_changes_are_never_committed(client, monkeypatch):
    make(client)
    before = client.get(BASE + "/slides").json()

    def invalid(draft, *args):
        (draft / "presentation/assets/image-deadbeef.png").write_bytes(b"content")
        return "錯誤檔名"

    monkeypatch.setitem(app_module.BACKENDS, "local", invalid)
    assert submit(client, "agent", text="測試")["status"] == "failed"

    def link(draft, *args):
        (draft / "presentation/assets/secret").symlink_to("../../AGENTS.md")
        return "不允許"

    monkeypatch.setitem(app_module.BACKENDS, "local", link)
    assert submit(client, "agent", text="測試")["status"] == "failed"
    assert client.get(BASE + "/slides").json() == before
    assert client.get("/p/demo/assets/secret").status_code == 404
    assert client.get("/p/demo/assets/.gitkeep").status_code == 404


def test_reference_only_change_preserves_deck_revision(client):
    make(client)
    before = client.get(BASE + "/slides").json()
    response = client.post(
        BASE + "/references/upload",
        data={"category": "documents", "author": "甲"},
        files={"file": ("source.txt", b"hello")},
    )
    assert response.is_success
    after = client.get(BASE + "/slides").json()
    assert after["revision"] != before["revision"]
    assert after["deck_revision"] == before["deck_revision"]
    assert not any(e["type"] == "files.changed" for e in app_module.load_state("demo")["events"])


def test_upgrade_preserves_existing_slide_rules_and_history(client):
    make(client)
    work = app_module.workspace("demo")
    (work / "presentation/slides.json").unlink()
    (work / "presentation/slides/cover.md").unlink()
    (work / "presentation/slides/start.md").write_text("# 自訂內容")
    (work / "AGENTS.md").write_text("## 本專案的語言、風格與內容要求\n藍色風格")
    app_module.git(work, "add", "-A")
    app_module.git(work, "commit", "-qm", "Legacy deck")
    before = app_module.revision(work)
    app_module.upgrade_legacy(work)
    app_module.upgrade_legacy(work)
    assert app_module.revision(work, "HEAD^") == before
    assert client.get(BASE + "/agents").json()["custom"] == "藍色風格"
    assert client.get(BASE + "/slides").json()["slides"][-1]["content"] == "# 自訂內容"
    assert submit(client, "add_slide")["status"] == "done"


def test_rename_preserves_custom_cover_and_url(client):
    make(client)
    assert client.patch(BASE, json={"title": "新名稱", "author": AUTHOR}).is_success
    assert client.get("/p/demo/slides/cover.md").text == "# 新名稱\n"
    submit(client, "manual", slide_id="cover", content="# 自訂封面")
    assert client.patch(BASE, json={"title": "改名", "author": AUTHOR}).is_success
    assert client.get("/p/demo/slides/cover.md").text == "# 自訂封面"
    assert "<title>改名</title>" in client.get("/p/demo/").text


def test_media_keeps_original_and_uses_new_hash_url(client, monkeypatch):
    import hashlib

    make(client)
    client.post(
        BASE + "/references/upload",
        data={"category": "images", "author": "甲"},
        files={"file": ("sample.png", b"image")},
    )
    name = "sample-" + hashlib.sha256(b"image").hexdigest()[:16] + ".png"

    def use_image(draft, *args):
        image = (draft / "references/images/sample.png").read_bytes()
        (draft / "presentation/assets" / name).write_bytes(image)
        (draft / "presentation/slides/start.md").write_text(f"![示範](./assets/{name})")
        return "完成"

    monkeypatch.setitem(app_module.BACKENDS, "local", use_image)
    assert submit(client, "agent", text="放入圖片", slide_ids=["start"])["status"] == "done"
    response = client.get("/p/demo/assets/" + name)
    assert response.content == b"image"
    assert response.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert client.get("/p/demo/slides/start.md").headers["cache-control"] == "no-store"
    assert client.get(BASE + "/references").json()[0]["path"] == "references/images/sample.png"
