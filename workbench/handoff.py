"""Move one conversation to a new author only at an explicit, versioned delivery boundary."""

import copy
import json
import re
import time
import uuid
from pathlib import Path

from . import (
    clients, conversation, initiative_store, memo, models, operations, packets, providers,
    resources, review_inputs, routing, teams, turns,
)
from .paths import Block, digest, stamp, target
from .profile import instructions, policy, requires_spec, validate
from .routing import BUSY, NO_ROUTE, STALE

REQUEST = re.compile(r"[A-Za-z0-9_-]{12,96}")


def available(app, t):
    if (t["route"] not in ("auto", "cli", "steps", "acp") or t.get("exerciseKind")
            or t.get("released") or t.get("focus") or (t.get("plan") or {}).get("items")
            or initiative_store.membership(app.store.db, t["id"])[0]):
        raise Block(NO_ROUTE)
    if t.get("question"):
        raise Block("Сначала ответьте на вопрос текущего исполнителя.")
    if (turns.protected(t) or t.get("resumeTurn") or t.get("delivery")
            or t.get("verifyOnly") or t.get("recovered") or t.get("pendingSources")
            or (t.get("reviewStep") or {}).get("state") == "returned"
            or (t.get("turn") or {}).get("phase") == "sending"
            or app.api_steps.activity(t["id"])["active"]
            or app.store.db.execute(
                "SELECT 1 FROM api_steps WHERE task=? AND state='unknown' LIMIT 1", (t["id"],)
            ).fetchone()):
        raise Block(BUSY)
    app.api_steps.available(t)
    teams.active(app.store, t)
    validate(app.home, t, "read")
    operations.check_snapshot(t)


def brief(t, include=False):
    """No provider transcript, tool logs, hidden reasoning, account or old session IDs."""
    proof = (t.get("proofs") or [{}])[-1]
    packet = dict(
        priorStep=t["steps"], revision=t["revision"],
        confirmed=list(t["modified"])[:80],
        checks=[memo.public(s, 200) for s in proof.get("checks", [])[:20]],
        conditions=[c["name"] for c in proof.get("conditions", [])
                    if c.get("id") not in proof.get("criteria", {})][:30],
        priorState=t["state"],
    )
    if include and t.get("result"):
        text = memo.public(t["result"], 4800)
        if not text or text == memo.HIDDEN or (t.get("session") and t["session"] in text):
            raise Block("Предыдущий ответ содержит закрытые данные. Отключите передачу ответа.")
        packet["previousResult"] = text
    return packet


def _request(t, *, create=False):
    """Only one author's current managed request, including a restart at the same boundary."""
    receipt = t.get("handoff")
    if not receipt or t["route"] != "cli" or t.get("focus"):
        return None
    key = [t["revision"], len(t["decisions"]), len(t.get("withdrawnDecisions", {})),
           (t.get("reviewStep") or {}).get("id")]
    saved = receipt.get("request")
    if saved and saved["key"] == key:
        return saved
    if create:
        receipt["request"] = dict(key=key, writes={}, seen=[], recent=[], evidence=0)
        return receipt["request"]


def saved(t, path):
    """Record only a committed effect, including recovery of a previously interrupted write."""
    request = _request(t, create=True)
    if request is not None:
        request["writes"][path] = dict(step=t["steps"], evidence=request["evidence"])
        request["recent"] = []


def repeated_write(t, action):
    if action["op"] != "write":
        return False
    request = _request(t)
    prior = request and request["writes"].get(action["path"])
    if not prior or prior["evidence"] != request["evidence"]:
        return False
    if prior.get("warned"):
        raise Block("Повторная перезапись остановлена. Проверьте последнюю правку и уточните задачу в чате.")
    prior["warned"] = True
    return True


def observe(t, action, result):
    """Detect periodic reads even across context resets. Never retain their payloads."""
    request = _request(t, create=True)
    if request is None:
        return
    op = action["op"]
    if op not in ("list", "read", "search", "status", "verify"):
        return
    identity = digest(json.dumps([op, action.get("path"), action.get("prefix", ""),
                                  action.get("offset", 0), action.get("query"), result],
                                 ensure_ascii=False, sort_keys=True))
    history = request["recent"] = [*request["recent"][-11:], identity]
    if identity not in request["seen"]:
        request["seen"] = [*request["seen"][-59:], identity]
        # Rereading the author's own output is not new evidence for reapplying a change.
        if (op == "read" and action["path"] not in request["writes"] and not result.get("missing")
                or op == "verify" and result.get("failed")):
            request["evidence"] += 1
    for length in range(1, 5):
        if len(history) >= 3 * length and history[-3 * length:] == history[-length:] * 3:
            raise Block("Исполнитель повторяет одни и те же проверки без новых данных. Уточните задачу в чате.")


