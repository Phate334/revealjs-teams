import json
import threading
import time
from pathlib import Path

from revealjs_teams import config

_state_locks: dict[str, threading.RLock] = {}
_state_locks_guard = threading.Lock()


def state_lock(slug: str) -> threading.RLock:
    with _state_locks_guard:
        return _state_locks.setdefault(slug, threading.RLock())


def state_file(slug: str) -> Path:
    return config.STATE_DIR / f"{slug}.json"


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
