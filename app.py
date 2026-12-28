"""A shared Pi Durable conversation and a serialized Git publisher per presentation."""

import asyncio
import hashlib
import html
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.background import BackgroundTask

import history
import mentions
from history import git, revision

logger = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    teams_data: Path = Path(".local-data")
    teams_api_base_url: str = "https://model-test.phate.dev/v1"
    teams_api_key: SecretStr = SecretStr("")
    teams_model: str = "muse-glimmer"
    teams_agent_timeout: int = Field(default=300, ge=10, le=1800)


settings = Settings()

# 模組層級路徑常數：函式以呼叫時讀取，方便測試替換（install_reveal.py 亦匯入 VENDOR）。
DATA = settings.teams_data.resolve()
ROOT = DATA / "workspaces"
VENDOR = DATA / "reveal"
STATE_DIR = DATA / "state"

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SLIDE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
NO_STORE = {"Cache-Control": "no-store"}
REF_CATEGORIES = {"documents", "images", "research", "downloads"}


# ---------------------------------------------------------------- helpers


def workspace(slug: str) -> Path:
    path = ROOT / slug
    if (
        not SLUG.fullmatch(slug)
        or path.is_symlink()
        or not path.is_dir()
        or any(
            (path / name).is_symlink() for name in (".git", "presentation", "references", "AGENTS.md")
        )
        or (path / "project.json").is_symlink()
        or not (path / "project.json").is_file()
    ):
        raise HTTPException(404)
    return path


def safe_parts(path: Path, parts) -> Path:
    """逐段檢查並組裝路徑，阻擋穿越、隱藏檔與符號連結。"""
    if path.is_symlink():
        raise HTTPException(404)
    for part in parts:
        if not part or part.startswith(".") or "\\" in part or "\x00" in part or part in (".", ".."):
            raise HTTPException(404)
        path /= part
        if path.is_symlink():
            raise HTTPException(404)
    return path


def deck_file(slug: str, name: str) -> Path:
    path = safe_parts(workspace(slug), ["presentation", *(name or "index.html").split("/")])
    if not path.is_file():
        raise HTTPException(404)
    return path


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def load_manifest(work: Path) -> list[str]:
    data = json.loads(safe_parts(work, ["presentation", "slides.json"]).read_text())
    ids = [s["id"] for s in data["slides"]]
    if any(not SLIDE_ID.fullmatch(sid) for sid in ids) or len(ids) != len(set(ids)):
        raise ValueError("頁面清單含有無效或重複的 ID")
    return ids


def slide_content(work: Path, slide_id: str) -> str:
    p = safe_parts(work, ["presentation", "slides", f"{slide_id}.md"])
    if not SLIDE_ID.fullmatch(slide_id) or p.is_symlink() or not p.is_file():
        raise HTTPException(404, f"找不到頁面 {slide_id}")
    return p.read_text()


def read_title(work: Path) -> str:
    return json.loads((work / "project.json").read_text())["title"]


def render_index(work: Path) -> None:
    sections = "\n".join(
        f'<section id="{sid}" data-markdown="./slides/{sid}.md" data-separator="(?!)"></section>'
        for sid in load_manifest(work)
    )
    title = html.escape(read_title(work))
    (work / "presentation/index.html").write_text(f"""<!doctype html>
<html lang="zh-Hant">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<link rel="stylesheet" href="./vendor/reveal/dist/reveal.css">
<link rel="stylesheet" href="./vendor/reveal/dist/theme/black.css">
<div class="reveal"><div class="slides">
{sections}
</div></div>
<script src="./vendor/reveal/dist/reveal.js"></script>
<script src="./vendor/reveal/plugin/markdown/markdown.js"></script>
<script>Reveal.initialize({{hash:true, fragmentInURL:true, plugins:[RevealMarkdown]}});</script>
</html>
""")


# ---------------------------------------------------------------- persisted state (outside workspaces)

_state_locks: dict[str, threading.RLock] = {}
_state_locks_guard = threading.Lock()


def state_lock(slug: str) -> threading.RLock:
    with _state_locks_guard:
        return _state_locks.setdefault(slug, threading.RLock())


def state_file(slug: str) -> Path:
    return STATE_DIR / f"{slug}.json"


def load_state(slug: str) -> dict:
    with state_lock(slug):
        try:
            return json.loads(state_file(slug).read_text())
        except FileNotFoundError:
            return {"commands": [], "seq": 0}


