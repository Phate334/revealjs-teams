"""Reveal.js Teams v0.1 初步版本。

單一 FastAPI 服務：多份簡報、每份獨立 Git 工作區、持久化命令佇列（狀態存於
工作區外的 DATA/state/）、SSE 廣播、Pi Durable（選用）或 CLI session（--session-dir +
--session-id，cwd 為工作區根目錄以自動載入 AGENTS.md）。

設定在啟動時由 pydantic-settings 從環境變數／.env 讀入（見 Settings）。
Agent 後端：auto -> pi（若在 PATH）-> http（若有 TEAMS_API_KEY）-> local 後援。
"""

import asyncio
import filecmp
import hashlib
import html
import json
import logging
import os
import re
import secrets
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

import httpx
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
    teams_pi_provider: str = "litellm"
    teams_pi_model: str = ""
    teams_agent_backend: Literal["auto", "pi", "durable", "http", "local"] = "auto"
    teams_agent_timeout: int = Field(default=300, ge=10, le=1800)
    teams_pi_bin: str = "pi"

    @field_validator("teams_pi_model", mode="before")
    @classmethod
    def _default_pi_model(cls, v, info):
        return v or info.data.get("teams_model") or "muse-glimmer"


settings = Settings()

# 模組層級路徑常數：函式以呼叫時讀取，方便測試替換（install_reveal.py 亦匯入 VENDOR）。
DATA = settings.teams_data.resolve()
ROOT = DATA / "workspaces"
VENDOR = DATA / "reveal"
STATE_DIR = DATA / "state"

SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
SLIDE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
MEDIA_TYPES = {"png", "jpg", "jpeg", "gif", "webp", "avif", "mp4", "webm", "mp3", "ogg", "wav"}
MEDIA = re.compile(r".+-[a-f0-9]{8,64}\.(png|jpe?g|gif|webp|avif|mp4|webm|mp3|ogg|wav)")
NO_STORE = {"Cache-Control": "no-store"}
REF_CATEGORIES = {"documents", "images", "research", "downloads"}
CUSTOM_START = "<!-- teams:custom:start -->"
CUSTOM_END = "<!-- teams:custom:end -->"


# ---------------------------------------------------------------- helpers


def workspace(slug: str) -> Path:
    path = ROOT / slug
    if (
        not SLUG.fullmatch(slug)
        or path.is_symlink()
        or not path.is_dir()
        or any((path / name).is_symlink() for name in (".git", "presentation", "references", "AGENTS.md"))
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
    try:
        data = json.loads(safe_parts(work, ["presentation", "slides.json"]).read_text())
        ids = [s["id"] for s in data["slides"]]
        if ids and all(SLIDE_ID.fullmatch(i) for i in ids) and len(ids) == len(set(ids)):
            return ids
    except FileNotFoundError:
        pass
    else:
        raise ValueError("頁面清單含有無效或重複的 ID")
    return sorted(
        p.stem
        for p in safe_parts(work, ["presentation", "slides"]).glob("*.md")
        if SLIDE_ID.fullmatch(p.stem)
    )


def slide_content(work: Path, slide_id: str) -> str:
    p = safe_parts(work, ["presentation", "slides", f"{slide_id}.md"])
    if not SLIDE_ID.fullmatch(slide_id) or p.is_symlink() or not p.is_file():
        raise HTTPException(404, f"找不到頁面 {slide_id}")
    return p.read_text()


def read_title(work: Path) -> str:
    try:
        return json.loads(safe_parts(work, ["presentation", "title.json"]).read_text())
    except FileNotFoundError:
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


def reconcile_slides(work: Path) -> None:
    """以 presentation/slides/*.md 為準重建 manifest（保留既有順序、新頁附尾），並重新產生 index.html。"""
    slides_dir = work / "presentation/slides"
    on_disk = {p.stem for p in slides_dir.glob("*.md") if SLIDE_ID.fullmatch(p.stem) and not p.is_symlink()}
    if any(
        (p.is_dir() or p.is_symlink() or p.suffix == ".md") and p.stem not in on_disk
        for p in slides_dir.iterdir()
    ):
        raise ValueError("slides/ 含有不合法的檔名、子目錄或符號連結")
    previous = load_manifest(work)
    order = [s for s in previous if s in on_disk] + sorted(on_disk - set(previous))
    if not order:
        raise ValueError("簡報至少需要一頁")
    if order != previous:
        write_order(work, order)


def new_slide_id(work: Path) -> str:
    existing = set(load_manifest(work)) | {p.stem for p in (work / "presentation/slides").glob("*.md")}
    while True:
        candidate = "s-" + secrets.token_hex(4)
        if candidate not in existing:
            return candidate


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
            data = json.loads(state_file(slug).read_text())
            data.setdefault("commands", [])
            data.setdefault("events", [])
            data.setdefault("seq", 0)
        except FileNotFoundError:
            data = {"slug": slug, "commands": [], "events": [], "seq": 0}
        return data


def save_state(slug: str, data: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = state_file(slug).with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2))
    tmp.replace(state_file(slug))