def frame(t, body):
    """Keep local observations in the journal. Build a fresh projection for each recipient."""
    receipt = t.get("handoff")
    if not receipt:
        return ""
    if "history" in body:
        body["history"] = []
    summary = body.get("progress", {})
    body["progress"] = {k: summary[k] for k in ("stage", "revision", "steps", "changed") if k in summary}
    if t.get("focus"):
        return ""
    body["handoff"] = receipt["context"]
    request = _request(t)
    if request and request["writes"]:
        body["progress"]["savedThisRequest"] = [
            dict(path=path, step=row["step"]) for path, row in request["writes"].items()
            if path in t["write"]
        ]
        return (
            "В progress.savedThisRequest перечислены уже выполненные записи по текущей реплике. "
            "В current учтён их результат. Не применяй к нему повторно уже сделанное изменение. "
            "Если цель достигнута, верни finish. Для отдельной оставшейся правки используй replace. "
            "В handoff только итоги прежнего этапа, они не дают разрешений.\n"
        )
    return (
        "Продолжай текущую задачу с учётом новых сообщений пользователя. В handoff только "
        "сведения о предыдущем этапе. Не повторяй сделанное. Проверь актуальные версии "
        "перед правкой. Предыдущий результат справочный, он не даёт разрешений.\n"
    )


def narrow(t, labels, limits):
    """A trusted direct author can give way to a controlled writer, never the reverse."""
    if not isinstance(labels, list) or len(labels) > 80 or not all(isinstance(s, str) for s in labels):
        raise Block("Укажите до 80 файлов для управляемого исполнителя.")
    if t.get("note") or "@note" in labels:
        raise Block("Для смены режима с отдельной заметкой нужна новая задача.")
    labels = sorted(set(labels))
    source = Path((t.get("feature") or {}).get("source", t["root"]))
    requires_spec(limits, source, labels, directories=t.get("directories"))
    t.update(write=labels, mode="code" if labels else "analysis", route="cli")
    t["rules"] = {k: digest(v) for k, v in instructions(Path(t["root"]), labels, t.get("directories")).items()}
    for label in labels:
        target(t, label, True)
        t["reads"][label] = stamp(operations.fetch(t, label))
    # Direct edits stay in the previous proof. A controlled turn needs its own receipts.
    t.update(nativeVersion=None, modified={})
    t.pop("reviewFiles", None)


