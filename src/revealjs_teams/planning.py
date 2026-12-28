from revealjs_teams.state import load_state, save_state, state_lock


def target_ids(cmd):
    return {ref["id"] for ref in cmd["page_refs"]}


def independent_queue(slug, active):
    """Only offer the contiguous, disjoint prefix. Other operations and retries remain in place."""
    used = target_ids(active)
    candidates = []
    with state_lock(slug):
        for item in load_state(slug)["commands"]:
            if item["status"] != "queued":
                continue
            if (
                item["kind"] != "agent"
                or item.get("mode") != "edit"
                or not item["page_refs"]
                or item.get("retry")
                or item.get("planned_by")
                or used.intersection(target_ids(item))
                or len(candidates) == 8
            ):
                break
            used.update(target_ids(item))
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
