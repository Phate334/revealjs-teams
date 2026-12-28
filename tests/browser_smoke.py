"""Exercise a disposable desktop workspace through its configured Pi Durable model."""

import io
import os
import tempfile
import threading
import time
import uuid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright


def check_export(browser, archive, slug, sid):
    with tempfile.TemporaryDirectory() as directory:
        with ZipFile(io.BytesIO(archive)) as bundle:
            assert all(
                path.startswith(slug + "/") and ".." not in path.split("/") for path in bundle.namelist()
            )
            assert not any("references/" in path or "AGENTS.md" in path for path in bundle.namelist())
            bundle.extractall(directory)
        handler = partial(SimpleHTTPRequestHandler, directory=directory)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                tab = browser.new_page()
                tab.goto(f"http://127.0.0.1:{server.server_port}/{slug}/#/{sid}")
                expect(tab.locator("section.present")).to_contain_text("核心效益")
            finally:
                server.shutdown()


def run(browser):
    root = os.getenv("TEAMS_TEST_URL", "http://127.0.0.1:8000").rstrip("/")
    slug = "smoke-" + uuid.uuid4().hex[:10]
    errors = []

    def editor(name, url):
        page = browser.new_page(viewport={"width": 1366, "height": 790})
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.goto(url)
        page.fill("#who", name)
        page.press("#who", "Enter")
        return page

    first = editor("小花", root)
    first.click("#create")
    first.fill("#projectTitle", "年度產品路線圖")
    first.fill("#slug", slug)
    first.click("#submitProject")
    first.wait_for_url("**/edit")
    base = root + "/api/projects/" + slug
    second = editor("小明", first.url)
    third = editor("小安", first.url)

    def send(page, text=None):
        if text is not None:
            page.fill("#prompt", text)
        with page.expect_response(
            lambda r: r.url.endswith("/commands") and r.request.method == "POST"
        ) as result:
            page.click("#send")
        assert result.value.status == 202, result.value.text()
        expect(page.locator("#prompt")).to_have_value("")
        return result.value.json()

    def done(cmd):
        deadline = time.monotonic() + 330
        while time.monotonic() < deadline:
            item = first.request.get(base + "/commands/" + cmd["id"]).json()
            if item["status"] not in ("queued", "running"):
                assert item["status"] == "done", item["reply"]
                return item
            time.sleep(0.4)
        raise TimeoutError(cmd["id"])

    expect(first.locator("#welcome")).to_be_visible()
    expect(first.locator("#slides button")).to_have_count(0)
    third.fill("#prompt", "@abcdef12")
    expect(third.locator("#suggestions")).to_be_hidden()
    expect(third.locator("#mode")).to_have_value("edit")
    third.fill("#prompt", "")
    code = "松林" + uuid.uuid4().hex[:6]
    initial = send(
        first, f"團隊內部代號{code}，記住但不要寫在投影片上。建立三頁初稿，標題依序為提案、效益、結語。"
    )
    assert done(initial)["commit_sha"]
    for page in (first, second, third):
        expect(page.locator("#slides button")).to_have_count(3)
    target = third.locator("#slides button").nth(1).get_attribute("data-id")
    assert code not in str(first.request.get(base + "/state").json()["slides"])
    third.fill("#prompt", "#2 精簡效益，標題改成「核心效益」")
    expect(third.locator("#bindings")).to_contain_text("#2")
    insertion = send(second, "在第一頁之後插入一頁「團隊背景」，保留原有三頁。")
    edit = send(third)
    assert edit["page_refs"] == [{"page": 2, "id": target}]
    assert done(insertion)["commit_sha"]
    sha = done(edit)["commit_sha"]
    assert sha
    for page in (first, second, third):
        row = page.locator("#slides button").nth(2)
        expect(row).to_have_attribute("data-id", target)
        expect(row).to_contain_text("核心效益")
    first.locator(f'#messages [data-version="{sha}"]').click()
    expect(first.locator("#patch")).to_contain_text("核心效益")
    first.click("#closeDiff")
    third.select_option("#mode", "discuss")
    discussion = done(send(third, "第一位成員指定的團隊內部代號是什麼？只回答代號。"))
    assert not discussion["commit_sha"] and code in discussion["reply"]
    first.click("[data-tab=files]")
    first.set_input_files("#file", {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"notes"})
    expect(first.locator("#refs")).to_contain_text("notes.txt")
    check_export(browser, first.request.get(base + "/download").body(), slug, target)
    assert not errors, errors
    assert first.request.delete(base).ok


if __name__ == "__main__":
    with sync_playwright() as playwright:
        run(playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN")))
    print("Shared Pi Durable conversation and ZIP playback passed.")