def save_state(slug: str, data: dict) -> None:
    # Every atomic queue update invalidates the same dashboard snapshot.
    data["seq"] += 1
    tmp = state_file(slug).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(state_file(slug))


def update_command(slug: str, cmd_id: str, **fields) -> dict | None:
    with state_lock(slug):
        state = load_state(slug)
        for cmd in state["commands"]:
            if cmd["id"] == cmd_id:
                cmd.update(fields)
                cmd["updated_at"] = time.time()
                save_state(slug, state)
                return cmd
    return None


# ---------------------------------------------------------------- shared agent


class AgentError(Exception):
    pass


class ConfirmEdit(Exception):
    """Do not publish any part of this command until the author has reviewed it."""


def request_model(slug, cmd, system, context, slides):
    key = settings.teams_api_key.get_secret_value()
    if not key:
        raise AgentError("尚未設定 TEAMS_API_KEY，無法連線至團隊 Agent。")
    sessions = STATE_DIR / "pi-sessions" / slug
    sessions.mkdir(parents=True, exist_ok=True)
    data = {
        "db": str(sessions / "team.sqlite"),
        "requestId": f"{cmd['id']}:{cmd.get('retry', 0)}",
        "model": settings.teams_model,
        "baseUrl": settings.teams_api_base_url.rstrip("/"),
        "system": system,
        "context": context,
        "text": json.dumps(
            {"成員": cmd["author"]["name"], "模式": cmd["mode"], "要求": cmd["text"]},
            ensure_ascii=False,
        ),
        "entry": {k: cmd.get(k) for k in ("id", "author", "base_revision", "page_refs", "mode")},
        "slides": slides,
    }
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "HOME",
            "LANG",
            "HTTPS_PROXY",
            "NO_PROXY",
            "NODE_USE_ENV_PROXY",
            "NODE_EXTRA_CA_CERTS",
        )
        if k in os.environ
    }
    result = subprocess.run(
        ["node", str(HERE / "durable" / "run.mjs")],
        input=json.dumps(data),
        check=False,
        text=True,
        capture_output=True,
        timeout=settings.teams_agent_timeout,
        env=dict(env, TEAMS_API_KEY=key),
    )
    if result.returncode:
        raise AgentError("Pi Durable 執行失敗，請檢查 Node、套件與模型設定。")
    return json.loads(result.stdout)


