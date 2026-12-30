"""Exactly one local acceptance per message. A receipt is not a second send."""

import re
import time

from . import memo, research, planning
from .paths import Block, clean
from .runner import Stop

INBOX = "SELECT token,id,node,rev,payload,state,at FROM inbox "


def receipt(row):
    return dict(zip(("token", "id", "node", "revision", "text", "state", "at"), row))


def find(store, token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{12,96}", token):
        raise Block("Нужен уникальный ключ сообщения")
    with store.mutex:
        row = store.db.execute(INBOX + "WHERE token=?", (token,)).fetchone()
        return receipt(row) if row else None


def pending(store, t, *, queued_only=False):
    with store.mutex:
        where = (
            "state='queued'"
            if queued_only
            else "state IN ('queued','prepared','sending','uncertain')"
        )
        return [
            receipt(row)
            for row in store.db.execute(
                INBOX + "WHERE id=? AND " + where + " ORDER BY seq", (t["id"],)
            )
        ]


def check_target(t, data):
    if data.get("revision") != t["revision"] or data.get("node", "") not in (
        "",
        t.get("focus", ""),
    ):
        raise Block("Сообщение относится к другому ходу или этапу. Проверьте адресата.")


def enqueue(app, data, *, material=False, acknowledge=None):
    from .api_steps import PREFIX

    store = app.store
    token = data.get("token")
    if not isinstance(token, str) or token.startswith(PREFIX) != material:
        raise Block("Недопустимый ключ сообщения.")
    with store.mutex:
        t = store.get(data["id"])
        text = clean(data["text"], 12000)
        prior = find(store, token)
        if prior:
            if (prior["id"], prior["node"], prior["revision"], prior["text"]) != (
                t["id"],
                data.get("node", ""),
                data["revision"],
                text,
            ):
                raise Block("Ключ сообщения уже использован для другого запроса")
            return prior
        check_target(t, data)
        from .profile import validate
        from .routing import recipient_stamp

        # A stored material has its own verified target. Ordinary replies must address
        # the same participants the sender saw. Resolve a lost acknowledgement above.
        if not material and data.get("recipientStamp", "") != recipient_stamp(t):
            raise Block("В другом окне изменились исполнители. Проверьте адресата перед отправкой.")

        validate(app.home, t, "read")
        if t.get("studioReservation"):
            raise Block("Сначала завершите видеозаказ в сценарии. Сообщение можно оставить в черновике.")
        if t["state"] == "planning":
            raise Block("Сначала выберите изменение OpenSpec. Сообщение можно оставить в черновике.")
        if t.get("syncIntent"):
            raise Block("Сначала сверьте прерванную отметку OpenSpec")
        if t.get("released") or t["state"] == "cancelled" or t.get("exerciseKind"):
            raise Block("Разговор доступен только для чтения")
        to_coordinator = not data.get("node") and planned(t)
        if data.get("questionId") or t.get("question") and not to_coordinator:
            raise Block("Используйте форму ответа на актуальный вопрос")
        if (
            len(pending(store, t))
            + len((planning.root(t) if to_coordinator else t)["decisions"])
            >= 100
        ):
            raise Block(
                "Исчерпан лимит сообщений. Сохраните изменения и уточните объём."
            )
        row = (
            token,
            t["id"],
            data.get("node", ""),
            t["revision"],
            text,
            "queued",
            time.time(),
        )
        if t["state"] in ("done", "review") or t.get("handoffWait"):
            t.update(
                beforeInbox=True, previousState=t["state"], previousReason=t["reason"]
            )
            t.update(state="manual" if t["route"] == "manual" else "queued", reason="")
        store.save(
            t,
            "queued",
            "Сообщение ожидает передачи",
            event_node=data.get("node", ""),
            acknowledge=acknowledge,
            mutation=lambda db: db.execute(
                "INSERT INTO inbox(token,id,node,rev,payload,state,at) VALUES (?,?,?,?,?,?,?)",
                row,
            ),
        )
        if to_coordinator and t["state"] != "running" and coordinate(store, t):
            app.wake.set()
            return find(store, token)
        app.wake.set()
        return receipt(row)


def lookup(store, data):
    row = find(store, data.get("token"))
    if row and row["id"] != data["id"]:
        raise Block("Ключ относится к другому разговору")
    return row


def withdraw(app, data):
    store = app.store
    with store.mutex:
        t = store.get(data["id"])
        row = lookup(store, data)
        if not row or row["state"] != "queued":
            raise Block("Передача уже начата или сообщение недоступно")
        check_target(t, data)
        if row["node"] != data.get("node", ""):
            raise Block("Проверьте адресата сообщения")
        if len(pending(store, t)) == 1 and t.pop("beforeInbox", None):
            t.update(state=t.pop("previousState"), reason=t.pop("previousReason"))
        store.save(
            t,
            "control",
            "Сообщение отозвано",
            mutation=lambda db: db.execute(
                "UPDATE inbox SET state='withdrawn' WHERE token=? AND state='queued'",
                (row["token"],),
            ),
        )
        return dict(row, state="withdrawn")


def withdraw_decision(app, data):
    """Retire an accepted instruction without removing its source from the local history."""
    from .profile import validate

    with app.store.mutex:
        t = app.store.get(data["id"])
        check_target(t, data)
        if (
            t["id"] in app.active
            or t["state"] in ("running", "queued", "cancelled")
            or t.get("released")
            or t.get("exerciseKind")
            or pending(app.store, t)
            or data.get("generation") != t["generation"]
            or t.get("nativePending")
            or t.get("turnUnknown") or t.get("checkRunning")
            or t["inflight"]
            or t.get("syncIntent")
            or t.get("delivery")
            or t.get("packageIntent")
            or t.get("pendingSources")
        ):
            raise Block("Дождитесь безопасной границы для отзыва решения")
        validate(app.home, t)
        coordinator = not data.get("node") and planned(t)
        owner = planning.root(t) if coordinator else t
        index = data.get("index")
        retired = owner.setdefault("withdrawnDecisions", {})
        if (
            type(index) is not int
            or not 0 <= index < len(owner["decisions"])
            or str(index) in retired
            or owner["decisions"][index] != data.get("decision")
        ):
            raise Block("Указанное решение уже отозвано или не совпадает с текущим")
        replacement = clean(data["reason"], 2000)
        app.store.archive(t)
        retired[str(index)] = replacement
        for row in owner.get("decisionLog", []):
            if row["decision"] == index:
                row["withdrawn"] = True
        owner["proofs"] = []
        owner["result"] = ""
        revise_candidate(t)
        advance(t)
        for dialog in (t, owner):
            progress = dialog.get("progress", {})
            progress.pop("previous", None)
            progress["events"] = [
                e for e in progress.get("events", []) if e["kind"] != "decision"
            ]
        if coordinator:
            p = planning.plan(t)
            p.update(status="draft", needsReview=True)
            for entry in p["items"]:
                if entry["state"] == "verified":
                    entry.update(state="stale", outdated="root")
            planning.record(t, "withdraw-decision")
        if t.get("question"):
            t["question"].update(auto=False)
        t.update(
            generation=t["generation"] + 1,
            state="blocked" if t.get("question") else "paused",
            reason="Решение отозвано. Проверьте актуальные условия перед продолжением.",
        )
        app.store.save(
            t,
            "decision",
            "Отозвано решение " + str(index + 1) + ". " + replacement,
            event_node=data.get("node", ""),
        )
        return dict(state=t["state"], revision=t["revision"])


def update_state(t, state):
    tokens = t["delivery"]["tokens"]

    def update(db):
        for token in tokens:
            changed = db.execute(
                "UPDATE inbox SET state=? WHERE token=? AND id=?",
                (state, token, t["id"]),
            ).rowcount
            if changed != 1:
                raise Block("Не удалось установить результат передачи сообщения")

    return update


def advance(t):
    research.abandon(t)
    memo.advance(t)
    t.setdefault("sessionRevision", t["revision"])
    t["revision"] += 1
    t.update(result="", proofs=[], memory=[], prior="", repeat=0, answerVersion=None)
    t.pop("promptNotice", None)
    if t.get("window"):
        t["window"].pop("notice", None)


def planned(t):
    p = t.get("plan") or {}
    return bool(p.get("items")) and p.get("status") != "declined"


def revise_candidate(t):
    from . import review_inputs, turns

    turns.clear(t)
    if not t.pop("reviewBaselineChanged", False):
        review_inputs.advance_baseline(t)
    t.pop("reviewStep", None)
    t.pop("formatCorrection", None)
    t.pop("verifyOnly", None)
    if not t.get("focus"):
        return
    row = planning.current(t)
    if row["state"] == "review":
        row.setdefault("receipts", []).append(row.get("evidence", {}))
        row.pop("candidate", None)
        row.update(state="running", evidence={})


def coordinate(store, t):
    """The root planner is local. Accept root input without borrowing a child session.

    Invoked under the store mutex at a safe boundary. Child replies remain addressed
    to the child, and an outstanding question is never consumed by a root message.
    """
    if (
        not planned(t)
        or t["state"] == "cancelled"
        or t.get("nativePending")
        or t["inflight"]
        or t.get("packageIntent")
        or t.get("checkRunning")
        or t.get("turnUnknown")
        or uncertain(t)
    ):
        return False
    from .api_steps import PREFIX

    rows = [r for r in pending(store, t, queued_only=True)
            if not r["node"] and not r["token"].startswith(PREFIX)]
    if not rows:
        return False
    root = planning.root(t)
    p = planning.plan(t)
    store.archive(t)
    if t.get("focus"):
        root["proofs"] = []
        root["result"] = ""
    revise_candidate(t)
    advance(t)
    root["decisions"].extend(r["text"] for r in rows)
    for k in ("beforeInbox", "previousState", "previousReason"):
        t.pop(k, None)
    if t.get("question"):
        t["question"]["auto"] = False
        t["question"].pop("evidence", None)
    # A new unscoped instruction may affect any previously accepted observation.
    # Preserve the records, and let the owner decide how to resume affected work.
    for entry in p["items"]:
        if entry["state"] == "verified":
            entry.update(state="stale", outdated="root")
    planning.clear_inputs(t)
    p.update(needsReview=True, status="draft")
    planning.record(t, "root-message", "owner")
    t.update(
        generation=t["generation"] + 1,
        state="blocked" if t.get("question") else "paused",
        reason="Корень получил уточнение. Проверьте план до следующего действия.",
    )

    def accept(db):
        for row in rows:
            changed = db.execute(
                "UPDATE inbox SET state='delivered' WHERE token=? AND id=? AND state='queued'",
                (row["token"], t["id"]),
            ).rowcount
            if changed != 1:
                raise Block("Не подтверждена передача сообщения корневой задаче")

    store.save(
        t, "user", "\n\n".join(r["text"] for r in rows), mutation=accept, event_node=""
    )
    return True


def boundary(app, t):
    with app.store.mutex:
        app.guard(t)
        if coordinate(app.store, t):
            raise Stop()


def prepare(app, t):
    """Run only between turns, under the same mutex that serializes permission grants."""
    store = app.store
    with store.mutex:
        boundary(app, t)
        if (
            t.get("question")
            or t.get("delivery")
            or t.get("nativePending")
            or t["inflight"]
        ):
            return
        batch = pending(store, t, queued_only=True)
        if not batch:
            return
        if any(m["node"] and m["node"] != t.get("focus", "") for m in batch):
            raise Block("Сообщение ожидает исходного этапа")
        from .api_steps import anchor

        attachment = app.api_steps.prepare_return(t, batch)
        store.archive(t)
        revise_candidate(t)
        advance(t)
        for k in ("beforeInbox", "previousState", "previousReason"):
            t.pop(k, None)
        t["delivery"] = dict(phase="prepared", tokens=[m["token"] for m in batch])
        if attachment:
            t["delivery"]["material"] = dict(
                step=attachment, generation=t["generation"], anchor=anchor(t),
            )
        else:
            start = len(t["decisions"])
            t["decisions"].extend(item["text"] for item in batch)
            if t.get("withoutSpec"):
                # The range belongs to this dialogue epoch. Keep the text only once,
                # separate from later answers, retries and material from other models.
                t["progress"]["userTurn"] = [start, len(t["decisions"])]
        store.save(
            t,
            "delivery" if attachment else "user",
            "\n\n".join(m["text"] for m in batch),
            mutation=update_state(t, "prepared"),
        )
        if t["route"] == "manual":
            settle(app, t)


def begin_send(app, t):
    with app.store.mutex:
        app.guard(t)
        if t.get("delivery"):
            if t["delivery"]["phase"] != "prepared":
                raise Block("Передача уже начата. Повтор отключён.")
            t["delivery"]["phase"] = "sending"
            app.store.save(
                t,
                "intent",
                "Начата передача сообщения",
                mutation=update_state(t, "sending"),
            )


def settle(app, t, *, receipt=None):
    with app.store.mutex:
        app.guard(t)
        if t.get("delivery"):
            update = update_state(t, "delivered")
            t.pop("delivery")
            app.store.save(t, "delivery", "Сообщение доставлено", mutation=update)
        elif receipt:
            app.store.save(t, *receipt)


def uncertain(t):
    return (t.get("delivery") or {}).get("phase") in ("sending", "uncertain")


def stop_unknown(store, t, kind, message):
    update = None
    if uncertain(t):
        t["delivery"]["phase"] = "uncertain"
        update = update_state(t, "uncertain")
    if update:
        store.save(t, kind, message, mutation=update)
    else:
        store.save(t, kind, message)


def yield_to_queue(app, t):
    """An earlier accepted message vetoes the next operation of the previous turn."""
    with app.store.mutex:
        boundary(app, t)
        if not t.get("question") and pending(app.store, t, queued_only=True):
            if t.get("nativePending") or uncertain(t) or t["inflight"]:
                raise Block("Сначала сверьте последствия уже начатого действия")
            if (t.get("reviewStep") or {}).get("state") == "sending":
                # If the owner withdraws this message later, never replay the request.
                from . import review

                review.hold(t, review.UNKNOWN)
            t.update(state="manual" if t["route"] == "manual" else "queued", reason="")
            app.store.save(t, "control", "Следующий ход учтёт новое сообщение")
            app.wake.set()
            raise Stop()