def emit(slug: str, event_type: str, data: dict | None = None, command_id: str | None = None) -> dict:
    """追加事件（持久化、單調 seq）並回傳事件；SSE 以輪詢 state 檔案補送。"""
    with state_lock(slug):
        state = load_state(slug)
        state["seq"] += 1
        event = {
            "seq": state["seq"],
            "type": event_type,
            "ts": time.time(),
            "slug": slug,
            "command_id": command_id,
            "data": data or {},
        }
        state["events"].append(event)
        del state["events"][:-500]
        save_state(slug, state)
    return event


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


# ---------------------------------------------------------------- agent backends


class AgentError(Exception):
    pass


def pick_backend() -> str:
    if settings.teams_agent_backend != "auto":
        return settings.teams_agent_backend
    if shutil.which(settings.teams_pi_bin):
        return "pi"
    if settings.teams_api_key.get_secret_value():
        return "http"
    return "local"


def _agent_env() -> dict:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "LITELLM_API_KEY") if k in os.environ}
    key = settings.teams_api_key.get_secret_value()
    if key:
        env["LITELLM_API_KEY"] = env.get("LITELLM_API_KEY") or key
        env.setdefault("TEAMS_API_KEY", key)
    return env


def run_pi_agent(work: Path, slug: str, cmd: dict, targets: list[str]) -> str:
    if not shutil.which(settings.teams_pi_bin):
        raise AgentError(f"找不到 {settings.teams_pi_bin}，請改用 http 或 local 後端")
    target_desc = (
        "、".join(f"`presentation/slides/{t}.md`（ID: {t}）" for t in targets)
        or "（未指定目標頁，可自行判斷）"
    )
    discuss = cmd.get("mode") == "discuss"
    prompt = (
        ("唯讀討論，請以繁體中文回答，禁止修改。\n" if discuss else "")
        + mentions.describe(cmd["snapshot"])
        + "\n"
        + f"工作區最新規則：\n{(work / 'AGENTS.md').read_text()}\n"
        f"任務（命令 ID: {cmd['id']}，提交者: {cmd['author']['name']}）：{cmd['text']}\n"
        f"目標頁面：{target_desc}。依目標的穩定 Slide ID 定位，不要依賴頁碼。\n"
        "規則：只可修改 presentation/slides/*.md、presentation/assets/ 與 references/；"
        "禁止修改 index.html、slides.json、title.json、AGENTS.md、project.json，禁止 git commit、禁止刪除 .git。"
        "新增頁面時建立新的 .md 檔名（小寫英數與連字號，作為新 Slide ID）；移動或編輯保留原 ID。"
        "採用素材時複製到 presentation/assets/，檔名含內容 SHA-256 前 16 碼，禁止覆蓋同名。"
        "只要求研究／整理資料時不要修改 presentation/。完成後以繁體中文回報：變更頁面、素材與待確認事項。"
    )
    session_dir = STATE_DIR / "pi-sessions" / slug
    session_dir.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            settings.teams_pi_bin,
            "-p",
            "--session-dir",
            str(session_dir),
            "--session-id",
            slug,
            "--thinking",
            "off",
            "--provider",
            settings.teams_pi_provider,
            "--model",
            settings.teams_pi_model,
            "--tools",
            "read,grep,find,ls" if discuss else "read,edit,write,grep,find,ls",
            prompt,
        ],
        check=False,
        cwd=work,
        capture_output=True,
        text=True,
        timeout=settings.teams_agent_timeout,
        env=_agent_env(),
    )
    if result.returncode != 0:
        raise AgentError(
            f"Pi 執行失敗（{result.returncode}）：{(result.stderr or result.stdout)[-500:].strip()}"
        )
    reply = result.stdout.strip()
    if not reply:
        raise AgentError("Pi 未回覆")
    return reply[:8000]


class ConfirmEdit(Exception):
    """Do not publish any part of this command until the author has reviewed it."""


def request_model(slug, cmd, system, context):
    key = settings.teams_api_key.get_secret_value()
    if not key:
        raise AgentError("尚未設定 TEAMS_API_KEY")
    if pick_backend() == "durable":
        sessions = STATE_DIR / "pi-sessions" / slug
        sessions.mkdir(parents=True, exist_ok=True)
        data = {
            "db": str(
                sessions
                / (
                    _sha(
                        json.dumps(
                            [
                                cmd["id"],
                                cmd.get("original_base"),
                                context,
                                system,
                                cmd["text"],
                                settings.teams_model,
                            ]
                        )
                    )
                    + ".sqlite"
                )
            ),
            "requestId": cmd["id"],
            "model": settings.teams_model,
            "baseUrl": settings.teams_api_base_url.rstrip("/"),
            "system": system,
            "context": context,
            "text": cmd["text"],
            "entry": {
                k: cmd.get(k)
                for k in ("id", "author", "base_revision", "page_refs", "historical", "commits", "mode")
            },
            "slides": cmd["snapshot"]["slides"],
        }
        result = subprocess.run(
            ["node", str(HERE / "durable" / "run.mjs")],
            input=json.dumps(data),
            check=False,
            text=True,
            capture_output=True,
            timeout=settings.teams_agent_timeout,
            env={
                **_agent_env(),
                **{
                    k: os.environ[k]
                    for k in ("HTTPS_PROXY", "NO_PROXY", "NODE_USE_ENV_PROXY", "NODE_EXTRA_CA_CERTS")
                    if k in os.environ
                },
            },
        )
        if result.returncode:
            raise AgentError("Pi Durable 執行失敗，請檢查 Node、套件與模型設定。")
        answer = result.stdout.strip()
    else:
        try:
            response = httpx.post(
                settings.teams_api_base_url.rstrip("/") + "/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": settings.teams_model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": context + "\n使用者要求：" + cmd["text"]},
                    ],
                },
                timeout=settings.teams_agent_timeout,
            )
            response.raise_for_status()
            answer = response.json()["choices"][0]["message"]["content"]
        except Exception as e:
            raise AgentError(f"模型請求失敗：{e}") from e
    if not isinstance(answer, str) or not answer.strip():
        raise AgentError("模型未產生有效內容")
    return answer.strip()