def merge_page(page, proposed):
    if "previous" not in page:
        return proposed
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as tmp:
        paths = [Path(tmp) / name for name in ("live", "base", "edit")]
        for path, text in zip(paths, (page["content"], page["previous"], proposed)):
            path.write_text(text)
        result = subprocess.run(
            ["git", "merge-file", "-p", *paths],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode:
            raise ConfirmEdit(
                f"原第 {page['page']} 頁（目前第 {page['current_page']} 頁）有重疊修改，請確認後重試。"
            )
        return result.stdout


def target_ids(cmd):
    return {ref["id"] for ref in cmd["page_refs"]}


def independent_queue(slug, active):
    """Only offer the contiguous, disjoint prefix. Other operations and retries remain in place."""
    used = target_ids(active)
    candidates = []
    with state_lock(slug):
        for item in load_state(slug)["commands"]:
            if item["status"] != "queued":
                continue
            if (
                item["kind"] != "agent"
                or item.get("mode") != "edit"
                or not item["page_refs"]
                or item.get("retry")
                or item.get("planned_by")
                or used.intersection(target_ids(item))
                or len(candidates) == 8
            ):
                break
            used.update(target_ids(item))
            candidates.append({"id": item["id"], "text": item["text"][:240]})
    return candidates


def apply_plan(slug, cmd):
    """Persist one bounded permutation. New arrivals and blocked commands keep their places."""
    if not cmd.get("plan"):
        return
    state = load_state(slug)
    items = state["commands"]
    slots = [i for i, item in enumerate(items) if item["status"] == "queued"][: len(cmd["plan"])]
    queued = {items[i]["id"]: items[i] for i in slots}
    if set(queued) != set(cmd["plan"]):
        return
    for i, task_id in zip(slots, cmd["plan"], strict=True):
        items[i] = queued[task_id]
        items[i]["planned_by"] = cmd["id"]
    save_state(slug, state)


def run_agent(work, draft, slug, cmd, parent):
    snapshot = mentions.snapshot(work, draft, cmd, load_manifest(draft), parent)
    snapshot["title"] = read_title(draft)
    system = (HERE / "templates/AGENTS.md").read_text() + "\n" + (draft / "AGENTS.md").read_text()
    context = mentions.describe(snapshot)
    candidates = (
        independent_queue(slug, cmd) if cmd["mode"] == "edit" and not cmd.get("planned_by") else []
    )
    if len(candidates) > 1:
        context += (
            "\n待排程的獨立要求（本輪不要執行）。可用 priority 列出所有命令 ID 的優先順序："
            + json.dumps(candidates, ensure_ascii=False)
        )
    result = request_model(slug, cmd, system, context, snapshot["slides"])
    change = result.get("change")
    if not change or cmd["mode"] == "discuss":
        reply = result.get("reply", "").strip()
        if not reply:
            raise AgentError("Agent 未回覆，沒有修改簡報。")
        return reply, "", []
    plan = change.get("priority", [])
    if len(candidates) > 1 and sorted(plan) == sorted(c["id"] for c in candidates):
        cmd["plan"] = plan
    apply_edits(draft, snapshot["slides"], target_ids(cmd), change)
    reply = change["summary"].strip() or "已處理要求"
    return (
        reply,
        "Agent · " + " ".join(reply.split())[:90],
        ["presentation/slides", "presentation/slides.json", "presentation/index.html"],
    )


def apply_edits(draft, slides, targets, change):
    """Only the host writes files, using IDs from the manifest or generated locally."""
    pages = {p["id"]: p for p in slides}
    allowed = targets or set(pages)
    removed = set(change.get("remove", []))
    if removed - allowed:
        raise AgentError("不可刪除目標範圍以外的頁面")
    if any("previous" in pages[sid] for sid in removed):
        raise ConfirmEdit("準備刪除的頁面在排隊期間已被修改，請確認。")
    folder = draft / "presentation/slides"
    folder.mkdir(exist_ok=True)
    added = {}
    edited = set()
    for edit in change.get("edits", []):
        sid, text = edit["id"], edit["markdown"].strip() + "\n"
        if sid in edited or sid in removed or not text.strip():
            raise AgentError("編輯內容無效或頁面重複")
        edited.add(sid)
        if sid in allowed:
            text = merge_page(pages[sid], text)
        elif sid not in pages and re.fullmatch(r"new-[a-z0-9-]{1,50}", sid):
            added[sid] = "s-" + uuid.uuid4().hex[:16]
        else:
            raise AgentError("不可編輯目標範圍以外的頁面")
        if len(text) > 30000:
            raise AgentError("頁面超過 30000 字")
        (folder / f"{added.get(sid, sid)}.md").write_text(text)
    expected = [sid for sid in pages if sid not in removed] + list(added)
    order = change.get("order", expected)
    if not order or sorted(order) != sorted(expected):
        raise AgentError("頁面順序不完整，未套用變更")
    fixed = set(pages) - allowed
    if [i for i in order if i in fixed] != [i for i in pages if i in fixed]:
        raise AgentError("不可重新排列範圍外的頁面")
    for sid in removed:
        (folder / f"{sid}.md").unlink()
    if order != list(pages):
        write_order(draft, [added.get(sid, sid) for sid in order])


# ---------------------------------------------------------------- command execution


def write_order(work, order):
    (work / "presentation/slides.json").write_text(
        json.dumps({"slides": [{"id": sid} for sid in order]}, indent=2) + "\n"
    )
    render_index(work)


def conflicts(work, cmd):
    base, kind = cmd["base_revision"], cmd["kind"]
    if not history.valid_base(work, base):
        return "找不到原版本，請重新確認。"
    if kind in ("rename", "rules"):
        path = "project.json" if kind == "rename" else "AGENTS.md"
        if history.changed(work, base, path):
            return "專案設定已有變更，請比對最新版。"
    if kind == "agent" and cmd["page_refs"]:
        ids = set(load_manifest(work))
        missing = [f"#{ref['page']}" for ref in cmd["page_refs"] if ref["id"] not in ids]
        if missing:
            return "目標頁面已刪除：" + "、".join(missing) + "。請取消並重新指定。"


def apply_command(work, draft, slug, cmd, parent):
    kind = cmd["kind"]
    if kind == "agent":
        return run_agent(work, draft, slug, cmd, parent)
    elif kind == "rename":
        title = cmd["content"]
        project = draft / "project.json"
        data = json.loads(project.read_text())
        if data["title"] == title:
            return "標題未變更", "變更簡報標題", ["project.json"]
        data["title"] = title
        project.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        render_index(draft)
        summary = f"變更簡報標題 · {title}"
        paths = [
            "project.json",
            "presentation/index.html",
        ]
    elif kind == "rules":
        (draft / "AGENTS.md").write_text(cmd["content"])
        summary = "更新專案規則"
        paths = ["AGENTS.md"]
    elif kind == "upload":
        folder = draft / "references" / cmd["category"]
        folder.mkdir(parents=True, exist_ok=True)
        name = Path(cmd["filename"])
        dest = folder / name
        n = 1
        while dest.exists():
            dest = folder / f"{name.stem}-{n}{name.suffix}"
            n += 1
        shutil.copyfile(STATE_DIR / "uploads" / cmd["id"], dest)
        return (
            dest.relative_to(draft).as_posix(),
            f"上傳參考資料 · {dest.name}",
            ["references"],
        )
    else:
        raise ValueError("不支援的命令")
    return summary, summary, paths


def execute_command(slug, cmd):
    work = workspace(slug)
    history.require_clean(work)
    with history.checkout(work, STATE_DIR) as (draft, env, parent):
        if reason := conflicts(work, cmd):
            raise ConfirmEdit(reason)
        reply, summary, allowed = apply_command(work, draft, slug, cmd, parent)
        with state_lock(slug):
            sha = history.publish(work, draft, env, parent, cmd, summary, allowed) if allowed else None
            update_command(
                slug, cmd["id"], status="done", reply=reply, commit_sha=sha, finished_at=time.time()
            )
            try:
                apply_plan(slug, cmd)
            except Exception:
                logger.exception("Could not reorder pending commands after %s", cmd["id"])


_workers: dict[str, threading.Thread] = {}


def worker(slug):
    while True:
        with state_lock(slug):
            state = load_state(slug)
            cmd = next((c for c in state["commands"] if c["status"] == "queued"), None)
            if not cmd:
                _workers.pop(slug, None)
                return
            cmd["status"] = "running"
            save_state(slug, state)
        try:
            execute_command(slug, cmd)
        except ConfirmEdit as exc:
            update_command(slug, cmd["id"], status="needs_confirmation", reply=str(exc))
        except Exception as exc:
            logger.exception("Command %s failed", cmd["id"])
            update_command(
                slug,
                cmd["id"],
                status="failed",
                reply=str(exc)[:1000],
                finished_at=time.time(),
            )
        finally:
            if cmd["kind"] == "upload":
                (STATE_DIR / "uploads" / cmd["id"]).unlink(missing_ok=True)


def start_worker(slug):
    with state_lock(slug):
        if slug not in _workers or not _workers[slug].is_alive():
            thread = threading.Thread(target=worker, args=(slug,), daemon=True, name=f"worker-{slug}")
            _workers[slug] = thread
            thread.start()


def recover(slug):
    """A commit may already have landed before the final state file was written."""
    work = workspace(slug)
    with state_lock(slug):
        state = load_state(slug)
        for cmd in state["commands"]:
            if cmd["status"] != "running":
                continue
            trailer = git(
                work, "log", "-1", "--format=%(trailers:key=Command-Id,valueonly)"
            ).stdout.strip()
            if trailer == cmd["id"]:
                cmd.update(
                    status="done",
                    commit_sha=revision(work),
                    reply="已從 Git 復原",
                    finished_at=time.time(),
                )
            elif cmd["kind"] == "agent":
                cmd.update(
                    status="needs_confirmation",
                    reply="服務中斷，請確認是否再次執行指令。",
                )
            else:
                cmd["status"] = "queued"
            save_state(slug, state)
        if any(c["status"] == "queued" for c in state["commands"]):
            start_worker(slug)


@asynccontextmanager
async def lifespan(app: FastAPI):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for path in STATE_DIR.glob("*.json"):
        if SLUG.fullmatch(path.stem) and (ROOT / path.stem / "project.json").is_file():
            recover(path.stem)
    yield
    for thread in list(_workers.values()):
        await asyncio.to_thread(thread.join)


app = FastAPI(title="Reveal.js Teams", version="0.1.0", lifespan=lifespan)


# ---------------------------------------------------------------- models


class ProjectCreate(BaseModel):
    slug: str = Field(min_length=1, max_length=63)
    title: str = Field(min_length=1, max_length=150)
    creator: str = Field(min_length=1, max_length=60)


class Author(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    anon_id: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9_-]*$")

    @field_validator("name")
    @classmethod
    def clean_name(cls, v):
        if not v.strip() or re.search(r"[<>\x00-\x1f]", v):
            raise ValueError("請填寫有效的顯示名稱")
        return v.strip()


class CommandCreate(BaseModel, extra="forbid"):
    id: str = Field(default="", max_length=64, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9_-]*)?$")
    text: str = Field(min_length=1, max_length=10000)
    mode: Literal["edit", "discuss"] = "edit"
    base_revision: str = Field(min_length=1)
    author: Author