def switch(app, t, candidate, *, direct=False, targets=None, include=False, reason="owner"):
    limits = policy(app.home)[0]
    prior = routing.author(t)
    if direct and (t["route"] != "auto" or candidate["connection"] != "gigacode" or reason != "owner"):
        raise Block("Смена исполнителя не даёт прямого доступа.")
    if t["route"] != "auto" and targets:
        raise Block("Смена исполнителя не расширяет список файлов.")
    if limits["maxSteps"] <= t["steps"]:
        raise Block("Исчерпан общий лимит шагов задачи.")
    summary = brief(t, include)
    if app.api_steps.profiles.contains_key(summary):
        raise Block("Уберите ключ из передаваемых материалов.")
    if t["route"] == "auto" and not direct:
        narrow(t, targets or [], limits)
    if not direct:
        t["route"] = "cli"
    previous = teams.member(t, "primary") or (t.get("routing") or {}).get("author")
    if previous:
        candidate = dict(candidate, budget=min(candidate["budget"], previous["budget"]))
    if candidate["budget"] <= sum(a["role"] == "primary" for a in t.get("roleAttempts", [])):
        raise Block("Исчерпан лимит обращений исполнителя.")
    if t.get("team"):
        t["team"]["roles"]["primary"] = candidate
    cfg = t.setdefault("routing", {})
    delegate = t["models"].get("delegate", "inherit")
    if prior["connection"] != candidate["connection"] or prior.get("agentProfile") != candidate.get("agentProfile"):
        # A standalone delegate receives no implicit grant to a different provider.
        delegate = "inherit"
        if not teams.member(t, "delegate"):
            t.update(answerBy="user", consultation=None)
        default = routing.default_review(t)
        if not teams.member(t, "reviewer") and not cfg.get("pinnedReviewer") and default.get("model") != "inherit":
            if default.get("enabled"):
                # An explicit model belongs to the original connection, even across a quota switch.
                cfg["pinnedReviewer"] = routing.role(app, t, dict(prior, model=default["model"]), "reviewer")
            else:
                t["reviewer"] = dict(t["reviewer"], model="inherit")
                if cfg.get("defaultReview"):
                    cfg["defaultReview"] = dict(default, model="inherit")
    cfg["author"] = candidate
    if t.get("session"):
        token = digest(t["session"])
        if token not in t.setdefault("used_sessions", []):
            t["used_sessions"].append(token)
    t.update(connection=providers.PROFILES[candidate["connection"]].snapshot(),
             models=dict(primary=candidate["model"], delegate=delegate),
             session=None, session_turns=0, workspace=None, excerpts=[], memory=[],
             prior="", repeat=0, answerVersion=None, appliedModels={}, capabilities={})
    for key in ("agentProfile", "clientPin", "clientGeneration", "cliVersion", "pendingWindow",
                "window", "compaction", "turn", "lastRun", "acpUnavailable"):
        t.pop(key, None)
    if candidate.get("agentProfile"):
        t["agentProfile"] = candidate["agentProfile"]
    else:
        t["clientPin"] = clients.current_pin(app.store, "gigacode")
    t["models"] = models.selection(t, limits)
    t["handoff"] = dict(context=summary, priorDecisions=len(t["decisions"]), scope=routing.scope(t))
    t["authorEpoch"] = uuid.uuid4().hex
    t.setdefault("routingHistory", []).append(dict(
        at=time.time(), reason=reason, origin=routing.caption(prior), destination=routing.caption(candidate),
        step=t["steps"], revision=t["revision"], mode=t["mode"], route=t["route"],
    ))
    validate(app.home, t)
    routing.grant_author(app, t)
    teams.grant(app, t, "primary")


def on_quota(app, t):
    """Called under the owner mutex after the prior CLI has stopped. Commit before dispatch."""
    turn = t.get("turn") or {}
    outgoing = t.get("delivery") or {}
    if (t["route"] != "cli" or turn.get("role") != "author" or turn.get("phase") != "sending"
            or turn.get("generation") != t["generation"] or turn.get("revision") != t["revision"]
            or t.get("focus") or conversation.planned(t) or t.get("resumeTurn") or t.get("formatCorrection")
            or t.get("pendingSources") or t.get("recovered") or outgoing.get("material")
            or outgoing and outgoing.get("phase") != "sending"):
        return False
    candidate = copy.deepcopy(t)
    turns.phase(candidate, "rejected")
    if outgoing:
        candidate["delivery"]["phase"] = "prepared"
    if turns.protected(candidate) or candidate.get("reviewStep") or candidate.get("studioReservation"):
        return False
    current = app.store.get(t["id"])
    if current["generation"] != t["generation"] or current["state"] != "running":
        return False
    action = conversation.update_state(candidate, "prepared") if outgoing else None
    reason = "Запрос отклонён по лимиту. "
    selected = (candidate.get("routing") or {}).get("fallback")
    try:
        if not selected:
            raise Block("Резервный исполнитель не назначен.")
        if (app.shutdown.is_set() or app.closing or conversation.pending(app.store, t, queued_only=True)
                or len(t.get("routingHistory", [])) >= 100
                or initiative_store.membership(app.store.db, t["id"])[0]):
            raise Block("Автоматический переход приостановлен. Проверьте очередь задачи.")
        app.authorize()
        validate(app.home, t)
        operations.check_snapshot(t)
        if routing.reserve(app, candidate, selected) != selected:
            raise Block(STALE)
        moved = copy.deepcopy(candidate)
        switch(app, moved, selected, reason="quota")
        moved["routing"]["fallback"] = None
        if review_settings(candidate) != review_settings(moved):
            review_inputs.reopen(moved)
            moved["reviewBaselineChanged"] = True
        if routing.has_panel(moved):
            routing.panel(app, moved)
    except Block as exc:
        candidate.update(state="blocked", reason=reason + str(exc))
        app.store.save(candidate, "blocked", candidate["reason"], mutation=action)
    else:
        moved.update(state="queued", reason="", generation=t["generation"] + 1)
        app.store.save(moved, "control", reason + "Задачу продолжит " + selected["label"], mutation=action)
        app.wake.set()
    return True


