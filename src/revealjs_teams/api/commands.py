import asyncio
import hashlib
import time

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from revealjs_teams import history, mentions
from revealjs_teams.config import (
    NO_STORE,
)
from revealjs_teams.history import revision
from revealjs_teams.planning import target_ids
from revealjs_teams.schemas import (
    CommandCreate,
    Confirm,
    ReferencePreview,
)
from revealjs_teams.state import (
    load_state,
    save_state,
    state_lock,
)
from revealjs_teams.worker import (
    get_command,
    queue,
    start_worker,
)
from revealjs_teams.workspace import (
    load_manifest,
    read_title,
    slide_content,
    workspace,
)

router = APIRouter()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


@router.get("/api/projects/{slug}/history")
def list_history(slug: str):
    return history.history(workspace(slug))


@router.get("/api/projects/{slug}/history/{sha}")
def show_change(slug: str, sha: str):
    work = workspace(slug)
    if not history.valid_base(work, sha):
        raise HTTPException(404, "找不到指定版本")
    return {"sha": sha, "diff": history.diff(work, sha)}


@router.post("/api/projects/{slug}/resolve")
def preview_refs(slug: str, req: ReferencePreview):
    work = workspace(slug)
    if not history.valid_base(work, req.base_revision):
        raise HTTPException(409, "找不到原版本，請重新載入")
    order = mentions.manifest(work, req.base_revision)
    return {"pages": mentions.resolve(order, req.text)}


@router.get("/api/projects/{slug}/state")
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


@router.post("/api/projects/{slug}/commands", status_code=202)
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


router.add_api_route("/api/projects/{slug}/commands/{cmd_id}", get_command, methods=["GET"])


@router.post("/api/projects/{slug}/commands/{cmd_id}/confirm")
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


@router.get("/api/projects/{slug}/events")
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