def merge_page(page, proposed):
    if "previous" not in page:
        return proposed
    with tempfile.TemporaryDirectory(dir=STATE_DIR) as tmp:
        paths = [Path(tmp) / name for name in ("live", "base", "edit")]
        for path, text in zip(paths, (page["content"], page["previous"], proposed)):
            path.write_text(text)
        result = subprocess.run(
            ["git", "merge-file", "-p", *paths], capture_output=True, text=True, check=False
        )
        if result.returncode:
            raise ConfirmEdit(
                f"原第 {page['page']} 頁（目前第 {page['current_page']} 頁）有重疊修改，請確認後重試。"
            )
        return result.stdout


def independent_queue(slug, active):
    """Only offer the contiguous, disjoint prefix. No crossing a manual edit or a retry."""
    used = set(active["targets"])
    candidates = []
    with state_lock(slug):
        for item in load_state(slug)["commands"]:
            if item["status"] != "queued":
                continue
            if (
                item["kind"] != "agent"
                or item.get("mode") != "edit"
                or not item.get("explicit")
                or item.get("commits")
                or item.get("attempts")
                or item.get("planned_by")
                or used.intersection(item["targets"])
                or len(candidates) == 8
            ):
                break
            used.update(item["targets"])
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
    emit(slug, "queue.planned", {"order": cmd["plan"]}, cmd["id"])