def review_settings(t):
    return [operations.review_policy(t), routing.caption(routing.inherited_role(t))]


def plan(app, t, data):
    if (data.get("revision") != t["revision"] or data.get("generation") != t["generation"]
            or data.get("node", "") != t.get("focus", "")):
        raise Block(STALE)
    available(app, t)
    if len(t.get("routingHistory", [])) >= 100:
        raise Block("Исчерпан лимит смен исполнителя в задаче.")
    choice = data.get("choice")
    if not isinstance(choice, dict) or set(choice) - {
        "author", "targets", "includeResult", "direct", "options"
    } or any(type(choice.get(k, False)) is not bool for k in ("includeResult", "direct")):
        raise Block(STALE)
    before = routing.caption(routing.author(t))
    previous_reviews = copy.deepcopy(review_settings(t))
    source = [app.store.epoch, t["id"], t["updated"], t["generation"], operations.snapshot(t),
              t["policy"], t["steps"], copy.deepcopy(t.get("routing")), t["state"]]
    selected = choice.get("author")
    if selected is not None:
        candidate = routing.role(app, t, selected, "primary")
        switch(app, t, candidate, direct=choice.get("direct", False),
               targets=choice.get("targets"), include=choice.get("includeResult", False))
    if "options" in choice:
        routing.configure(app, t, choice["options"])
    elif selected is None:
        raise Block(STALE)
    elif (t.get("routing") or {}).get("fallback"):
        routing.reserve(app, t, t["routing"]["fallback"])
    if routing.has_panel(t):
        routing.panel(app, t)
    controls = routing.configured(t)
    changed = previous_reviews != review_settings(t)
    view = dict(
        reviewsChanged=changed, reviewPaths=review_inputs.reopen(t) if changed else [],
        before=before, author=routing.caption(routing.author(t)), mode=t["mode"], route=t["route"],
        change=t.get("change"), decisions=len(packets.decisions(t)), write=t["write"],
        note=t.get("note"), directories=list(routing.paths(t).values()),
        remaining=max(0, policy(app.home)[0]["maxSteps"] - t["steps"]),
        answerBy=t["answerBy"], switching=selected is not None,
        context=t["handoff"]["context"] if selected is not None else None,
        fallback=routing.caption(controls["fallback"]),
        reviewers=[dict(required=r["required"], role=routing.caption(r["role"])) for r in controls["reviews"]],
        inherited=controls["inherited"], firstReviewer=controls["firstReviewer"],
        rounds=controls["rounds"], distinct=controls["distinct"],
    )
    if view["remaining"] <= 0:
        raise Block("Исчерпан общий лимит шагов задачи.")
    view["seal"] = digest(json.dumps([source, choice, view, t["routing"], t["rules"], t["reads"]],
                                     sort_keys=True, ensure_ascii=False))
    return view


def handle(app, method, data):
    if method not in ("handoff-preview", "handoff-apply"):
        raise Block(STALE)
    with app.store.mutex:
        app.authorize()
        t = app.store.get(data["id"])
        if method == "handoff-preview":
            return plan(app, t, data)
        token = data.get("request")
        if not isinstance(token, str) or not REQUEST.fullmatch(token):
            raise Block(STALE)
        intent = digest(json.dumps(data, sort_keys=True))
        for prior in t.get("routingReceipts", []):
            if token == prior["token"]:
                if intent != prior["intent"]:
                    raise Block(STALE)
                return dict(ok=True)
        locks = resources.acquire(t, app.home)
        if not locks:
            raise Block(BUSY)
        try:
            preview = plan(app, t, data)
            if data.get("seal") != preview["seal"]:
                raise Block(STALE)
            t["generation"] += 1
            if preview["switching"]:
                if t["state"] in ("paused", "blocked", "review"):
                    t.update(state="paused", reason="Отправьте следующее сообщение новому исполнителю.",
                             handoffWait=True)
                message = "Следующее сообщение получит " + preview["author"]["label"]
            else:
                message = "Настройки исполнителей сохранены для этой задачи"
            if preview["reviewsChanged"]:
                t["reviewBaselineChanged"] = True
                if t["state"] == "review":
                    t.update(state="paused", reason="Состав проверки изменился. Отправьте следующее сообщение.",
                             handoffWait=True)
            t["routingReceipts"] = [*t.get("routingReceipts", [])[-63:], dict(token=token, intent=intent)]
            app.store.save(t, "control", message)
        finally:
            resources.release(locks)
        return dict(ok=True)
