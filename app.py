import hashlib
import threading
import httpx
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("TEAMS_DATA", HERE / ".local-data")).resolve()
ROOT = DATA / "workspaces"
VENDOR = DATA / "reveal"
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MEDIA = re.compile(r".+-[a-f0-9]{8,64}\.(png|jpe?g|gif|webp|avif|mp4|webm|mp3|ogg|wav)")
NO_STORE = {"Cache-Control": "no-store"}
app = FastAPI(version="0.1.0", title="Reveal.js Teams")


class Project(BaseModel):
    slug: str = Field(min_length=1, max_length=63)
    title: str = Field(max_length=150)
    creator: str = Field(max_length=60)


def workspace(slug):
    path = ROOT / slug
    if not SLUG.fullmatch(slug) or path.is_symlink() or not path.is_dir():
        raise HTTPException(404)
    return path


@app.get("/api/projects")
def projects():
    items = []
    for folder in sorted(ROOT.glob("*")):
        metadata = folder / "project.json"
        if (SLUG.fullmatch(folder.name) and not folder.is_symlink()
                and not metadata.is_symlink() and metadata.is_file()):
            items.append(json.loads(metadata.read_text()))
    return items


@app.post("/api/projects", status_code=201)
def create(project: Project):
    slug = project.slug
    if not SLUG.fullmatch(slug) or not project.title.strip() or not project.creator.strip():
        raise HTTPException(422, "請確認名稱、標題及網址代稱")
    ROOT.mkdir(parents=True, exist_ok=True)
    target = ROOT / slug
    if target.exists() or target.is_symlink():
        raise HTTPException(409, "網址代稱已使用")
    if not (VENDOR / "dist/reveal.js").is_file():
        raise HTTPException(503, "請先安裝 Reveal.js")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        work = Path(tmp) / "workspace"
        deck = work / "presentation"
        for folder in ["slides", "assets", "css", "js"]:
            (deck / folder).mkdir(parents=True)
        for folder in ["documents", "images", "research", "downloads"]:
            (work / "references" / folder).mkdir(parents=True)
        shutil.copytree(VENDOR, deck / "vendor/reveal")
        shutil.copy(HERE / "templates/AGENTS.md", work)
        shutil.copy(HERE / "templates/index.html", deck)
        # Keep user input out of executable HTML and Markdown.
        (deck / "title.json").write_text(json.dumps(project.title))
        (deck / "slides/start.md").write_text("## 開始編輯\n")
        (work / "project.json").write_text(project.model_dump_json(indent=2))
        (work / ".gitignore").write_text(".DS_Store\n*.tmp\n")
        for args in [["init", "-q", "-b", "main"], ["add", "."],
                     ["-c", "user.name=Teams", "-c", "user.email=teams@localhost",
                      "commit", "-qm", "Initialize " + slug]]:
            subprocess.run(["git", *args], cwd=work, check=True)
        try:
            work.rename(target)
        except OSError:
            if target.exists():
                raise HTTPException(409, "網址代稱已使用")
            raise
    return project


def deck_file(slug, name):
    path = workspace(slug)
    for part in ["presentation", *name.split("/")]:
        if not part or part.startswith(".") or "\\" in part or "\x00" in part:
            raise HTTPException(404)
        path /= part
        if path.is_symlink():
            raise HTTPException(404)
    if not path.is_file():
        raise HTTPException(404)
    return path


@app.get("/api/projects/{slug}/download")
def download(slug: str):
    root = deck_file(slug, "index.html").parent
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        archive = Path(tmp.name)
    try:
        with ZipFile(archive, "w", ZIP_DEFLATED) as out:
            for item in root.rglob("*"):
                name = item.relative_to(root).as_posix()
                if item.is_symlink():
                    raise HTTPException(409, "請移除簡報中的符號連結")
                if item.is_file():
                    out.write(deck_file(slug, name), slug + "/" + name)
        return FileResponse(archive, filename=slug + ".zip", headers=NO_STORE,
                            background=BackgroundTask(archive.unlink))
    except Exception:
        archive.unlink(missing_ok=True)
        raise


@app.get("/")
@app.get("/p/{slug}/edit")
def editor(slug: str = ""):
    if slug:
        workspace(slug)
    return FileResponse(HERE / "templates/home.html", headers=NO_STORE)


@app.get("/p/{slug}/{name:path}")
def play(slug: str, name: str):
    path = deck_file(slug, name or "index.html")
    headers = NO_STORE
    if MEDIA.fullmatch(path.name):
        headers = {"Cache-Control": "private, max-age=31536000, immutable"}
    return FileResponse(path, headers=headers)


locks = {}


class Change(BaseModel):
    creator: str = Field(min_length=1, max_length=60)
    revision: str
    content: str = Field(max_length=30000)
    generate: bool = False


def current(slug):
    content = deck_file(slug, "slides/start.md").read_text()
    return {"content": content, "revision": hashlib.sha256(content.encode()).hexdigest()}


@app.get("/api/projects/{slug}/start")
def read_slide(slug: str):
    return current(slug)


def generate(work, instruction, markdown):
    key = os.environ.get("TEAMS_API_KEY")
    if not key:
        raise HTTPException(503, "尚未設定模型金鑰")
    rules = work / "AGENTS.md"
    if rules.is_symlink() or not rules.is_file():
        raise HTTPException(409, "缺少工作區規則")
    try:
        response = httpx.post(
            "https://model-test.phate.dev/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": "muse-glimmer", "messages": [
                {"role": "system", "content": rules.read_text() +
                 "\n此任務僅編輯 start 頁，直接輸出一頁繁體中文 Markdown，勿加程式碼圍欄、HTML 或修改報告。"},
                {"role": "user", "content": f"目前內容：{markdown}\n要求：{instruction}"}]},
            timeout=90)
        response.raise_for_status()
        result = response.json()["choices"][0]["message"]["content"]
    except (httpx.HTTPError, ValueError, IndexError, KeyError, TypeError) as error:
        raise HTTPException(502, "模型請求失敗或回應格式不符") from error
    if not isinstance(result, str) or not result.strip() or len(result) > 30000:
        raise HTTPException(502, "模型未產生有效內容")
    return result.strip() + "\n"


@app.put("/api/projects/{slug}/start")
def change(slug: str, edit: Change):
    work = workspace(slug)
    with locks.setdefault(slug, threading.Lock()):
        before = current(slug)
        if edit.revision != before["revision"]:
            raise HTTPException(409, "此頁已有變更，請重新載入後再編輯")
        content = generate(work, edit.content, before["content"]) if edit.generate else edit.content
        if content == before["content"]:
            return before
        path = deck_file(slug, "slides/start.md")
        if current(slug) != before:
            raise HTTPException(409, "產生期間內容已變更")
        with tempfile.NamedTemporaryFile("w", dir=work, delete=False) as tmp:
            tmp.write(content)
        Path(tmp.name).replace(path)
        try:
            subprocess.run(["git", "-c", "user.name=Teams", "-c", "user.email=teams@localhost",
                            "commit", "-qm", "Edit start by " + " ".join(edit.creator.split()),
                            "--only", "--", "presentation/slides/start.md"], cwd=work, check=True)
        except (OSError, subprocess.CalledProcessError):
            path.write_text(before["content"])
            raise
        return current(slug)
