import json
import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, HTTPException

from revealjs_teams import config
from revealjs_teams.config import SLUG
from revealjs_teams.history import git, revision
from revealjs_teams.schemas import Author, ProjectCreate, TitleUpdate
from revealjs_teams.state import load_state, state_file, state_lock
from revealjs_teams.worker import queue, wait_for_write
from revealjs_teams.workspace import load_manifest, workspace, write_order

router = APIRouter()


def project_summary(slug: str, work: Path) -> dict:
    with state_lock(slug):
        data = json.loads((work / "project.json").read_text())
        return {
            **data,
            "slide_count": len(load_manifest(work)),
            "revision": revision(work),
        }


@router.get("/api/projects")
def list_projects():
    items = []
    for folder in sorted(config.ROOT.glob("*")):
        if (
            SLUG.fullmatch(folder.name)
            and not folder.is_symlink()
            and (folder / "project.json").is_file()
            and not (folder / "project.json").is_symlink()
        ):
            items.append(project_summary(folder.name, folder))
    return items


@router.post("/api/projects", status_code=201)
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
    config.ROOT.mkdir(parents=True, exist_ok=True)
    target = config.ROOT / slug
    if target.exists() or target.is_symlink():
        raise HTTPException(409, "網址代稱已使用")
    if not (config.VENDOR / "dist/reveal.js").is_file():
        raise HTTPException(503, "請先安裝 Reveal.js")
    with tempfile.TemporaryDirectory(dir=config.ROOT) as tmp:
        work = Path(tmp) / "workspace"
        deck = work / "presentation"
        shutil.copytree(config.VENDOR, deck / "vendor/reveal")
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


@router.delete("/api/projects/{slug}")
def delete_project(slug: str):
    with state_lock(slug):
        work = workspace(slug)
        if any(
            c["status"] in ("queued", "running", "needs_confirmation")
            for c in load_state(slug)["commands"]
        ):
            raise HTTPException(409, "仍有命令在處理或待確認")
        shutil.rmtree(work)
        session = config.STATE_DIR / "pi-sessions" / slug
        if session.exists():
            shutil.rmtree(session)
        state_file(slug).unlink(missing_ok=True)
    return {"slug": slug, "deleted": True}


@router.patch("/api/projects/{slug}")
def rename_project(slug: str, update: TitleUpdate):
    title = update.title.strip()
    if not title or "\n" in title or "\r" in title:
        raise HTTPException(422, "請輸入單行標題")
    wait_for_write(slug, queue(slug, "rename", update.author, update.base_revision, content=title))
    return project_summary(slug, workspace(slug))
