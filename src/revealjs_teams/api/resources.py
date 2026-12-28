import re
import shutil
import uuid

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from revealjs_teams import config
from revealjs_teams.config import REF_CATEGORIES
from revealjs_teams.history import revision
from revealjs_teams.schemas import Author, RulesUpdate
from revealjs_teams.state import state_lock
from revealjs_teams.worker import queue, wait_for_write
from revealjs_teams.workspace import safe_parts, workspace

router = APIRouter()


@router.get("/api/projects/{slug}/references")
def list_references(slug: str):
    work = workspace(slug)
    items = []
    for p in sorted(safe_parts(work, ["references"]).rglob("*")):
        if p.is_file() and not p.is_symlink() and not p.name.startswith("."):
            items.append({"path": p.relative_to(work).as_posix(), "size": p.stat().st_size})
    return items


@router.post("/api/projects/{slug}/references/upload", status_code=201)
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
    path = config.STATE_DIR / "uploads" / token
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as out:
            shutil.copyfileobj(file.file, out)
        cmd = queue(slug, "upload", user, id=token, filename=name, category=category)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"path": wait_for_write(slug, cmd)["reply"]}


@router.get("/api/projects/{slug}/agents")
def get_rules(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        return {
            "custom": (work / "AGENTS.md").read_text(),
            "revision": revision(work),
        }


@router.put("/api/projects/{slug}/agents")
def update_rules(slug: str, req: RulesUpdate):
    wait_for_write(
        slug,
        queue(slug, "rules", req.author, req.base_revision, content=req.custom.strip()),
    )
    return get_rules(slug)