# ---------------------------------------------------------------- projects


def project_summary(slug: str, work: Path) -> dict:
    with state_lock(slug):
        data = json.loads((work / "project.json").read_text())
        return {
            **data,
            "slide_count": len(load_manifest(work)),
            "revision": revision(work),
        }


@app.get("/api/projects")
def list_projects():
    items = []
    for folder in sorted(ROOT.glob("*")):
        if (
            SLUG.fullmatch(folder.name)
            and not folder.is_symlink()
            and (folder / "project.json").is_file()
            and not (folder / "project.json").is_symlink()
        ):
            items.append(project_summary(folder.name, folder))
    return items


@app.post("/api/projects", status_code=201)
def create_project(project: ProjectCreate):
    slug, title = project.slug.strip(), project.title.strip()
    if (
        not SLUG.fullmatch(slug)
        or not title
        or "\n" in title
        or "\r" in title
        or not project.creator.strip()
    ):
        raise HTTPException(422, "請確認標題與 slug（小寫英數以單一連字號分段）")
    project.title, project.slug = title, slug
    try:
        project.creator = Author(name=project.creator).name
    except ValueError:
        raise HTTPException(422, "請確認顯示名稱")
    ROOT.mkdir(parents=True, exist_ok=True)
    target = ROOT / slug
    if target.exists() or target.is_symlink():
        raise HTTPException(409, "網址代稱已使用")
    if not (VENDOR / "dist/reveal.js").is_file():
        raise HTTPException(503, "請先安裝 Reveal.js")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        work = Path(tmp) / "workspace"
        deck = work / "presentation"
        shutil.copytree(VENDOR, deck / "vendor/reveal")
        (work / "AGENTS.md").touch()
        (work / "project.json").write_text(project.model_dump_json(indent=2))
        write_order(work, [])
        (work / ".gitignore").write_text(".DS_Store\n*.tmp\n")
        git(work, "init", "-q", "-b", "main")
        git(work, "add", ".")
        git(
            work,
            "commit",
            "--author",
            f"{project.creator} <team@teams.local>",
            "-qm",
            f"建立簡報 {slug}",
        )
        try:
            work.rename(target)
        except OSError:
            if target.exists():
                raise HTTPException(409, "網址代稱已使用")
            raise
    return project_summary(slug, target)