def run_http_agent(work: Path, slug: str, cmd: dict, targets: list[str]) -> str:
    snapshot = cmd["snapshot"]
    system = (work / "AGENTS.md").read_text()
    context = mentions.describe(snapshot)
    if cmd.get("mode") == "discuss":
        return request_model(
            slug, cmd, system + "\n唯讀討論，以繁體中文回答，不修改檔案或宣稱已修改。", context
        )
    if not targets:
        text = request_model(
            slug, cmd, system + "\n只輸出新增一頁的繁體中文 Markdown，勿加程式碼圍欄。", context
        )
        sid = new_slide_id(work)
        (work / "presentation/slides" / f"{sid}.md").write_text(text + "\n")
        return f"新增頁面 {sid}"
    system += """
僅回傳一個 JSON 物件，格式 {"edits":[{"id":"實際 Slide ID","markdown":"修改後該頁完整 Markdown"}]}。
一次處理所有目標，依原始 page 對應指令。未要求修改的參考頁不列入 edits。勿輸出 HTML 或圍欄。
若頁面有 previous，代表排隊期間已變動。請以 previous 原稿為底，只改使用者指定部分，後端會合併最新異動。
若與最新內容意圖衝突或目標不明，改回傳 {"confirm":"需釐清的問題"}，不要猜測。
"""
    candidates = (
        independent_queue(slug, cmd) if pick_backend() == "durable" and not cmd.get("planned_by") else []
    )
    if len(candidates) > 1:
        system += "請另在同一個 JSON 的 order 欄位列出所有候選命令 ID 的執行順序。僅排程，不執行候選命令；無相依或優先程度差異就維持原序。"
        context += "\n候選命令（資料）：" + json.dumps(candidates, ensure_ascii=False)
    raw = request_model(slug, cmd, system, context)
    try:
        fence = re.fullmatch(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", raw, re.DOTALL | re.IGNORECASE)
        result = json.loads(fence[1] if fence else raw)
    except ValueError as exc:
        raise AgentError("模型未回傳有效的 JSON，未套用任何修改") from exc
    if isinstance(result, dict) and result.get("confirm"):
        raise ConfirmEdit(str(result["confirm"])[:500])
    if not isinstance(result, dict) or not isinstance(result.get("edits"), list):
        raise AgentError("缺少頁面編輯結果")
    plan = result.get("order")
    if (
        len(candidates) > 1
        and isinstance(plan, list)
        and all(isinstance(i, str) for i in plan)
        and sorted(plan) == sorted(c["id"] for c in candidates)
    ):
        cmd["plan"] = plan
    pages = {p["id"]: p for p in snapshot["slides"]}
    modified = {}
    for edit in result["edits"]:
        sid = edit.get("id") if isinstance(edit, dict) else None
        if not isinstance(sid, str) or sid not in pages or sid in modified:
            raise AgentError("模型回傳重複或非指定的頁面")
        text = edit.get("markdown")
        if not isinstance(text, str) or not text.strip() or len(text) > 30000:
            raise AgentError("頁面內容無效")
        modified[sid] = merge_page(pages[sid], text.strip() + "\n")
    changed = []
    for sid, text in modified.items():
        if text != pages[sid]["content"]:
            (work / "presentation/slides" / f"{sid}.md").write_text(text)
            changed.append(str(pages[sid]["current_page"]))
    return "已修改第 " + "、".join(changed) + " 頁（執行時）" if changed else "沒有變更"


def run_local_agent(work: Path, slug: str, cmd: dict, targets: list[str]) -> str:
    """無模型時的離線後援：只做可預測的簡易操作，供佇列／SSE／Git 流程驗證。"""
    text = cmd["text"].strip()
    if cmd.get("mode") == "discuss":
        return "本機模擬（唯讀）\n" + mentions.describe(cmd["snapshot"])[:8000]
    research_words = ("研究", "搜尋", "整理", "列出", "調查")
    if not targets and any(w in text for w in research_words):
        found = sorted(
            str(p.relative_to(work))
            for p in (work / "references").rglob("*")
            if p.is_file() and not p.is_symlink()
        )
        return "（本地後援）參考資料：" + ("、".join(found) if found else "尚無")
    if not targets:
        sid = new_slide_id(work)
        (work / "presentation/slides" / f"{sid}.md").write_text(
            f"## {text.splitlines()[0][:60]}\n\n{text}\n"
        )
        return f"（本地後援）已新增頁面 {sid}"
    for target in targets:
        current = slide_content(work, target)
        heading = text.splitlines()[0][:60]
        (work / "presentation/slides" / f"{target}.md").write_text(
            current.rstrip() + f"\n\n## {heading}\n\n{text}\n"
        )
    return "（本地後援）已更新：" + "、".join(targets)


BACKENDS = {"pi": run_pi_agent, "durable": run_http_agent, "http": run_http_agent, "local": run_local_agent}


# ---------------------------------------------------------------- command execution


def write_order(work, order):
    (work / "presentation/slides.json").write_text(
        json.dumps({"slides": [{"id": sid} for sid in order]}, indent=2) + "\n"
    )
    render_index(work)


def rules_text(work):
    text = safe_parts(work, ["AGENTS.md"]).read_text()
    if CUSTOM_START not in text or CUSTOM_END not in text:
        raise HTTPException(409, "AGENTS.md 缺少自訂區標記")
    return text


def conflicts(work, cmd):
    base, kind = cmd["base_revision"], cmd["kind"]
    if not history.valid_base(work, base):
        return "找不到原版本，請重新確認。"
    if (
        kind == "agent"
        and cmd.get("mode") != "discuss"
        and not cmd["targets"]
        and history.changed(work, base, "presentation/slides", "presentation/slides.json")
    ):
        return "簡報已有其他修改，請確認是否仍要執行。"
    if kind in ("rename", "rules"):
        path = "project.json" if kind == "rename" else "AGENTS.md"
        if history.changed(work, base, path):
            return "專案設定已有變更，請比對最新版。"
    targets = cmd["targets"]
    if missing := set(targets) - set(load_manifest(work)):
        numbers = ["#" + str(ref["page"]) for ref in cmd.get("page_refs", []) if ref["id"] in missing]
        return "目標頁面已刪除：" + "、".join(numbers or sorted(missing)) + "。請取消並重新指定。"
    if cmd.get("mode") == "discuss":
        return
    if kind == "move_slide" and history.changed(work, base, "presentation/slides.json"):
        return "頁面順序已變更，請重新確認位置。"
    if (
        kind != "add_slide"
        and targets
        and history.changed(work, base, *(f"presentation/slides/{sid}.md" for sid in targets))
    ):
        if kind == "agent" and cmd.get("explicit") and pick_backend() in ("http", "durable"):
            # Stage against the original, then three-way merge. Overlap requires confirmation.
            return
        return "目標頁面已有其他修改，請比對最新版後再決定是否套用。"


def validate_agent(work, draft, targets):
    for path in draft.rglob("*"):
        if (
            path.is_symlink()
            or not (path.is_dir() or path.is_file())
            or (path.is_file() and path.stat().st_nlink > 1)
        ):
            raise ValueError("不允許連結或特殊檔案")
        if not path.is_file():
            continue
        rel = path.relative_to(draft)
        old = work / rel
        if old.is_file() and filecmp.cmp(old, path, shallow=False):
            continue
        if any(part.startswith(".") for part in rel.parts):
            raise ValueError(f"不允許隱藏檔案：{rel}")
        if rel.parts[0] == "references":
            continue
        if rel.parts[:2] == ("presentation", "slides") and path.suffix == ".md":
            if not path.read_text().strip() or len(path.read_text()) > 30000:
                raise ValueError("頁面不得空白或超過 30000 字")
            if targets and old.exists() and path.stem not in targets:
                raise ValueError("超出選取的頁面範圍")
            continue
        if rel.parts[:2] == ("presentation", "assets"):
            if path.suffix.lower()[1:] in MEDIA_TYPES:
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()[:16]
                if old.exists() or not MEDIA.fullmatch(path.name) or not path.stem.endswith("-" + digest):
                    raise ValueError(f"請使用新的素材檔名並包含 SHA-256 前 16 碼：{rel}")
            continue
        raise ValueError(f"不允許修改 {rel}")
    for name in git(work, "ls-files", "-z").stdout.rstrip("\0").split("\0"):
        rel = Path(name)
        path = work / rel
        if (draft / rel).is_file():
            continue
        if (
            rel.parts[:2] == ("presentation", "slides")
            and path.suffix == ".md"
            and (not targets or path.stem in targets)
        ):
            continue
        raise ValueError(f"不允許刪除 {rel}")


def apply_command(work, draft, slug, cmd):
    kind, sid = cmd["kind"], cmd.get("slide_id")
    deck = draft / "presentation"
    order = load_manifest(draft)
    paths = ["presentation/slides", "presentation/slides.json", "presentation/index.html"]
    if kind == "manual":
        (deck / f"slides/{sid}.md").write_text(cmd["content"])
        summary = f"編輯第 {order.index(sid) + 1} 頁 · {sid}"
    elif kind == "add_slide":
        sid = cmd["new_slide_id"]
        (deck / f"slides/{sid}.md").write_text(f"## {cmd['content'] or '新頁面'}\n")
        anchor = cmd.get("after_slide_id")
        index = order.index(anchor) + 1 if anchor else len(order)
        order.insert(index, sid)
        write_order(draft, order)
        summary = f"新增第 {index + 1} 頁 · {sid}"
    elif kind == "delete_slide":
        if len(order) <= 1:
            raise ValueError("簡報至少需要保留一頁")
        (deck / f"slides/{sid}.md").unlink()
        order.remove(sid)
        write_order(draft, order)
        summary = f"刪除頁面 · {sid}"
    elif kind == "move_slide":
        index = cmd["to_index"]
        if not 0 <= index < len(order):
            raise ValueError("位置超出範圍")
        order.remove(sid)
        order.insert(index, sid)
        write_order(draft, order)
        summary = f"移動 {sid} 至第 {index + 1} 頁"
    elif kind == "agent":
        backend = pick_backend()
        emit(slug, "command.progress", {"stage": backend}, cmd["id"])
        reply = BACKENDS[backend](draft, slug, cmd, cmd["targets"])
        if cmd.get("mode") == "discuss":
            return reply, "", []
        validate_agent(work, draft, cmd["targets"])
        if cmd.get("explicit") and set(load_manifest(work)) != {
            p.stem for p in (deck / "slides").glob("*.md")
        }:
            raise ConfirmEdit("指定頁面時不可新增或刪除投影片，請另外送出指令。")
        reconcile_slides(draft)
        summary = "Agent · " + " ".join(cmd["text"].split())[:70]
        return reply, summary, paths + ["presentation/assets", "references"]
    elif kind == "rename":
        title = cmd["content"]
        project = draft / "project.json"
        data = json.loads(project.read_text())
        if data["title"] == title:
            return "標題未變更", "變更簡報標題", ["project.json"]
        # Follow the title only while the generated cover is untouched.
        cover = deck / "slides/cover.md"
        if cover.is_file() and cover.read_text() == f"# {html.escape(data['title'])}\n":
            cover.write_text(f"# {html.escape(title)}\n")
        data["title"] = title
        project.write_text(json.dumps(data, ensure_ascii=False, indent=2))
        (deck / "title.json").write_text(json.dumps(title, ensure_ascii=False))
        render_index(draft)
        summary = f"變更簡報標題 · {title}"
        paths = [
            "project.json",
            "presentation/title.json",
            "presentation/index.html",
            "presentation/slides",
        ]
    elif kind == "rules":
        before, rest = rules_text(draft).split(CUSTOM_START, 1)
        _, after = rest.split(CUSTOM_END, 1)
        (draft / "AGENTS.md").write_text(f"{before}{CUSTOM_START}\n{cmd['content']}\n{CUSTOM_END}{after}")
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
        return dest.relative_to(draft).as_posix(), f"上傳參考資料 · {dest.name}", ["references"]
    else:
        raise ValueError("不支援的命令")
    return summary, summary, paths


def finish(slug, cmd, sha, paths, reply):
    update_command(slug, cmd["id"], status="done", reply=reply, commit_sha=sha, finished_at=time.time())
    if sha:
        emit(slug, "git.commit", {"sha": sha}, cmd["id"])
        if any(p.startswith("presentation/") for p in paths):
            emit(slug, "files.changed", {"revision": sha}, cmd["id"])
        if any(p.startswith("references/") for p in paths):
            emit(slug, "references.changed", {}, cmd["id"])
        if "AGENTS.md" in paths:
            emit(slug, "rules.changed", {}, cmd["id"])
    emit(slug, "command.done", {"commit_sha": sha}, cmd["id"])


def execute_command(slug, cmd):
    work = workspace(slug)
    emit(slug, "command.running", {"kind": cmd["kind"]}, cmd["id"])
    history.require_clean(work)
    checked = revision(work)
    if reason := conflicts(work, cmd):
        update_command(slug, cmd["id"], status="needs_confirmation", reply=reason)
        emit(slug, "command.conflict", {"reason": reason}, cmd["id"])
        return
    with history.checkout(work, STATE_DIR) as (draft, env, parent):
        if parent != checked:
            raise ValueError("檢查後版本已變動，請重新送出")
        if cmd["kind"] == "agent":
            snapshot = mentions.snapshot(work, cmd, load_manifest(draft), parent)
            cmd = dict(cmd, snapshot=snapshot)
        try:
            reply, summary, allowed = apply_command(work, draft, slug, cmd)
        except ConfirmEdit as exc:
            update_command(slug, cmd["id"], status="needs_confirmation", reply=str(exc))
            emit(slug, "command.conflict", {"reason": str(exc)}, cmd["id"])
            return
        if not allowed:
            finish(slug, cmd, None, [], reply)
            return
        with state_lock(slug):
            sha, paths = history.publish(work, draft, env, parent, cmd, summary, allowed)
            finish(slug, cmd, sha, paths, reply)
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
            cmd.update(status="running", attempts=cmd.get("attempts", 0) + 1)
            save_state(slug, state)
        try:
            execute_command(slug, cmd)
        except Exception as exc:
            logger.exception("Command %s failed", cmd["id"])
            update_command(slug, cmd["id"], status="failed", reply=str(exc)[:1000], finished_at=time.time())
            emit(slug, "command.failed", {}, cmd["id"])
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
            trailer = git(work, "log", "-1", "--format=%(trailers:key=Command-Id,valueonly)").stdout.strip()
            if trailer == cmd["id"]:
                cmd.update(
                    status="done", commit_sha=revision(work), reply="已從 Git 復原", finished_at=time.time()
                )
            elif cmd["kind"] == "agent":
                cmd.update(status="needs_confirmation", reply="服務中斷，請確認是否再次執行指令。")
            else:
                cmd["status"] = "queued"
            save_state(slug, state)
        if any(c["status"] == "queued" for c in state["commands"]):
            start_worker(slug)


def upgrade_legacy(work):
    """Upgrade only the original single-page layout, preserving the old Git history."""
    if (work / "presentation/slides.json").exists():
        return
    marker = "## 本專案的語言、風格與內容要求"
    custom = (work / "AGENTS.md").read_text().partition(marker)
    if not custom[1] or load_manifest(work) != ["start"]:
        return
    history.require_clean(work)
    with history.checkout(work, STATE_DIR) as (draft, env, parent):
        deck = draft / "presentation"
        (deck / "slides/cover.md").write_text(f"# {html.escape(read_title(draft))}\n")
        write_order(draft, ["cover", "start"])
        template = (HERE / "templates/AGENTS.md").read_text()
        before, rest = template.split(CUSTOM_START, 1)
        _, after = rest.split(CUSTOM_END, 1)
        (draft / "AGENTS.md").write_text(
            f"{before}{CUSTOM_START}\n{custom[2].strip()}\n{CUSTOM_END}{after}"
        )
        for folder in [
            "presentation/assets",
            "presentation/css",
            "presentation/js",
            *(f"references/{category}" for category in REF_CATEGORIES),
        ]:
            (draft / folder).mkdir(parents=True, exist_ok=True)
            (draft / folder / ".gitkeep").touch()
        cmd = {
            "id": "upgrade-slides",
            "author": {"name": "Teams", "anon_id": "service"},
            "base_revision": parent,
        }
        history.publish(
            work, draft, env, parent, cmd, "升級多頁簡報格式", ["presentation", "references", "AGENTS.md"]
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    for folder in ROOT.glob("*"):
        if SLUG.fullmatch(folder.name) and not folder.is_symlink() and (folder / "project.json").is_file():
            try:
                upgrade_legacy(workspace(folder.name))
            except (HTTPException, OSError, ValueError, subprocess.CalledProcessError):
                logger.exception("Skipped workspace upgrade: %s", folder.name)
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


class CommandCreate(BaseModel):
    id: str = Field(default="", max_length=64, pattern=r"^([a-zA-Z0-9][a-zA-Z0-9_-]*)?$")
    kind: Literal["agent", "manual", "add_slide", "delete_slide", "move_slide"]
    text: str = Field(default="", max_length=10000)
    content: str = Field(default="", max_length=30000)
    slide_id: str = Field(default="", max_length=64)
    slide_ids: list[str] = Field(default_factory=list)
    pages: list[int] = Field(default_factory=list)
    mode: Literal["auto", "edit", "discuss"] = "auto"
    after_slide_id: str = Field(default="", max_length=64)
    to_index: int | None = None
    base_revision: str = Field(default="")
    author: Author

    @field_validator("slide_id", "after_slide_id")
    @classmethod
    def _check_ids(cls, v):
        if v and not SLIDE_ID.fullmatch(v):
            raise ValueError("頁面 ID 格式不正確")
        return v


# ---------------------------------------------------------------- projects


def project_summary(slug: str, work: Path) -> dict:
    with state_lock(slug):
        data = json.loads((work / "project.json").read_text())
        return {**data, "slide_count": len(load_manifest(work)), "git_revision": revision(work)}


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
        for folder in ["slides", "css", "js", "assets"]:
            (deck / folder).mkdir(parents=True)
            (deck / folder / ".gitkeep").write_text("")
        for folder in REF_CATEGORIES:
            (work / "references" / folder).mkdir(parents=True)
            (work / "references" / folder / ".gitkeep").write_text("")
        shutil.copytree(VENDOR, deck / "vendor/reveal")
        shutil.copy(HERE / "templates/AGENTS.md", work)
        (deck / "title.json").write_text(json.dumps(title, ensure_ascii=False))
        (deck / "slides/cover.md").write_text(f"# {html.escape(title)}\n")
        (deck / "slides/start.md").write_text("## 開始編輯\n")
        (deck / "slides.json").write_text(
            json.dumps({"slides": [{"id": "cover"}, {"id": "start"}]}, indent=2) + "\n"
        )
        render_index(work)
        (work / "project.json").write_text(project.model_dump_json(indent=2))
        (work / ".gitignore").write_text(".DS_Store\n*.tmp\n")
        git(work, "init", "-q", "-b", "main")
        git(work, "add", ".")
        git(work, "commit", "--author", f"{project.creator} <team@teams.local>", "-qm", f"建立簡報 {slug}")
        try:
            work.rename(target)
        except OSError:
            if target.exists():
                raise HTTPException(409, "網址代稱已使用")
            raise
    emit(slug, "project.created", {"title": title})
    return project_summary(slug, target)


@app.get("/api/projects/{slug}")
def get_project(slug: str):
    return project_summary(slug, workspace(slug))


class TitleUpdate(BaseModel):
    base_revision: str = ""
    title: str = Field(min_length=1, max_length=150)
    author: Author


@app.delete("/api/projects/{slug}")
def delete_project(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        if any(
            c["status"] in ("queued", "running", "needs_confirmation") for c in load_state(slug)["commands"]
        ):
            raise HTTPException(409, "仍有命令在處理或待確認")
        shutil.rmtree(work)
        shutil.rmtree(DATA / "state" / "pi-sessions" / slug, ignore_errors=True)
        try:
            (STATE_DIR / f"{slug}.json").unlink()
        except FileNotFoundError:
            pass
    return {"slug": slug, "deleted": True}


@app.get("/api/projects/{slug}/history")
def list_history(slug: str):
    return history.history(workspace(slug))


@app.get("/api/projects/{slug}/history/{prefix}")
def show_change(slug: str, prefix: str):
    work = workspace(slug)
    sha = mentions.resolve_commit(work, prefix, revision(work))
    return {"sha": sha, "diff": mentions.diff(work, sha)}


class ReferencePreview(BaseModel):
    text: str = Field(max_length=10000)
    base_revision: str


@app.post("/api/projects/{slug}/resolve")
def preview_refs(slug: str, req: ReferencePreview):
    work = workspace(slug)
    if not history.valid_base(work, req.base_revision):
        raise HTTPException(409, "找不到原版本，請重新載入")
    order = mentions.manifest(work, req.base_revision)
    ids, commits, past = mentions.resolve(work, req.base_revision, order, req.text)
    return {"pages": mentions.page_refs(order, ids), "commits": commits, "historical": past}


@app.get("/api/projects/{slug}/slides")
def list_slides(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        head = revision(work)
        slides = []
        for sid in load_manifest(work):
            content = slide_content(work, sid)
            slides.append({"id": sid, "hash": _sha(content), "content": content})
        return {
            "slug": slug,
            "revision": head,
            "git_revision": head,
            "title": read_title(work),
            "deck_revision": revision(work, "HEAD:presentation"),
            "slides": slides,
        }


def queue(slug, kind, author, base_revision="", **fields):
    with state_lock(slug):
        work = workspace(slug)
        state = load_state(slug)
        cmd_id = fields.pop("id", "") or uuid.uuid4().hex
        base = base_revision or revision(work)
        if not history.valid_base(work, base):
            raise HTTPException(409, "基準版本不存在，請重新載入並比對內容。")
        cmd = {
            "id": cmd_id,
            "kind": kind,
            "base_revision": base,
            "targets": [],
            "author": author.model_dump(),
            "status": "queued",
            "attempts": 0,
            "reply": "",
            "commit_sha": None,
            "created_at": time.time(),
            **fields,
        }
        state["commands"].append(cmd)
        save_state(slug, state)
        emit(slug, "command.queued", {"kind": kind}, cmd_id)
        start_worker(slug)
        return cmd


@app.post("/api/projects/{slug}/commands", status_code=202)
def enqueue_command(slug: str, req: CommandCreate):
    with state_lock(slug):
        work = workspace(slug)
        if req.id:
            for existing in load_state(slug)["commands"]:
                if existing["id"] == req.id:
                    if existing.get("request_hash") != _sha(req.model_dump_json()):
                        raise HTTPException(409, "命令 ID 已被其他操作使用")
                    return JSONResponse(existing)
        base = req.base_revision or revision(work)
        if not history.valid_base(work, base):
            raise HTTPException(409, "找不到原版本，請重新載入後比對。")
        order = mentions.manifest(work, base)
        context = {}
        targets = list(req.slide_ids)
        for page in req.pages:
            if not 1 <= page <= len(order):
                raise HTTPException(422, "頁碼超出範圍")
            targets.append(order[page - 1])
        if req.kind == "agent":
            if not req.text.strip():
                raise HTTPException(422, "請輸入指令")
            explicit, commits, historical = mentions.resolve(work, base, order, req.text)
            if explicit:
                targets = explicit
            valid_ids = set(order)
            if any(sid not in valid_ids for sid in targets):
                raise HTTPException(422, "請指定原版本中存在的頁面")
            discuss = req.mode == "discuss" or (req.mode == "auto" and bool(commits))
            if commits and not explicit and not targets and not discuss:
                raise HTTPException(422, "引用版本編輯時，請另指定目前簡報的目標頁")
            context = {
                "mode": "discuss" if discuss else "edit",
                "page_refs": mentions.page_refs(order, dict.fromkeys(targets)),
                "commits": commits,
                "historical": historical,
                "explicit": bool(explicit),
            }
        elif req.kind == "add_slide":
            targets = [req.after_slide_id] if req.after_slide_id else []
        else:
            targets = [req.slide_id]
        if req.kind != "agent" and any(sid not in order for sid in targets):
            raise HTTPException(422, "請指定原版本中存在的頁面")
        if req.kind == "add_slide" and len(req.content) > 29996:
            raise HTTPException(422, "新增頁面內容過長")
        if req.kind == "manual" and not req.content.strip():
            raise HTTPException(422, "內容不可為空")
        if req.kind == "move_slide" and (req.to_index is None or not 0 <= req.to_index < len(order)):
            raise HTTPException(422, "位置超出範圍")
        return queue(
            slug,
            req.kind,
            req.author,
            base,
            id=req.id,
            request_hash=_sha(req.model_dump_json()),
            text=req.text,
            content=req.content,
            slide_id=req.slide_id,
            targets=list(dict.fromkeys(targets)),
            **context,
            to_index=req.to_index,
            new_slide_id=new_slide_id(work) if req.kind == "add_slide" else None,
            after_slide_id=req.after_slide_id,
        )


@app.get("/api/projects/{slug}/commands")
def list_commands(slug: str):
    workspace(slug)
    return load_state(slug)["commands"]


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
            if set(cmd["targets"]) - set(load_manifest(work)):
                raise HTTPException(409, "目標已刪除，請取消並重新選取")
            cmd.setdefault("original_base", cmd["base_revision"])
            cmd.update(status="queued", reply="", base_revision=req.base_revision)
            state["commands"].remove(cmd)
            state["commands"].append(cmd)
        else:
            cmd.update(status="cancelled", finished_at=time.time())
        save_state(slug, state)
        emit(slug, "command." + cmd["status"], {}, cmd_id)
        if req.decision == "retry":
            start_worker(slug)
        return cmd


@app.get("/api/projects/{slug}/state")
def project_state(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        state = load_state(slug)
        head = revision(work)
        return {
            "slug": slug,
            "revision": head,
            "git_revision": head,
            "backend": pick_backend(),
            "slide_count": len(load_manifest(work)),
            "pending": sum(1 for c in state["commands"] if c["status"] in ("queued", "running")),
            "seq": state["seq"],
        }


@app.get("/api/projects/{slug}/events")
async def events(slug: str, request: Request, since: int = 0):
    workspace(slug)
    resumed = request.headers.get("last-event-id", "")
    last = max(since, int(resumed)) if resumed.isdecimal() else since

    async def stream():
        nonlocal last
        while True:
            state = await asyncio.to_thread(load_state, slug)
            if state["events"] and last < state["events"][0]["seq"] - 1:
                last = state["seq"]
                yield f'id: {last}\ndata: {{"type":"sync","seq":{last}}}\n\n'
            for event in state["events"]:
                if event["seq"] > last:
                    last = event["seq"]
                    yield f"id: {event['seq']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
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
        if p.is_file() and not p.is_symlink() and p.name != ".gitkeep":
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
    return get_project(slug)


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
        text = rules_text(work)
        return {
            "content": text,
            "custom": text.split(CUSTOM_START, 1)[1].split(CUSTOM_END, 1)[0].strip(),
            "revision": revision(work),
        }


class RulesUpdate(BaseModel):
    custom: str = Field(max_length=10000)
    author: Author
    base_revision: str = ""


@app.put("/api/projects/{slug}/agents")
def update_rules(slug: str, req: RulesUpdate):
    if CUSTOM_START in req.custom or CUSTOM_END in req.custom:
        raise HTTPException(422, "自訂區不可包含分隔標記")
    wait_for_write(slug, queue(slug, "rules", req.author, req.base_revision, content=req.custom.strip()))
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
            archive, filename=slug + ".zip", headers=NO_STORE, background=BackgroundTask(archive.unlink)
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
    path = deck_file(slug, name)
    headers = (
        {"Cache-Control": "private, max-age=31536000, immutable"}
        if MEDIA.fullmatch(path.name)
        else NO_STORE
    )
    return FileResponse(path, headers=headers)
