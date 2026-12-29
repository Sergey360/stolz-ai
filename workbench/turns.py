"""Small durable fences for a single author turn. No prompts or credentials."""

import time

from . import window
from .giga import wire
from .paths import Block, digest


def identity(t):
    return digest(wire([
        window.binding(t), t.get("workspace"), t["root_id"], t["revision"],
        (t.get("reviewStep") or {}).get("id"),
    ]))


def start(t, limits, role="author"):
    previous = t.get("turn") or {}
    if role == "author" and (t.get("reviewStep") or {}).get("state") == "returned":
        role = "repair"
    t["turn"] = dict(
        phase="starting", role=role, at=time.time(), step=t["steps"] + 1,
        generation=t["generation"], revision=t["revision"], node=t.get("focus", ""),
        binding=identity(t), limit=limits["turnSeconds"], slow=False,
        followup=bool(t.get("resumeTurn")), last=previous.get("last"),
    )


def phase(t, name, confirmed=None):
    item = t.get("turn")
    if item is None:
        return
    item.update(phase=name, at=time.time(), slow=False)
    if name in ("sending", "received", "ready", "checking"):
        item["binding"] = identity(t)
    if confirmed:
        item["last"] = dict(kind=confirmed, step=t["steps"])


def public(t, limits):
    item = t.get("turn")
    if not item:
        return None
    data = {k: item[k] for k in ("phase", "role", "step", "at", "limit", "last", "slow", "followup")}
    data["remaining"] = max(0, limits["maxRestarts"] - t["restarts"])
    data["used"] = t["restarts"]
    data["resuming"] = bool(t.get("resumeTurn"))
    data["checkOnly"] = bool(t.get("pendingCheck"))
    data["checkUnknown"] = bool(t.get("checkRunning"))
    return data


def monitor(app, t, guard):
    """Report one slow wait per phase without changing the transport deadline."""
    marker = None
    since = 0

    def check():
        nonlocal marker, since
        guard()
        item = t.get("turn")
        if not item or item["phase"] not in ("starting", "sending") or item["slow"]:
            return
        now = time.monotonic()
        current = (item["step"], item["phase"])
        if marker != current:
            marker, since = current, now
        elif now - since >= item["limit"] * 0.75:
            with app.store.mutex:
                app.guard(t)
                item["slow"] = True
                app.store.save(t, "waiting", "Жду ответ. Повторный запрос не отправлялся.")

    return check


def uncertain(t):
    return bool(t.get("checkRunning") or t.get("turnUnknown"))


def clear(t):
    t.pop("pendingCheck", None)
    t.pop("resumeTurn", None)


def protected(t):
    from . import conversation

    return bool(
        t.get("inflight") or t.get("syncIntent") or t.get("nativePending")
        or t.get("packageIntent") or t.get("question") or t.get("formatCorrection")
        or conversation.uncertain(t) or window.uncertain(t)
        or uncertain(t) or t.get("pendingCheck")
        or (t.get("reviewStep") or {}).get("state") in ("sending", "ready", "held")
    )


def progress(t):
    """Only material facts can renew an interrupted turn, never a new error text."""
    step = t.get("reviewStep") or {}
    return digest(wire([
        t["revision"], t.get("focus", ""), sorted(t["reads"].items()),
        sorted(t["modified"].items()), bool(t["proofs"]),
        step.get("id"), step.get("state"),
    ]))


def eligible(t):
    """A follow-up asks for a fresh observation, not delivery of the lost message."""
    item = t.get("turn") or {}
    return bool(
        t["route"] in ("cli", "acp")
        and not t.get("agentProfile")
        and item.get("phase") == "sending"
        and item.get("role") in ("author", "repair")
        and not item.get("followup") and not t.get("resumeTurn")
        and item.get("generation") == t["generation"]
        and item.get("revision") == t["revision"]
        and item.get("node") == t.get("focus", "")
        and t.get("session") and item.get("binding") == identity(t)
        and not protected(t) and not t.get("delivery")
        and progress(t) not in t.get("interruptedAt", ())
    )


