"""Interactive views share the web draft addresses and the terminal receipt ledger."""

import json
import time
import uuid

from . import conversation, preferences, terminal_requests, window
from .paths import PRIVATE, digest
from .terminal_protocol import ID, PROJECT, WRITES, Fault, require, valid


def initialize(db):
    # A reservation stores no user text, even when drafts are disabled. Keep
    # the last few opaque request IDs so a fresh terminal can query a receipt.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS terminal_slots(
            stamp TEXT PRIMARY KEY, ticket TEXT NOT NULL, created REAL NOT NULL,
            agreement TEXT NOT NULL,
            id TEXT REFERENCES tasks_v2(id) ON DELETE CASCADE);
        CREATE TRIGGER IF NOT EXISTS terminal_slot_retired AFTER DELETE ON terminal_requests
        BEGIN DELETE FROM terminal_slots WHERE stamp=OLD.stamp; END;
    """)


def status(store, limits):
    prefs = preferences.get(store)
    rows = store.db.execute(
        "SELECT ticket FROM terminal_slots ORDER BY created DESC, rowid DESC LIMIT 64"
    )
    recent = [row[0] for row in rows if valid(ID, row[0])]
    return {
        "profile": store.setting("profileId"),
        "language": prefs["language"],
        "provider": prefs["connectionId"],
        "route": prefs["route"],
        "settings": prefs["revision"],
        "drafts": "drafts" not in limits["disabled"],
        "version": store.cursor(),
        "last": recent[0] if recent else "",
        "recent": recent,
    }


def dialog(store, data):
    from .terminal_service import show

    require(not data.keys() - {"id", "node", "before"})
    key, node = data.get("id"), data.get("node", "")
    detail = show(store, {"id": key, "node": node})
    current = store.get(key)
    active = current.get("focus", "")
    notice = window.view(current) if node == active else {}
    detail["context"] = {
        "status": notice.get("status", "unknown"),
        "percent": notice.get("percent"),
    }
    detail["writable"] = not (
        current.get("released")
        or current.get("exerciseKind")
        or current["state"] in ("cancelled", "planning")
        or current.get("syncIntent")
        or node
        and node != active
        or active == node
        and current.get("question")
        and current["question"]["auto"]
    )
    detail["queue"] = [
        {"state": row["state"], "text": row["text"]}
        for row in conversation.pending(store, current)
        if row["node"] == node
    ]
    before = data.get("before", 2**63 - 1)
    require(type(before) is int and 0 < before < 2**63)
    # Pull only the addressed dialog. Exclude native turns, tool payloads and private metadata.
    rows = store.db.execute(
        """SELECT n,kind,CASE WHEN length(message)>16000 THEN substr(message,1,15999)||'…' ELSE message END FROM history
           WHERE id=? AND node=? AND n<? AND kind IN
              ('user','question','decision','result','review','finish','blocked','done')
           ORDER BY n DESC LIMIT 31""",
        (key, node, before),
    ).fetchall()
    detail["previous"] = rows[29][0] if len(rows) > 30 else None
    detail["history"] = [
        {"n": n, "type": kind, "text": body} for n, kind, body in reversed(rows[:30])
    ]
    return detail


def address(store, binding, *, writing):
    from .terminal_service import project, target

    require(isinstance(binding, dict))
    op = binding.get("action")
    require(isinstance(op, str) and op in WRITES)
    if op == "new":
        require(set(binding) == {"action", "project", "provider", "settings"})
        key = binding["project"]
        require(valid(PROJECT, key))
        project(store, key)
        settings = preferences.get(store)
        if writing:
            require(
                type(binding["settings"]) is int
                and binding["settings"] == settings["revision"]
                and binding["provider"] == settings["connectionId"],
                "conflict",
            )
        return "new:" + key
    require(set(binding) == {"action", "id", "node", "revision", "question"})
    key, node = binding["id"], binding["node"]
    task, _ = target(store, key, node)
    form = binding["question"]
    require(valid(ID, form) if op == "answer" else form == "")
    if writing:
        require(
            type(binding["revision"]) is int and task["revision"] == binding["revision"], "conflict"
        )
        active = task.get("focus", "")
        require(not node or node == active, "conflict")
        current = task.get("question") or {}
        if op == "answer":
            require(
                node == active and current.get("id") == form and not current["auto"], "conflict"
            )
        else:
            require(not current or not node and conversation.planned(task), "question")
    return f"task:{key}:{node}:{form or 'chat'}"


def draft(store, entry, data, enabled):
    if not enabled:
        require("body" not in data, "policy")
        return {"body": "", "revision": 0, "enabled": False}
    current = preferences.draft(store, {"address": entry})
    pending = (current.get("request") or "").startswith("pending-send-")
    if "body" not in data:
        body = current["body"]
        require(not PRIVATE.search(body), "restricted")
        return {"body": body, "revision": current["revision"], "enabled": True, "pending": pending}
    require(not pending, "conflict")
    revision = data.get("revision")
    require(type(revision) is int and revision == current["revision"], "conflict")
    body = data["body"]
    require(isinstance(body, str) and len(body) <= 64000)
    if body:
        require(not PRIVATE.search(body), "restricted")
    saved = preferences.draft(
        store, {"address": entry, "body": body, "revision": revision, "request": uuid.uuid4().hex}
    )
    return {"revision": saved["revision"]}


def mutation(binding, body, ticket):
    op = binding["action"]
    if op == "new":
        return {
            "project": binding["project"],
            "provider": binding["provider"],
            "value": body,
            "request": ticket,
        }
    value = body
    if op == "answer":
        try:
            replies = json.loads(body)
        except (ValueError, RecursionError):
            raise Fault("answer") from None
        value = {"id": binding["question"], "revision": binding["revision"], "answers": replies}
    return {"id": binding["id"], "node": binding["node"], "request": ticket, "value": value}


def commit(app, op, data, limits):
    """The first call reserves an ID. Only a separate explicit confirmation dispatches."""
    store = app.store
    require(set(data) == {"binding", "body", "revision", "request"})
    binding, text, ticket = data["binding"], data["body"], data["request"]
    require(valid(ID, ticket) and isinstance(binding, dict) and isinstance(text, str))
    stamp = digest(ticket)
    action = binding.get("action")
    enabled = "drafts" not in limits["disabled"]
    revision = data["revision"]
    require(type(revision) is int and revision >= 0)
    agreement = digest(json.dumps([data, enabled], ensure_ascii=False, sort_keys=True))
    slot = store.db.execute(
        "SELECT agreement FROM terminal_slots WHERE stamp=?", (stamp,)
    ).fetchone()
    require(not slot or slot[0] == agreement, "conflict")
    previous = terminal_requests.lookup(store, stamp)
    if previous:
        require(slot and op == "ui-submit", "conflict")
        return terminal_requests.handle(app, action, mutation(binding, text, ticket), limits)
    entry = address(store, binding, writing=True)
    payload = mutation(binding, text, ticket)
    terminal_requests.validate_request(action, payload)
    require(not PRIVATE.search(text), "restricted")
    if enabled:
        current = preferences.draft(store, {"address": entry})
        require(
            current["body"] == text
            and current["revision"] == revision
            and not (current["request"] or "").startswith("pending-send-"),
            "conflict",
        )
    if op == "ui-reserve":
        if not slot:
            with store.db:
                store.db.execute(
                    "INSERT INTO terminal_slots VALUES(?,?,?,?,?)",
                    (stamp, ticket, time.time(), agreement, binding.get("id")),
                )
                store.db.execute("""DELETE FROM terminal_slots WHERE stamp IN
                    (SELECT stamp FROM terminal_slots ORDER BY created DESC, rowid DESC LIMIT -1 OFFSET 64)""")
        return {"reserved": True}
    require(slot, "conflict")

    def cleared(db, key):
        db.execute("UPDATE terminal_slots SET id=? WHERE stamp=?", (key, stamp))
        if enabled:
            result = db.execute(
                """UPDATE drafts SET rev=rev+1,body='',request=?,changed=?
                   WHERE address=? AND rev=? AND body=?""",
                (uuid.uuid4().hex, time.time(), entry, revision, text),
            )
            require(result.rowcount == 1, "conflict")

    return terminal_requests.handle(app, action, payload, limits, on_accept=cleared)


def handle(app, op, data, limits):
    from .terminal_service import listing

    if op == "ui-status":
        require(not data)
        return status(app.store, limits)
    if op == "ui-tasks":
        require(valid(PROJECT, data.get("project")))
        page = listing(app.store, "list", data)
        names = {c["id"]: c["goal"] for c in app.store.cards([r["id"] for r in page["items"]])}
        for item in page["items"]:
            item["title"] = names[item["id"]].split("\n", 1)[0][:128]
        return page
    if op == "ui-dialog":
        return dialog(app.store, data)
    if op == "ui-draft":
        require(not data.keys() - {"binding", "body", "revision"})
        entry = address(app.store, data.get("binding"), writing="body" in data)
        return draft(app.store, entry, data, "drafts" not in limits["disabled"])
    if op in ("ui-reserve", "ui-submit"):
        return commit(app, op, data, limits)
    raise Fault("incompatible")
