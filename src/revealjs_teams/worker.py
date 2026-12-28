import asyncio
import json
import logging
import shutil
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException

from revealjs_teams import config, history, mentions
from revealjs_teams.agent import (
    ConfirmEdit,
    run_agent,
)
from revealjs_teams.config import (
    SLUG,
)
from revealjs_teams.history import git, revision
from revealjs_teams.planning import apply_plan
from revealjs_teams.state import (
    load_state,
    save_state,
    state_lock,
    update_command,
)
from revealjs_teams.workspace import (
    load_manifest,
    render_index,
    workspace,
)

logger = logging.getLogger(__name__)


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
        shutil.copyfile(config.STATE_DIR / "uploads" / cmd["id"], dest)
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
    with history.checkout(work, config.STATE_DIR) as (draft, env, parent):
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
                (config.STATE_DIR / "uploads" / cmd["id"]).unlink(missing_ok=True)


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
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    for path in config.STATE_DIR.glob("*.json"):
        if SLUG.fullmatch(path.stem) and (config.ROOT / path.stem / "project.json").is_file():
            recover(path.stem)
    yield
    for thread in list(_workers.values()):
        await asyncio.to_thread(thread.join)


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


def get_command(slug: str, cmd_id: str):
    workspace(slug)
    for cmd in load_state(slug)["commands"]:
        if cmd["id"] == cmd_id:
            return cmd
    raise HTTPException(404)


def wait_for_write(slug, cmd):
    # Keep the synchronous API for small updates, without holding the writer lock.
    while True:
        result = get_command(slug, cmd["id"])
        if result["status"] == "done":
            return result
        if result["status"] not in ("running", "queued"):
            raise HTTPException(409, result["reply"] or "操作已取消")
        time.sleep(0.1)
