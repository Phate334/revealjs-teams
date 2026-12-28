import html
import json
from pathlib import Path

from fastapi import HTTPException

from revealjs_teams import config
from revealjs_teams.config import SLIDE_ID, SLUG


def workspace(slug: str) -> Path:
    path = config.ROOT / slug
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


def write_order(work, order):
    (work / "presentation/slides.json").write_text(
        json.dumps({"slides": [{"id": sid} for sid in order]}, indent=2) + "\n"
    )
    render_index(work)