class TitleUpdate(BaseModel):
    base_revision: str = ""
    title: str = Field(min_length=1, max_length=150)
    author: Author


@app.delete("/api/projects/{slug}")
def delete_project(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        if any(
            c["status"] in ("queued", "running", "needs_confirmation")
            for c in load_state(slug)["commands"]
        ):
            raise HTTPException(409, "仍有命令在處理或待確認")
        shutil.rmtree(work)
        session = STATE_DIR / "pi-sessions" / slug
        if session.exists():
            shutil.rmtree(session)
        state_file(slug).unlink(missing_ok=True)
    return {"slug": slug, "deleted": True}


@app.get("/api/projects/{slug}/history")
def list_history(slug: str):
    return history.history(workspace(slug))


@app.get("/api/projects/{slug}/history/{sha}")
def show_change(slug: str, sha: str):
    work = workspace(slug)
    if not history.valid_base(work, sha):
        raise HTTPException(404, "找不到指定版本")
    return {"sha": sha, "diff": history.diff(work, sha)}


class ReferencePreview(BaseModel):
    text: str = Field(max_length=10000)
    base_revision: str


@app.post("/api/projects/{slug}/resolve")
def preview_refs(slug: str, req: ReferencePreview):
    work = workspace(slug)
    if not history.valid_base(work, req.base_revision):
        raise HTTPException(409, "找不到原版本，請重新載入")
    order = mentions.manifest(work, req.base_revision)
    return {"pages": mentions.resolve(order, req.text)}


@app.get("/api/projects/{slug}/state")
def project_state(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        state = load_state(slug)
        return {
            "commands": state["commands"],
            "seq": state["seq"],
            "revision": revision(work),
            "title": read_title(work),
            "deck_revision": revision(work, "HEAD:presentation"),
            "slides": [{"id": sid, "content": slide_content(work, sid)} for sid in load_manifest(work)],
        }


def queue(slug, kind, author, base_revision="", **fields):
    with state_lock(slug):
        work = workspace(slug)
        state = load_state(slug)
        cmd_id = fields.pop("id", "") or uuid.uuid4().hex
        base = base_revision or revision(work)
        if not history.valid_base(work, base):
            raise HTTPException(409, "找不到原版本，請重新載入")
        if kind == "agent":
            fields["page_refs"] = mentions.resolve(mentions.manifest(work, base), fields["text"])
        cmd = {
            "id": cmd_id,
            "kind": kind,
            "base_revision": base,
            "author": author.model_dump(),
            "status": "queued",
            "reply": "",
            "commit_sha": None,
            "created_at": time.time(),
            **fields,
        }
        state["commands"].append(cmd)
        save_state(slug, state)
        start_worker(slug)
        return cmd


@app.post("/api/projects/{slug}/commands", status_code=202)
def enqueue_command(slug: str, req: CommandCreate):
    with state_lock(slug):
        if req.id:
            workspace(slug)
            for existing in load_state(slug)["commands"]:
                if existing["id"] == req.id:
                    if existing.get("request_hash") != _sha(req.model_dump_json()):
                        raise HTTPException(409, "命令 ID 已被其他操作使用")
                    return JSONResponse(existing)
        if not req.text.strip():
            raise HTTPException(422, "請輸入指令")
        return queue(
            slug,
            "agent",
            req.author,
            req.base_revision,
            id=req.id,
            request_hash=_sha(req.model_dump_json()),
            text=req.text,
            mode=req.mode,
        )


@app.get("/api/projects/{slug}/commands/{cmd_id}")
def get_command(slug: str, cmd_id: str):
    workspace(slug)
    for cmd in load_state(slug)["commands"]:
        if cmd["id"] == cmd_id:
            return cmd
    raise HTTPException(404)


class Confirm(BaseModel):
    decision: Literal["retry", "cancel"]
    anon_id: str
    base_revision: str = ""


@app.post("/api/projects/{slug}/commands/{cmd_id}/confirm")
def confirm_command(slug: str, cmd_id: str, req: Confirm):
    with state_lock(slug):
        work = workspace(slug)
        state = load_state(slug)
        cmd = next((c for c in state["commands"] if c["id"] == cmd_id), None)
        if not cmd:
            raise HTTPException(404)
        if req.anon_id != cmd["author"]["anon_id"]:
            raise HTTPException(403, "請由提交者確認")
        if cmd["status"] != "needs_confirmation":
            raise HTTPException(409, "此命令已處理")
        if req.decision == "retry":
            if req.base_revision != revision(work):
                raise HTTPException(409, "已有更新，請先比對最新版")
            if cmd["kind"] == "agent" and target_ids(cmd) - set(load_manifest(work)):
                raise HTTPException(409, "目標已刪除，請取消並重新選取")
            cmd.update(
                status="queued",
                reply="",
                base_revision=req.base_revision,
                retry=cmd.get("retry", 0) + 1,
            )
            state["commands"].remove(cmd)
            state["commands"].append(cmd)
        else:
            cmd.update(status="cancelled", finished_at=time.time())
        save_state(slug, state)
        if req.decision == "retry":
            start_worker(slug)
        return cmd


@app.get("/api/projects/{slug}/events")
async def events(slug: str, request: Request, since: int = 0):
    workspace(slug)
    resumed = request.headers.get("last-event-id", "")
    last = max(since, int(resumed)) if resumed.isdecimal() else since

    async def stream():
        nonlocal last
        while True:
            seq = (await asyncio.to_thread(load_state, slug))["seq"]
            if seq > last:
                last = seq
                yield f"id: {seq}\ndata: {seq}\n\n"
            yield ": ping\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={**NO_STORE, "Cache-Control": "no-cache", "Connection": "keep-alive"},
    )


# ---------------------------------------------------------------- references & rules


@app.get("/api/projects/{slug}/references")
def list_references(slug: str):
    work = workspace(slug)
    items = []
    for p in sorted(safe_parts(work, ["references"]).rglob("*")):
        if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
            items.append({"path": p.relative_to(work).as_posix(), "size": p.stat().st_size})
    return items


def wait_for_write(slug, cmd):
    # Keep the synchronous API for small updates, without holding the writer lock.
    while True:
        result = get_command(slug, cmd["id"])
        if result["status"] == "done":
            return result
        if result["status"] not in ("running", "queued"):
            raise HTTPException(409, result["reply"] or "操作已取消")
        time.sleep(0.1)


@app.patch("/api/projects/{slug}")
def rename_project(slug: str, update: TitleUpdate):
    title = update.title.strip()
    if not title or "\n" in title or "\r" in title:
        raise HTTPException(422, "請輸入單行標題")
    wait_for_write(slug, queue(slug, "rename", update.author, update.base_revision, content=title))
    return project_summary(slug, workspace(slug))


@app.post("/api/projects/{slug}/references/upload", status_code=201)
def upload_reference(
    slug: str,
    category: str = Form(...),
    author: str = Form(...),
    anon_id: str = Form(""),
    file: UploadFile = File(...),  # noqa: B008
):
    workspace(slug)
    name = file.filename or ""
    if (
        category not in REF_CATEGORIES
        or not name
        or name.startswith(".")
        or re.search(r"[/\\\x00-\x1f]", name)
    ):
        raise HTTPException(422, "分類或檔名不正確")
    try:
        user = Author(name=author, anon_id=anon_id)
    except ValueError:
        raise HTTPException(422, "請確認提交者資訊")
    token = uuid.uuid4().hex
    path = STATE_DIR / "uploads" / token
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as out:
            shutil.copyfileobj(file.file, out)
        cmd = queue(slug, "upload", user, id=token, filename=name, category=category)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"path": wait_for_write(slug, cmd)["reply"]}


