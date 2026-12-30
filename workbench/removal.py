"""Remove a local record without opening a project or changing external work."""

import re
import shutil
import sqlite3
import stat
from pathlib import Path

from . import conversation, planning, resources, stages, turns, window
from .giga import wire
from .paths import Block, digest

KEY = re.compile(r"[a-f0-9]{32}")
UNKNOWN = re.compile(r"pending-send-(?:edited-)?([a-f0-9]{32})")


def identity(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise Block("Проверьте адрес задачи или подзадачи")
    return value


def preview(app, data):
    with app.store.mutex:
        return inspect(app, data)[0]


def reason(app, task, row, consumers, drafts, steps):
    store = app.store
    key = task["id"]
    if (
        key in app.active
        or task["state"] in ("running", "queued")
        or any(
            state in ("sending", "connecting") or step in app.api_steps.calls
            for step, state in steps
        )
    ):
        return "removeBusy"
    if (
        task.get("syncIntent")
        or task.get("packageIntent")
        or task.get("inflight")
        or task.get("nativePending")
        or window.uncertain(task)
        or turns.uncertain(task)
        or conversation.uncertain(task)
        or (task.get("turn") or {}).get("phase") == "sending"
        or any(state == "unknown" for _, state in steps)
    ):
        return "removeUnknown"
    if (
        task.get("pendingCheck")
        or task.get("resumeTurn")
        or (task.get("reviewStep") or {}).get("state")
        in ("ready", "sending", "returned")
    ):
        return "removeReview"
    if task.get("delivery") or conversation.pending(store, task):
        return "removePending"
    for address, _, token in drafts:
        # A question reply is bound to the exact question, never a later one.
        # After its closure even a delayed answer is rejected by Engine.control.
        field = address.rsplit(":", 1)[-1]
        if KEY.fullmatch(field) and (task.get("question") or {}).get("id") != field:
            continue
        match = UNKNOWN.fullmatch(token or "")
        if match and not conversation.find(store, match[1]):
            return "removeReceipt"
    if not row:
        if task.get("feature") and not task.get("released"):
            return "removeTree"
        if store.db.execute(
            "SELECT 1 FROM feature_trees WHERE id=? AND phase!='released'", (key,)
        ).fetchone():
            return "removeTree"
        return ""
    if task.get("exerciseKind") or task.get("released"):
        return "removeReadOnly"
    if consumers:
        return "removeConsumers"
    if task.get("focus") and task["focus"] != row["id"]:
        return "removeOther"
    if (task.get("question") and not task.get("focus")) or (
        task["state"] != "cancelled"
        and (task.get("reviewStep") or {}).get("state") == "held"
    ):
        return "removePending"
    return ""


def inspect(app, data):
    store = app.store
    key = identity(data["id"])
    node = data.get("node", "")
    if node != "":
        identity(node)
    task = store.get(key)
    parent = task.get("parent") or task
    plan = task.get("plan") or {}
    items = plan.get("items", [])
    row = planning.item(task, node) if node else None
    consumers = [item["title"] for item in items if node and node in item["after"]]
    prefix = "task:" + key + ":" + (node + ":" if node else "")
    drafts = store.db.execute(
        "SELECT address,rev,request FROM drafts WHERE address LIKE ? ORDER BY address",
        (prefix + "%",),
    ).fetchall()
    steps = store.db.execute(
        "SELECT step,state FROM api_steps WHERE task=? ORDER BY step", (key,)
    ).fetchall()
    started = bool(
        row
        and (
            task.get("focus") == node
            or row.get("attempt")
            or row.get("dialog")
            or row.get("candidate")
            or row.get("packageAttempts")
        )
    )
    refusal = reason(app, task, row, consumers, drafts, steps)
    project = (task.get("feature") or {}).get("source", task["root"])
    result = {
        "id": key,
        "node": node,
        "title": (row["title"] if row else parent["goal"])[:512],
        "project": Path(project).name or project,
        "root": project,
        "consumers": consumers,
        "obligations": len(row["dod"]) if row else 0,
        "stages": len(items),
        "historyChoice": started,
        "reason": refusal,
        "state": task["state"],
        "linked": bool(task.get("change")),
        "question": bool(task.get("question")),
    }
    if not row and (group := app.initiatives.summary(key)):
        result["initiative"] = group
    if not refusal:
        # The signed-in local UI names the precise subject. Confirmations expire
        # on restart or any change to the task, plan, API calls or drafts.
        result["token"] = digest(
            wire(
                [
                    store.epoch,
                    store.setting("profileId"),
                    result,
                    task["updated"],
                    task["revision"],
                    task["generation"],
                    task.get("focus", ""),
                    plan.get("revision"),
                    drafts,
                    steps,
                ]
            )
        )
    return result, task, row


def forget_stage(store, task, row, erase):
    key, node = task["id"], row["id"]
    plan = task["plan"]
    cancelled = task["state"] == "cancelled"
    planning.remember_external_targets(task)
    if task.get("focus"):
        stages.suspend(task, "cancelled")
    if not erase:
        plan.setdefault("retired", []).append(row)
    plan["items"].remove(row)
    store.archive(task)
    turns.clear(task)
    for key_to_clear in (
        "reviewStep",
        "formatCorrection",
        "verifyOnly",
        "beforeInbox",
        "previousState",
        "previousReason",
    ):
        task.pop(key_to_clear, None)
    task["revision"] += 1
    task["generation"] += 1
    task.update(
        proofs=[], result="", reason="", state="cancelled" if cancelled else "paused"
    )
    if plan["items"]:
        plan.update(status="draft", examined=True)
        if not cancelled:
            task["reason"] = "Проверьте обновлённый план подзадач"
    else:
        plan.update(status="declined", examined=True, needsReview=False)
        task["split"] = "manual"
        if not cancelled:
            task["reason"] = "Продолжите диалог с корневой задачей"
    planning.record(task, "remove", node=node)

    def clean(db):
        db.execute(
            "DELETE FROM drafts WHERE address LIKE ?",
            ("task:" + key + ":" + node + ":%",),
        )
        db.execute("DELETE FROM answer_receipts WHERE id=? AND node=?", (key, node))
        db.execute("DELETE FROM terminal_requests WHERE id=? AND node=?", (key, node))
        if erase:
            for table in ("history", "results", "inbox"):
                db.execute(
                    "DELETE FROM " + table + " WHERE id=? AND node=?", (key, node)
                )
            db.execute(
                "DELETE FROM api_steps WHERE task=? AND json_extract(body,'$.node')=?",
                (key, node),
            )

    store.save(
        task, "plan", "Подзадача удалена из плана", mutation=clean, event_node=""
    )


def clean_session(home, key, node):
    """Only controller-owned scratch space. Follow neither links nor junctions."""
    path = home
    for part in ("sessions", key, node):
        if not part:
            break
        path = path / part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return True
        if not stat.S_ISDIR(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return False
    if path.resolve(strict=True) != path:
        return False
    shutil.rmtree(path)
    return True


def confirm(app, data):
    with app.store.mutex:
        result, task, row = inspect(app, data)
        if result["reason"]:
            raise Block("Удаление недоступно. Проверьте состояние задачи.")
        if data.get("token") != result["token"]:
            raise Block(
                "Задача или черновик изменились. Откройте подтверждение заново."
            )
        history = data.get("history")
        if history != "delete" and not (result["historyChoice"] and history == "keep"):
            raise Block("Подтвердите выбор истории")
        key, node = result["id"], result["node"]
        warning = False
        if row:
            forget_stage(app.store, task, row, history == "delete")
        else:
            warning = not app.store.remove(task)
            app.waiting.pop(key, None)
            # A committed removal is terminal. Recovery can release a reservation
            # even if this process stops between the two independent databases.
            task["state"] = "cancelled"
        try:
            resources.release_owner(app.home, task)
        except (Block, OSError, sqlite3.Error):
            # recover() uses the durable tombstone on the next service start.
            warning = True
        app.wake.set()
        if history == "delete":
            try:
                warning |= not clean_session(app.home, key, node)
            except OSError:
                warning = True
        return {"id": key, "node": node, "removed": True, "cleanupWarning": warning}
