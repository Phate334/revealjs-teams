"""Run in a disposable local instance with TEAMS_AGENT_BACKEND=local and Reveal.js installed."""

import io
import os
import tempfile
import threading
import uuid
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from zipfile import ZipFile

from playwright.sync_api import expect, sync_playwright


def check_export(browser, archive, slug):
    with tempfile.TemporaryDirectory() as directory:
        with ZipFile(io.BytesIO(archive)) as bundle:
            assert all(
                path.startswith(slug + "/") and ".." not in path.split("/") for path in bundle.namelist()
            )
            bundle.extractall(directory)
        handler = partial(SimpleHTTPRequestHandler, directory=directory)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                tab = browser.new_page()
                tab.goto(f"http://127.0.0.1:{server.server_port}/{slug}/#/start")
                expect(tab.locator("section.present h2")).to_have_text("其他人更新")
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
    first.wait_for_selector('[data-id="start"]')
    first.set_viewport_size({"width": 390, "height": 844})
    assert first.evaluate("document.body.scrollWidth<=innerWidth")
    first.set_viewport_size({"width": 1366, "height": 790})
    second = editor("小明", first.url)
    second.wait_for_selector('[data-id="start"]')
    standalone = browser.new_page()
    standalone.goto(root + "/p/" + slug + "/#/start")
    expect(standalone.locator("section.present h2")).to_have_text("開始編輯")
    first.click('[data-id="start"]')
    first.click("#edit")
    first.fill("#markdown", '## 編輯測試\n\n<span class="fragment">Hello</span>')
    first.click('[data-id="cover"]')
    first.click('[data-id="start"]')
    assert "編輯測試" in first.input_value("#markdown")
    first.click("#save")
    expect(first.locator("#draftState")).to_have_text("")
    first.click("#preview")
    expect(first.frame_locator("#deck").locator("section.present h2")).to_have_text("編輯測試")
    first.evaluate("document.querySelector('iframe').contentWindow.Reveal.nextFragment()")
    second.click("#add")
    for page in [first, second]:
        page.wait_for_selector("#slides button:nth-child(3)")
    first.wait_for_function(
        "document.querySelector('iframe').contentWindow.Reveal?.getIndices().h===2 && document.querySelector('iframe').contentWindow.Reveal.getIndices().f===0"
    )
    expect(first.locator("[aria-current=true]")).to_have_attribute("data-id", "start")
    first.click("#edit")
    first.fill("#markdown", "## 我的文字")
    second.click('[data-id="start"]')
    second.fill("#markdown", "## 其他人更新")
    second.click("#save")
    expect(second.locator("#draftState")).to_have_text("")
    expect(first.locator("#draftState")).to_have_text("原頁已變更")
    assert first.input_value("#markdown") == "## 我的文字"
    first.click("#save")
    first.wait_for_selector("[data-decision=retry]")
    assert not second.locator("[data-decision=retry]").count()
    first.click("[data-decision=cancel]")
    first.click("[data-tab=versions]")
    first.wait_for_selector("#log article:nth-child(4)")
    first.click("[data-tab=files]")
    first.wait_for_function(
        "document.querySelector('iframe').contentDocument.querySelector('#start')?.innerText.includes('其他人更新')"
    )
    first.evaluate("window.beforeUpload=document.querySelector('iframe').contentDocument")
    first.set_input_files("#file", {"name": "file.png", "mimeType": "image/png", "buffer": b"abc"})
    expect(first.locator("#refs")).to_contain_text("file.png")
    first.click("[data-tab=chat]")
    first.select_option("#scope", "project")
    first.fill("#prompt", "列出參考資料")
    first.click("#send")
    expect(first.locator("#messages")).to_contain_text("file.png")
    assert first.evaluate("window.beforeUpload===document.querySelector('iframe').contentDocument")
    expect(standalone.locator("section.present h2")).to_have_text("開始編輯")
    check_export(browser, first.request.get(root + "/api/projects/" + slug + "/download").body(), slug)
    assert not errors, errors
    assert first.request.delete(root + "/api/projects/" + slug).ok


if __name__ == "__main__":
    with sync_playwright() as playwright:
        run(playwright.chromium.launch(executable_path=os.getenv("CHROMIUM_BIN")))
    print("Editor collaboration and ZIP playback passed.")
