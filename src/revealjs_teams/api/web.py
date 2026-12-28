import re
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from revealjs_teams.config import HERE, NO_STORE
from revealjs_teams.state import state_lock
from revealjs_teams.workspace import deck_file, workspace

router = APIRouter()


@router.get("/api/projects/{slug}/download")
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


@router.get("/assets/{name}")
def asset(name: str):
    # 僅服務 templates/assets/ 下的單層檔名。
    if not re.fullmatch(r"[a-z0-9_-]+\.(css|js|woff2?|ttf|svg)", name):
        raise HTTPException(404)
    path = HERE / "templates" / "assets" / name
    if not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers=NO_STORE)


@router.get("/")
@router.get("/p/{slug}/edit")
def editor(slug: str = ""):
    if slug:
        workspace(slug)
    return FileResponse(HERE / "templates/home.html", headers=NO_STORE)


@router.get("/p/{slug}/")
def play_root(slug: str):
    return FileResponse(deck_file(slug, "index.html"), headers=NO_STORE)


@router.get("/p/{slug}/{name:path}")
def play(slug: str, name: str):
    return FileResponse(deck_file(slug, name), headers=NO_STORE)
