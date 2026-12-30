"""Narrow, authenticated task protocol. Data lives in the same store as the GUI."""

from pathlib import Path

from . import conversation, planning, preferences, views
from .paths import PRIVATE, Block
from .profile import policy
from .terminal_history import Log
from .terminal_protocol import (
    ID,
    PROJECT,
    READS,
    VERSION,
    WRITES,
    Fault,
    require,
    valid,
)

PAGE = 120


def project(store, key):
    """Include registered empty projects as well as legacy task-only projects."""
    require(valid(PROJECT, key))
    nav = preferences.groups(store)["projects"].get(key)
    if nav:
        require(not nav.get("hidden"), "missing")
        path = nav["root"]
    else:
        row = next(views.project_rows(store, key), None)
        require(row, "missing")
        path = row.get("source") or row["root"]
    desc = preferences.describe(store.home, path)
    require(desc["key"] == key, "missing")
    return desc


def cards(store, offset=0):
    while True:
        page = store.cards(offset=offset, limit=PAGE)
        yield from page
        if len(page) < PAGE:
            break
        offset += PAGE


def projects(store, offset):
    found = {}
    for key, nav in preferences.groups(store)["projects"].items():
        found[key] = None if nav.get("hidden") else nav["root"]
    for row in cards(store):
        found.setdefault(views.key_for(row), row.get("source") or row["root"])
    for position, (key, path) in enumerate(found.items()):
        if position < offset or not path:
            continue
        try:
            info = preferences.describe(store.home, path)
        except (OSError, Block):
            continue
        if info["key"] == key:
            yield position, {"id": key, "name": info["name"]}


def target(store, key, node=""):
    require(valid(ID, key) and (node == "" or valid(ID, node)))
    found = store.cards([key])
    require(found, "missing")
    dest = dict(views.base(store), project=views.key_for(found[0]), id=key, kind="task")
    if node:
        dest.update(kind="stage", node=node)
    try:
        views.check(store, dest)
    except Block:
        raise Fault("missing") from None
    return store.get(key), dest["project"]


def tasks(store, group, waiting, offset):
    require(type(waiting) is bool)
    if group is not None:
        project(store, group)
    base = views.base(store)
    paths = views.ListingPaths()
    for position, row in enumerate(cards(store, offset), offset):
        key = views.key_for(row)
        if group is not None and key != group:
            continue
        needs_reply = bool(row.get("questionId") and not row.get("delegated"))
        if waiting and not needs_reply:
            continue
        try:
            views.check(
                store, dict(base, kind="task", project=key, id=row["id"]), full=False, listing=paths
            )
        except Block:
            continue
        yield (
            position,
            {
                "id": row["id"],
                "project": key,
                "projectName": Path(row.get("source") or row["root"]).name,
                "state": row["state"],
                "revision": row["revision"],
                "updated": row["updated"],
                "activeNode": row.get("focus", ""),
                "waiting": needs_reply,
            },
        )


def listing(store, op, data):
    from itertools import islice

    allowed = {"offset", "snapshot"}
    if op == "list":
        allowed.update(("project", "waiting"))
    require(not data.keys() - allowed)
    offset = data.get("offset", 0)
    require(type(offset) is int and 0 <= offset < 2**31)
    mark = {**store.cursor(), "policy": policy(store.home)[1]}
    if offset:
        require(data.get("snapshot") == mark, "conflict")
    # Continue at the first unread source row, even across filtered or hidden
    # cards. Slicing a filtered generator from zero rescans every prior page.
    rows = (
        projects(store, offset)
        if op == "projects"
        else tasks(store, data.get("project"), data.get("waiting", False), offset)
    )
    chunk = list(islice(rows, PAGE + 1))
    require(policy(store.home)[1] == mark["policy"], "conflict")
    more = len(chunk) > PAGE
    return {
        "items": [item for _, item in chunk[:PAGE]],
        "more": more,
        "snapshot": mark,
        "next": chunk[PAGE][0] if more else None,
    }


def form(question):
    if not question or question["auto"]:
        return None
    return {
        "id": question["id"],
        "items": [
            {
                "header": row.get("header", ""),
                "question": row["question"],
                "multiSelect": row.get("multiSelect", False),
                "options": [
                    {"label": item["label"], "description": item.get("description", "")}
                    for item in row.get("options", ())
                ],
            }
            for row in question["items"]
        ],
    }


def show(store, data):
    require(not data.keys() - {"id", "node"})
    key, node = data.get("id"), data.get("node", "")
    task, group = target(store, key, node)
    active = task.get("focus", "")
    dialog = planning.detail(task, node) if node else planning.root(task)
    question = form(task.get("question")) if active == node else None
    items = (task.get("plan") or {}).get("items", ())
    state = task["state"] if active == node or not node else dialog["state"]
    result = dialog.get("result", "")
    return {
        "id": key,
        "project": group,
        "node": node,
        "activeNode": active,
        "revision": task["revision"],
        "state": state,
        "mode": dialog.get("mode", task["mode"]),
        "route": task["route"],
        "provider": task.get("connection", {}).get("id", ""),
        "goal": dialog["goal"],
        "result": result,
        "resultStatus": ("final" if state == "done" else "preliminary") if result else "empty",
        "question": question,
        "cursor": Log(store, key, node).snapshot(),
        "pending": sum(m["node"] == node for m in conversation.pending(store, task)),
        "children": []
        if node
        else [{"id": row["id"], "state": row["state"], "goal": row["goal"]} for row in items],
    }


def dispatch(app, op, data):
    store = app.store
    if op == "hello":
        require(not data)
        return {"reads": sorted(READS), "receipts": True, "interactive": 1}
    limits, _ = policy(app.home)
    require("read" not in limits["disabled"], "policy")
    if op == "providers":
        require(not data)
        return app.readiness.report()
    if op.startswith("ui-"):
        from . import terminal_forms

        return terminal_forms.handle(app, op, data, limits)
    if op in WRITES or op == "receipt":
        from . import terminal_requests

        return terminal_requests.handle(app, op, data, limits)
    if op in ("projects", "list"):
        return listing(store, op, data)
    if op == "show":
        return show(store, data)
    if op == "watch":
        require(not data.keys() - {"id", "node", "after"})
        key, node = data.get("id"), data.get("node", "")
        target(store, key, node)
        return Log(store, key, node).page(data.get("after"))
    raise Fault("incompatible")


def scrub(value, token):
    """Never include the service credential, even inside user-provided text."""
    if isinstance(value, dict):
        return {key: scrub(item, token) for key, item in value.items()}
    if isinstance(value, list):
        return [scrub(item, token) for item in value]
    if isinstance(value, str) and (token in value or PRIVATE.search(value)):
        return "[redacted]"
    return value


def handle(server, data):
    try:
        require(type(data.get("v")) is int and data["v"] == VERSION, "incompatible")
        op = data.get("op")
        require(isinstance(op, str))
        if op in WRITES or op in ("ui-draft", "ui-reserve", "ui-submit"):
            import json

            require(server.token not in json.dumps(data), "restricted")
        with server.app.store.mutex:
            result = dispatch(
                server.app, op, {k: v for k, v in data.items() if k not in ("v", "op")}
            )
        if op == "ui-draft":
            require(server.token not in result.get("body", ""), "restricted")
        return {"v": VERSION, "data": scrub(result, server.token)}
    except Fault as problem:
        code = problem.code
    except Block:
        code = "policy"
    return {"v": VERSION, "error": code}