def continue_from(t, *, charged=False):
    item = t["turn"]
    anchor = progress(t)
    t.setdefault("interruptedAt", []).append(anchor)
    t["resumeTurn"] = dict(
        binding=item["binding"], step=item["step"], progress=anchor, charged=charged,
    )
    phase(t, "resuming")


def check_resume(app, t):
    plan = t.get("resumeTurn")
    if not plan:
        return
    if (not t.get("session") or identity(t) != plan["binding"]
            or progress(t) != plan["progress"]):
        raise Block("Для продолжения нужен подтверждённый исходный диалог.")
    app.store.check_owner(t, t["session"], required=True)


def unknown(t):
    t["turnUnknown"] = True
    phase(t, "unknown")
    return "Ответ не подтверждён. Сверьте последствия перед новым поручением."


def record_reply(app, t, action=None, *, direct=False):
    """The stage, inbox and final result share one SQLite commit."""
    from . import conversation, packets
    from .operations import FIELDS
    from .paths import clean

    with app.store.mutex:
        app.guard(t)
        phase(t, "received", "reply")
        receipt = ("reply", "Получен ответ исполнителя")
        if direct:
            prepare_check(app, t, "direct", save=False)
        elif action and action["op"] in ("finish", "verify"):
            op = action["op"]
            if set(action) == FIELDS[op] | {"op"}:
                text = clean(action["text"], 32000) if op == "finish" else ""
                if op == "finish" and (t.get("scopeChoice") or t.get("withoutSpec")):
                    t["result"] = action["text"]
                prepare_check(app, t, op, text, save=False)
        if t.get("pendingCheck"):
            receipt = ("check", "Ответ получен. Осталось проверить результат.")
        if t.get("packageIntent"):
            packets.delivered(app, t, save=False)
            receipt = ("delivery", "Получен ответ на поручение этапа")
        conversation.settle(app, t, receipt=receipt)


def prepare_check(app, t, op, text="", *, save=True):
    """Save a validated final answer before the checker has any opportunity to run."""
    from .operations import snapshot

    if t["route"] == "manual" and op not in ("integrate", "retry"):
        return
    t["pendingCheck"] = dict(
        op=op, text=text, binding=identity(t), snapshot=snapshot(t),
    )
    if op in ("integrate", "retry"):
        phase(t, "ready")
        app.save(t, "check", "Результат сохранён для проверки.")
    else:
        phase(t, "ready", "reply")
        if save:
            app.save(t, "check", "Ответ получен. Осталось проверить результат.")


def start_check(app, t):
    from . import conversation
    from .operations import check_snapshot, snapshot
    from .profile import validate

    with app.store.mutex:
        app.guard(t)
        conversation.yield_to_queue(app, t)
        validate(app.home, t, "verify")
        check_snapshot(t)
        saved = t.get("pendingCheck")
        if saved and (saved["binding"] != identity(t) or saved["snapshot"] != snapshot(t)):
            raise Block("Ответ относится к прежнему состоянию. Сверьте изменения.")
        if t.get("checkRunning"):
            raise Block("Исход проверки неизвестен. Сначала сверьте последствия.")
        phase(t, "checking")
        app.store.save(t, "check", "Проверяю текущую версию результата.")


def external(app, t):
    """Fence only the external command, after validation and before process creation."""
    from . import conversation
    from .operations import check_snapshot
    from .profile import validate

    with app.store.mutex:
        app.guard(t)
        conversation.yield_to_queue(app, t)
        validate(app.home, t, "verify")
        check_snapshot(t)
        if t.get("checkRunning"):
            raise Block("Внешняя проверка уже начата.")
        t["checkRunning"] = True
        app.store.save(t, "intent", "Подготовлен запуск внешней проверки.")


def finish_check(t, proof):
    t.pop("pendingCheck", None)
    t.pop("checkRunning", None)
    phase(t, "verified" if proof.get("ok") else "failed",
          "check" if proof.get("ok") else None)
