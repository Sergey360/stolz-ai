"""Owner choices and access changes. All mutations are fenced by the run revision."""

import time

from . import scenario_calls as calls, scenario_store as repo, studio_files
from . import studio_actions as ops
from .paths import Block

CHOOSE = "У этой версии другие исходные материалы. Сначала выберите совместимые версии входов."


def lineage(run, refs):
    seen = set()
    todo = list(refs)
    while todo:
        ref = todo.pop()
        if ref not in seen:
            seen.add(ref)
            item = run["materials"][ref]
            todo.extend(item["uses"].values())
            if item.get("based"):
                todo.append(item["based"])
    return seen


def item_for(run, ref, origin):
    item = run["materials"].get(ref)
    if not item or item["origin"] != origin:
        raise Block(repo.CHANGED)
    return item


def access(app, run, data):
    ident, ref, allowed = data["step"], data["ref"], data["allowed"]
    item = item_for(run, ref, ident)
    if type(allowed) is not bool or allowed != item.get("restricted", False):
        raise Block(repo.CHANGED)
    if allowed:
        task, limits = calls.live(app, run)
        item.pop("restricted", None)
        calls.sources(app, run, {ident: ref}, task, limits)
    else:
        item["restricted"] = True
    if run["state"] == "intent":
        run["attempts"][-1].update(state="unsent", finished=time.time())
        repo.advance(run, hold=True)
    elif run["state"] in ("remote", "polling", "remotePaused"):
        from . import studio_remote
        attempt = run["attempts"][-1]
        if not allowed and ref in lineage(run, attempt["uses"].values()):
            attempt["superseded"] = attempt["remote"]["stop"] = True
            if run["state"] == "polling":
                run["pause"] = True
            else:
                studio_remote.uncertain(run, studio_remote.STOPPED)
    elif run["state"] in ("sending", "author"):
        run["pause"] = True
        item = run["attempts"][-1]
        if ref in lineage(run, item["uses"].values()):
            item["superseded"] = True
    elif run["state"] == "ready":
        repo.advance(run, hold=True)
    return dict(action="allow" if allowed else "deny", origin=ident, ref=ref)


def choose(app, run, data, additions):
    ident = data["step"]
    state = run["state"]
    row = next((r for r in run["plan"]["inputs"] if r["id"] == ident), None)
    if not row:
        row = repo.current(run, ident)
    previous = run["selected"].get(ident)
    if (state in ("unknown", "author", "stopped", "remote", "polling", "remotePaused")
            or state == "sending" and run["attempts"][-1].get("remote")
            or not previous and ident != run["step"]
            or row["id"] != ident):
        raise Block(repo.CHANGED)
    task, limits = calls.live(app, run)
    uses = repo.selected(run, row) if "mode" in row else {}
    calls.sources(app, run, uses, task, limits)
    if data["action"] == "select":
        ref = data["ref"]
        item = item_for(run, ref, ident)
        if item["uses"] != uses or ref == previous or item["type"] != row["type"]:
            raise Block(CHOOSE)
        calls.sources(app, run, {ident: ref}, task, limits)
        repo.load_material(app.store.db, run, ref)
        run["selected"][ident] = ref
        repo.invalidate(run)
    else:
        if previous:
            calls.sources(app, run, {ident: previous}, task, limits)
        value = studio_files.owner_value(app, row["type"], data["value"])
        ops.output_check(row, value)
        pair = repo.attach(run, ident, value, uses, "owner")
        additions.append(pair)
        ref = pair[0]
        if previous and "mode" in row:
            # An edit of a step's work retains the previous producer's restrictions.
            run["materials"][ref]["based"] = previous
    run["feedback"].pop(ident, None)
    if "mode" in row and repo.requires_approval(row):
        run["pendingApproval"][ident] = ref
    if state == "sending":
        entry = run["attempts"][-1]
        # Hold the single worker until the provider returns or the owner reconciles the charge.
        run["pause"] = True
        if entry["step"] == ident or any(run["selected"].get(k) != v for k, v in entry["uses"].items()):
            entry["superseded"] = True
    else:
        if state == "intent":
            run["attempts"][-1].update(state="unsent", finished=time.time())
        repo.advance(run, hold=True)
    return dict(action=data["action"], origin=ident, ref=ref, previous=previous)


def revise(app, run, data):
    if data.get("confirmed") is not True:
        raise Block("Подтвердите изменение версии или доступа.")
    changes = run.setdefault("changes", [])
    if len(changes) >= 600 and data.get("allowed") is not False:
        raise Block("Начните новый запуск для дальнейшего изменения материалов.")
    selected = run["selected"].copy()
    additions = []
    if data["action"] == "access":
        change = access(app, run, data)
    else:
        change = choose(app, run, data, additions)
    changes.append(dict(change, at=time.time(), invalidated=[v for k, v in selected.items()
                                                             if k not in run["selected"]]))
    return additions
