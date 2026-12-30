"""Atomic, metadata-only receipts for requests made by terminal clients."""

import json
import uuid
from pathlib import Path

from . import conversation, preferences, providers
from .paths import PRIVATE, Block, digest
from .profile import requires_spec
from .terminal_protocol import (
    ID,
    PROJECT,
    REQUEST,
    WRITES,
    Fault,
    answer_form,
    argument,
    require,
    valid,
)


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS terminal_requests(
            stamp TEXT PRIMARY KEY, intent TEXT NOT NULL, op TEXT NOT NULL,
            id TEXT NOT NULL REFERENCES tasks_v2(id) ON DELETE CASCADE,
            node TEXT NOT NULL);
        CREATE TRIGGER IF NOT EXISTS terminal_retired AFTER DELETE ON terminal_requests
        BEGIN
            INSERT OR IGNORE INTO settings VALUES('removedTerminal:' || OLD.stamp,'true');
        END;
    """)


def lookup(store, stamp):
    require(not store.retired("removedTerminal", stamp), "missing")
    return store.db.execute(
        "SELECT intent,op,id,node FROM terminal_requests WHERE stamp=?", (stamp,)
    ).fetchone()


def receipt(row):
    _, op, key, node = row
    return {"accepted": True, "operation": op, "id": key, "node": node}


def validate_request(op, data):
    require(valid(REQUEST, data.get("request")), "request_id")
    if op == "receipt":
        require(set(data) == {"request"})
        return
    require(op in WRITES)
    if op == "new":
        require(set(data) == {"request", "project", "value", "provider"})
        require(valid(PROJECT, data["project"]))
        require(
            data["provider"] is None
            or isinstance(data["provider"], str)
            and data["provider"] in providers.PROFILES
        )
    else:
        require(set(data) == {"request", "id", "node", "value"})
        require(valid(ID, data["id"]) and (data["node"] == "" or valid(ID, data["node"])))
    if op == "answer":
        answer_form(data["value"])
    else:
        argument(data["value"], 12000)


def submit(app, limits, desc, data, acknowledge):
    from .directories import get

    settings = preferences.get(app.store)
    source = desc["root"]
    # No blind approval of direct tool access or of a different paid recipient.
    require(not requires_spec(limits, Path(source)), "spec")
    require(settings["route"] != "auto", "manual")
    chosen = settings["connectionId"]
    if chosen in providers.EXTERNAL or data["provider"] is not None:
        require(data["provider"] == chosen, "manual")
    app.submit(
        {
            "root": source,
            "mode": "analysis",
            "goal": data["value"],
            "connectionId": chosen,
            "projectKey": desc["key"],
            "policyVersion": desc["policy"],
            "directoryRevision": get(app.store, desc["key"])["revision"],
            "settingsRevision": settings["revision"],
        },
        acknowledge=acknowledge,
    )


def deliver(app, task, op, node, value, acknowledge):
    require(task["state"] != "planning" and not task.get("syncIntent"), "spec")
    active = task.get("focus", "")
    require(not node or node == active, "conflict")
    if op == "send":
        from .routing import recipient_stamp

        require(not task.get("question") or not node and conversation.planned(task), "question")
        conversation.enqueue(
            app,
            {
                "id": task["id"],
                "node": node,
                "revision": task["revision"],
                "text": value,
                "recipientStamp": recipient_stamp(task),
                "token": uuid.uuid4().hex,
            },
            acknowledge=acknowledge,
        )
        return
    form = task.get("question")
    require(
        node == active
        and form
        and not form["auto"]
        and form["id"] == value["id"]
        and task["revision"] == value["revision"]
        and task["state"] == "blocked",
        "conflict",
    )
    require(len(value["answers"]) == len(form["items"]), "answer")
    for question, reply in zip(form["items"], value["answers"]):
        choices = reply.get("choices", [])
        require(len(choices) <= 1 or question.get("multiSelect"), "answer")
        require(all(i < len(question.get("options", [])) for i in choices), "answer")
    app.control(
        task["id"],
        "answer",
        value["answers"],
        value["revision"],
        value["id"],
        generation=task["generation"],
        node=node,
        answer_token=uuid.uuid4().hex,
        acknowledge=acknowledge,
    )


def handle(app, op, data, limits, *, on_accept=None):
    """Called under the store mutex. A replay is resolved before checking an open question."""
    from .terminal_service import project, target

    store = app.store
    validate_request(op, data)
    stamp = digest(data["request"])
    encoded = json.dumps([op, data], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    intent = digest(encoded)
    row = lookup(store, stamp)
    if row:
        require(op == "receipt" or row[0] == intent, "conflict")
        target(store, row[2], row[3])
        return receipt(row)
    require(op != "receipt", "unknown")
    if on_accept is None:
        require(
            not store.db.execute("SELECT 1 FROM terminal_slots WHERE stamp=?", (stamp,)).fetchone(),
            "conflict",
        )
    require(not PRIVATE.search(encoded), "restricted")
    node = data.get("node", "")

    def acknowledge(db, key):
        db.execute(
            "INSERT INTO terminal_requests(stamp,intent,op,id,node) VALUES(?,?,?,?,?)",
            (stamp, intent, op, key, node),
        )
        if on_accept is not None:
            on_accept(db, key)

    try:
        if op == "new":
            desc = project(store, data["project"])
            submit(app, limits, desc, data, acknowledge)
        else:
            task, _ = target(store, data["id"], node)
            deliver(app, task, op, node, data["value"], acknowledge)
    except Block as exc:
        # A queued message can trigger a subsequent coordinator step. Its
        # independent failure must not make a committed message appear rejected.
        recorded = lookup(store, stamp)
        if recorded:
            return receipt(recorded)
        from .workspace import error_code

        code = {
            "secret": "restricted",
            "spec": "spec",
            "input": "input",
            "busy": "conflict",
            "stale": "conflict",
        }.get(error_code(str(exc)), "policy")
        raise Fault(code) from None
    recorded = lookup(store, stamp)
    require(recorded, "unknown")
    return receipt(recorded)
