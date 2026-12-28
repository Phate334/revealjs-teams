import json
import os
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

from revealjs_teams import config, mentions
from revealjs_teams.config import HERE, settings
from revealjs_teams.planning import independent_queue, target_ids
from revealjs_teams.workspace import load_manifest, read_title, write_order


class AgentError(Exception):
    pass


class ConfirmEdit(Exception):
    """Do not publish any part of this command until the author has reviewed it."""


def request_model(slug, cmd, system, context, slides):
    key = settings.teams_api_key.get_secret_value()
    if not key:
        raise AgentError("尚未設定 TEAMS_API_KEY，無法連線至團隊 Agent。")
    sessions = config.STATE_DIR / "pi-sessions" / slug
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
        ["node", str(Path.cwd() / "durable" / "run.mjs")],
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
    with tempfile.TemporaryDirectory(dir=config.STATE_DIR) as tmp:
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