@app.get("/api/projects/{slug}/agents")
def get_rules(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        return {
            "custom": (work / "AGENTS.md").read_text(),
            "revision": revision(work),
        }


class RulesUpdate(BaseModel):
    custom: str = Field(max_length=10000)
    author: Author
    base_revision: str = ""


@app.put("/api/projects/{slug}/agents")
def update_rules(slug: str, req: RulesUpdate):
    wait_for_write(
        slug,
        queue(slug, "rules", req.author, req.base_revision, content=req.custom.strip()),
    )
    return get_rules(slug)


# ---------------------------------------------------------------- playback & download


@app.get("/api/projects/{slug}/download")
def download(slug: str):
    with state_lock(slug):
        return build_zip(slug)


def build_zip(slug):
    root = deck_file(slug, "index.html").parent
    with tempfile.NamedTemporaryFile(delete=False) as tmp:
        archive = Path(tmp.name)
    try:
        with ZipFile(archive, "w", ZIP_DEFLATED) as out:
            for item in sorted(root.rglob("*")):
                if item.is_symlink():
                    raise HTTPException(409, "請移除簡報中的符號連結")
                if item.is_file() and not any(
                    part.startswith(".") for part in item.relative_to(root).parts
                ):
                    out.write(
                        deck_file(slug, item.relative_to(root).as_posix()),
                        slug + "/" + item.relative_to(root).as_posix(),
                    )
        return FileResponse(
            archive,
            filename=slug + ".zip",
            headers=NO_STORE,
            background=BackgroundTask(archive.unlink),
        )
    except Exception:
        archive.unlink(missing_ok=True)
        raise


@app.get("/assets/{name}")
def asset(name: str):
    # 僅服務 templates/assets/ 下的單層檔名。
    if not re.fullmatch(r"[a-z0-9_-]+\.(css|js|woff2?|ttf|svg)", name):
        raise HTTPException(404)
    path = HERE / "templates" / "assets" / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers=NO_STORE)


@app.get("/")
@app.get("/p/{slug}/edit")
def editor(slug: str = ""):
    if slug:
        workspace(slug)
    return FileResponse(HERE / "templates/home.html", headers=NO_STORE)


@app.get("/p/{slug}/")
def play_root(slug: str):
    return FileResponse(deck_file(slug, "index.html"), headers=NO_STORE)


@app.get("/p/{slug}/{name:path}")
def play(slug: str, name: str):
    return FileResponse(deck_file(slug, name), headers=NO_STORE)
