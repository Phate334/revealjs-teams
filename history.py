"""One private checkout per command. Only the final fast-forward touches the live deck."""

import os
import re
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException


def git(work: Path, *args, check=True, env=None):
    return subprocess.run(
        ["git", "-c", "user.name=Teams", "-c", "user.email=teams@localhost", *args],
        cwd=work,
        capture_output=True,
        text=True,
        check=check,
        env=env,
    )


def revision(work, ref="HEAD"):
    return git(work, "rev-parse", "--verify", ref).stdout.strip()


def require_clean(work):
    if git(work, "status", "--porcelain", "--untracked-files=all").stdout:
        raise ValueError("工作區有尚未提交的變更，請先由管理者處理，以免夾帶其他檔案。")


def valid_base(work, base):
    return bool(
        re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", base)
        and git(work, "merge-base", "--is-ancestor", base, "HEAD", check=False).returncode == 0
    )


def changed(work, base, *paths):
    return git(work, "diff", "--quiet", base, "HEAD", "--", *paths, check=False).returncode != 0


def history(work, limit=50):
    result = git(work, "log", f"-{limit}", "--format=%H%x00%at%x00%an%x00%s").stdout
    items = []
    for line in result.rstrip("\n").split("\n"):
        sha, timestamp, author, summary = line.split("\0", 3)
        items.append({"sha": sha, "timestamp": int(timestamp), "author": author, "summary": summary})
    return items


@contextmanager
def checkout(work, state_dir):
    # Keep the index and repository outside the directory handed to the agent.
    with tempfile.TemporaryDirectory(dir=state_dir) as tmp:
        draft = Path(tmp) / "workspace"
        draft.mkdir()
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        parent = revision(work)
        git(work, "read-tree", parent, env=env)
        git(work, "checkout-index", "-a", f"--prefix={draft}/", env=env)
        yield draft, env, parent


def publish(work, draft, env, parent, cmd, summary, allowed):
    """Build a commit off HEAD without staging, restoring or cleaning the live checkout."""

    def staged(*args):
        return git(work, f"--work-tree={draft}", *args, env=env).stdout.strip()

    if revision(work) != parent:
        raise ValueError("執行期間 Git 版本有變更，請重新確認。")
    require_clean(work)
    staged("add", "-A", "-f", "--", *allowed)
    if not staged("diff", "--cached", "--name-only", parent):
        return None
    tree = staged("write-tree")
    author = cmd["author"]
    env["GIT_AUTHOR_NAME"] = author["name"]
    env["GIT_AUTHOR_EMAIL"] = (author["anon_id"] or "team") + "@teams.local"
    message = f"{summary}\n\nCommand-Id: {cmd['id']}\nBase-Revision: {cmd['base_revision']}"
    sha = staged("commit-tree", tree, "-p", parent, "-m", message)
    git(work, "merge", "--ff-only", "--quiet", sha)
    return sha


def diff(work, sha):
    limit = 100000
    args = [
        "git",
        "-c",
        "core.quotePath=false",
        "show",
        "--root",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--format=%h %s",
        "--stat",
        "-p",
        sha,
        "--",
        ".",
        ":(exclude)presentation/vendor",
    ]
    with subprocess.Popen(args, cwd=work, stdout=subprocess.PIPE) as proc:
        raw = proc.stdout.read(limit + 1)
        if len(raw) > limit:
            proc.kill()
            return raw[:limit].decode(errors="replace") + "\n…（差異過長，已截斷）"
        if proc.wait():
            raise HTTPException(422, "讀取版本差異失敗")
    return raw.decode(errors="replace")
