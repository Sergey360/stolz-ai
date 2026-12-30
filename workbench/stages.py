"""Schedule a single root. Suspend the parent instead of nesting worker processes."""

import time

from . import conversation, memo, packets, planning, scope, turns, window
from .giga import wire
from .operations import check_snapshot, snapshot, verify
from .paths import Block, clean, digest
from .profile import policy, validate
from .runner import Stop

# Everything else (identity, feature, grants, step counts, assignment) belongs to the root.
DIALOG = (
    "goal",
    "required",
    "write",
    "note",
    "note_id",
    "mode",
    "rules",
    "reads",
    "modified",
    "memory",
    "result",
    "proofs",
    "reason",
    "last_fault",
    "session",
    "session_turns",
    "workspace",
    "sessionRevision",
    "handoff",
    "decisions",
    "progress",
    "prior",
    "repeat",
    "question",
    "appliedModels",
    "delegated",
    "decisionLog",
    "nativeVersion",
    "answerVersion",
    "diffs",
    "excerpts",
    "pendingSources",
    "capabilities",
    "window",
    "reduceInput",
    "checkpoint",
    "inputBytes",
    "compaction",
    "usefulSteps",
    "windowForecast",
    "compressRepeats",
    "observedCompression",
    "withdrawnDecisions",
    "cycles",
    "proofRound",
    "formatCorrection",
    "turn",
    "resumeTurn",
    "interruptedAt",
    "reviewStep",
    "reviewFiles",
)


def take(t):
    t.setdefault("sessionRevision", t["revision"])
    return {k: t.pop(k) for k in DIALOG if k in t}


def make_dialog(t, entry):
    from pathlib import Path
    from .profile import instructions

    parent = t["parent"]
    targets = entry["write"]
    mode = (
        "agent"
        if t["route"] == "auto"
        else "document"
        if "@note" in targets
        else "code"
        if targets
        else "analysis"
    )
    rules = {k: digest(v) for k, v in instructions(Path(t["root"]), targets, t.get("directories"), parent.get("note")).items()}
    if not rules.items() <= parent["rules"].items():
        raise Block("Правила изменились до старта подзадачи")
    return dict(
        goal=entry["goal"],
        required=[],
        write=targets,
        mode=mode,
        rules=rules,
        note=parent["note"] if "@note" in targets else "",
        note_id=parent["note_id"] if "@note" in targets else None,
        reads={k: parent["reads"][k] for k in targets},
        modified={},
        memory=[],
        result="",
        proofs=[],
        reason="",
        last_fault="",
        session=None,
        session_turns=0,
        workspace=None,
        decisions=[],
        prior="",
        repeat=0,
        question=None,
        cycles=0,
    )


def switch(t, entry):
    if (
        t.get("focus")
        or t.get("question")
        or t["inflight"]
        or t.get("nativePending")
        or t.get("delivery")
    ):
        raise Block("Другой этап ещё не завершил ход")
    t["parent"] = take(t)
    t["focus"] = entry["id"]
    t["revision"] += 1
    t.update(entry.pop("dialog", None) or make_dialog(t, entry))
    t["state"] = "queued" if t["route"] != "manual" else "manual"
    entry["state"] = "running"
    entry["attempt"] += 1
    entry["started"] = time.time()
    t["reason"] = ""


def suspend(t, status):
    entry = planning.current(t)
    if (
        not entry
        or t.get("nativePending")
        or t.get("inflight")
        or t.get("packageIntent")
    ):
        raise Block("Сначала сверьте последствия активного шага")
    entry["state"] = status
    entry["dialog"] = take(t)
    dialog = entry["dialog"]
    t.update(t.pop("parent"))
    t.pop("focus")
    t["revision"] += 1
    t["proofs"] = []
    t["reads"].update(dialog["reads"])
    t["modified"].update(dialog["modified"])
    t["diffs"] = [*t.get("diffs", []), *dialog.get("diffs", [])][-40:]
    if dialog.get("nativeVersion"):
        t["nativeVersion"] = dialog["nativeVersion"]
    for name in dialog["modified"]:
        t.setdefault("writers", {})[name] = entry["id"]
    invalidate(t)


def invalidate(t):
    """Keep earlier evidence, but make changes to its inputs or its dependencies visible."""
    p = planning.plan(t)
    changed = True
    while changed:
        changed = False
        for row in p["items"]:
            if row["state"] != "verified":
                continue
            inputs = row.get("reads", {})
            if (
                any(t["reads"].get(k) != v for k, v in inputs.items())
                or any(planning.item(t, k)["state"] != "verified" for k in row["after"])
                or (
                    row.get("nativeVersion")
                    and row["nativeVersion"] != t.get("nativeVersion")
                )
            ):
                row.update(state="stale", outdated="inputs")
                changed = True


def schedule(t, limits):
    if t.get("focus"):
        raise Block("Дождитесь освобождения рабочего дерева")
    p = planning.plan(t)
    if t["steps"] >= limits["maxSteps"]:
        raise Block("Исчерпан общий бюджет корневой задачи")
    invalidate(t)
    if p.get("needsReview"):
        t.update(state="paused", reason="После уточнения проверьте актуальность плана")
        return
    if any(entry["state"] == "stale" for entry in p["items"]):
        t.update(
            state="blocked", reason="Нужно обновить доказательства затронутого этапа"
        )
        return
    for entry in p["items"]:
        if planning.ready(t, entry) == "ready":
            if t["steps"] + 1 >= limits["maxSteps"]:
                t.update(
                    state="blocked", reason="Сохранён резерв для итоговой проверки"
                )
                return
            switch(t, entry)
            return
    checked = {
        c["id"] for e in p["items"] if e["state"] == "verified" for c in e["dod"]
    }
    if checked == set(planning.obligations(t, scope.index(t))) and checked:
        p["status"] = "integrating"
        t.update(state="queued", reason="")
    else:
        t.update(
            state="blocked",
            reason="Для завершения нужны все обязательства, зависимости и целевые среды",
        )


def start(app, t, limits):
    if not t["change"]:
        return
    p = planning.plan(t)
    if p.get("needsReview") or p["status"] == "draft" and p["items"]:
        raise Block("Сначала проверьте план после уточнения")
    if t.get("focus"):
        entry = planning.current(t)
        if (
            planning.outstanding(t, entry)
            or entry["dor"]["version"] != t["scopeChoice"]["version"]
        ):
            raise Block("Сначала подтвердите условия начала этапа")
        if entry["state"] != "running" or p["status"] != "approved":
            raise Block("Этап не назначен текущему исполнителю")
        if any(planning.item(t, k)["state"] != "verified" for k in entry["after"]):
            raise Block("Нет проверенного результата зависимости")
        if not t.get("pendingCheck") and t["steps"] + 1 >= limits["maxSteps"]:
            raise Block("Сохранён резерв для итоговой проверки")
        packets.select(t)
        return
    if p["status"] == "integrating":
        integrate(app, t, limits)
        raise Stop()
    if not p.get("examined"):
        planning.propose(t, scope.index(t))
    if p["status"] in ("proposed", "approved") and p["items"]:
        with app.store.mutex:
            app.guard(t)
            if p["status"] == "proposed":
                t.update(
                    state="paused",
                    reason="Проверьте предложенный план или продолжите одним диалогом",
                )
            else:
                schedule(t, limits)
            app.store.save(t, "plan", t["reason"] or "Назначена готовая подзадача")
        raise Stop()


def automatic_proof(t, raw, expected, criteria):
    """A plain zero exit code proves the command ran, not which observations passed."""
    import json

    if not criteria:
        return {}
    try:
        record = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    if (
        not isinstance(record, dict)
        or record.get("snapshot") != expected
        or not isinstance(record.get("passed"), list)
        or not all(isinstance(k, str) for k in record["passed"])
        or set(record["passed"]) - {c["id"] for c in criteria}
    ):
        return {}
    return {
        c["id"]: dict(
            snapshot=expected,
            method="check",
            by=t["check"],
            at=time.time(),
            platform=c["platform"],
        )
        for c in criteria
        if c["method"] == "check" and c["id"] in record["passed"]
    }


def passed(proof):
    return all(
        proof.get("criteria", {}).get(c["id"], {}).get("snapshot") == proof["snapshot"]
        for c in proof.get("conditions", [])
    )


def verify_owner(t):
    proof = t["proofs"][-1]
    from .routing import has_panel

    if (has_panel(t) and t["mode"] in ("code", "agent")
            and (t.get("plan") or {}).get("status") != "integrated" and not proof.get("noReviewChanges")):
        from . import panel

        step = t.get("reviewStep") or {}
        if (not step.get("panel") or step["state"] not in ("manual", "accepted")
                or (proof.get("review") or {}).get("id") != step["id"]
                or proof["snapshot"] != step["snapshot"] or not panel.complete(step)):
            raise Block(panel.INCOMPLETE)
    if t.get("scopeChoice") and (t.get("plan") or {}).get("status") != "integrated":
        expected = {c["id"] for c in planning.root_criteria(t)}
        if not expected or expected != {c["id"] for c in proof.get("conditions", [])}:
            raise Block("Проверьте все текущие условия OpenSpec")
    for condition in proof.get("conditions", []):
        key = condition["id"]
        if key in proof.get("criteria", {}):
            continue
        if condition["method"] != "owner":
            raise Block(
                "Есть условия, требующие отдельной проверки. Личная приёмка их не заменяет."
            )
        proof["criteria"][key] = dict(
            snapshot=proof["snapshot"],
            by="owner",
            method="owner",
            at=time.time(),
            platform=condition["platform"],
            note="Владелец подтвердил показанное условие",
        )
    if not passed(proof):
        raise Block("Нет доказательств каждого условия текущего снимка")


def submit_candidate(app, t, proof):
    from . import review

    if not review.offer(app, t, proof):
        finalize(app, t, proof)


def finalize(app, t, proof):
    """Model approval cannot satisfy a test, a stage condition or owner acceptance."""
    t["proofs"] = [proof]
    if t.get("focus"):
        candidate(app, t, proof)
        return
    reason = ""
    if t["mode"] == "agent" and t.get("directories"):
        reason = "Проверьте изменения во всех подключённых папках. Автоматическая проверка охватывает только основной проект и указанные файлы."
    elif t["mode"] == "agent" and (not t["check"] or not passed(proof)):
        reason = (
            "Прямые действия CLI завершены. Проверьте изменения и примите результат."
        )
    elif not passed(proof):
        reason = "Подтвердите каждое условие OpenSpec для этого результата."
    elif t["mode"] == "code" and not t["check"] and not t.get("exercise"):
        reason = "Функциональная проверка не назначена. Проверьте код и примите текущую версию вручную."
    t.update(state="review" if reason else "done", reason=reason)
    # Worker commits must pass the live generation and inbox fence. A manual
    # decision already owns the same lock and advances a stopped generation.
    save = (
        app.store.save
        if (t.get("reviewStep") or {}).get("state") == "manual"
        else app.save
    )
    save(
        t,
        "question" if reason else "done",
        reason or "Проверки пройдены для текущего снимка",
    )


def candidate(app, t, proof):
    entry = planning.current(t)
    entry.update(candidate=proof, evidence=proof.get("criteria", {}), state="review")
    if all(c["id"] in entry["evidence"] for c in entry["dod"]):
        complete(app, t)
    else:
        t.update(state="review", reason="Дождитесь подтверждений всех условий DoD")
        app.store.save(t, "question", t["reason"])


def complete(app, t):
    entry = planning.current(t)
    proof = entry["candidate"]
    if (
        snapshot(t) != proof["snapshot"]
        or t.get("inflight")
        or t.get("question")
        or t.get("nativePending")
        or conversation.pending(app.store, t)
    ):
        raise Block("Нельзя принять этап до завершения актуального хода")
    if any(
        entry["evidence"].get(c["id"], {}).get("snapshot") != proof["snapshot"]
        for c in entry["dod"]
    ):
        raise Block("Отсутствует актуальное доказательство DoD")
    entry.update(
        reads=dict(t["reads"]),
        nativeVersion=t.get("nativeVersion"),
        summary=memo.public(t["result"], 1800),
        finished=time.time(),
    )
    suspend(t, "verified")
    planning.record(t, "verified", "service", entry["id"])
    schedule(t, policy(app.home)[0])
    app.store.save(t, "plan", "Этап проверен · " + entry["title"])
    app.wake.set()


def verify_result(app, t, limits, op, check):
    if t.get("pendingCheck"):
        if t["pendingCheck"]["op"] != op:
            raise Block("Ожидает другая проверка. Уточните состояние задачи.")
    else:
        turns.start(t, limits, "checker")
        # Keep retryCheck durable even if the worker dies while charging a step.
        app.usage(t, limits)
        t.pop("verifyOnly", None)
        turns.prepare_check(app, t, op)
    turns.start_check(app, t)
    proof = verify(app.home, t, check, before_external=lambda: turns.external(app, t))
    turns.finish_check(t, proof)
    return proof


def integrate(app, t, limits):
    p = planning.plan(t)
    invalidate(t)
    covered = {
        c["id"] for e in p["items"] if e["state"] == "verified" for c in e["dod"]
    }
    if not covered or covered != set(planning.obligations(t, scope.index(t))):
        raise Block("Не подтверждены все условия корневой задачи")
    report = "\n\n".join(
        "### " + row["title"] + "\n\n" + row["summary"]
        for row in p["items"]
        if row["state"] == "verified"
    )
    t["result"] = clean(report, 350000)
    if t["mode"] == "analysis" and any(term not in report for term in t["required"]):
        raise Block("В итоговом обзоре отсутствуют обязательные фрагменты")
    proof = verify_result(app, t, limits, "integrate", lambda: app.guard(t))
    if not proof.get("ok"):
        raise Block(proof["failed"])
    with app.store.mutex:
        app.guard(t)
        conversation.yield_to_queue(app, t)
        check_snapshot(t)
        validate(app.home, t, "finish")
        t["proofs"] = [proof]
        if not passed(proof):
            t.update(
                state="review",
                reason="На общем результате не подтверждены все автоматические условия. Повторите проверку.",
            )
            app.store.save(t, "question", t["reason"])
            return
        p["status"] = "integrated"
        t["state"] = "done" if t["check"] else "review"
        t["reason"] = "" if t["check"] else "Проверьте общий результат всех этапов"
        app.store.save(
            t, t["state"], t["reason"] or "Выполнена итоговая проверка всех этапов"
        )


def observation(criterion, data):
    by = "owner"
    reference = ""
    if criterion["method"] in ("independent", "external"):
        by = clean(data.get("reviewer"), 100).strip()
        if by.casefold() in {
            "owner",
            "author",
            "agent",
            "gigacode",
            "исполнитель",
            "автор",
            "владелец",
        }:
            raise Block("Нужна независимая рецензия указанного снимка")
        reference = clean(data.get("reference"), 512)
    return dict(
        method=criterion["method"],
        by=by,
        snapshot=data["snapshot"],
        note=clean(data["note"], 1800),
        platform=criterion["platform"],
        reference=reference,
        at=time.time(),
    )


def _accept(app, t, data):
    row = planning.current(t)
    if not row and not data.get("node") and t["state"] == "review" and t["proofs"]:
        proof = t["proofs"][-1]
        if (
            proof["snapshot"] != snapshot(t)
            or data.get("snapshot") != proof["snapshot"]
        ):
            raise Block("Версия кандидата изменилась")
        validate(app.home, t, "accept")
        key = data["condition"]
        criterion = next(
            (c for c in proof.get("conditions", []) if c["id"] == key), None
        )
        if not criterion or criterion["method"] == "check" or key in proof["criteria"]:
            raise Block("Нужна назначенная проверка этого условия")
        proof["criteria"][key] = observation(criterion, data)
        return False
    if (
        not row
        or row["id"] != data.get("node")
        or t["state"] != "review"
        or row["state"] != "review"
        or data.get("snapshot") != snapshot(t)
        or row["candidate"]["snapshot"] != snapshot(t)
        or conversation.pending(app.store, t)
    ):
        raise Block("Версия кандидата изменилась. Получите актуальную проверку.")
    validate(app.home, t, "accept")
    check_snapshot(t)
    key = data.get("condition")
    criterion = next((c for c in row["dod"] if c["id"] == key), None)
    if not criterion or criterion["method"] == "check" or key in row["evidence"]:
        raise Block("Нужна назначенная проверка этого условия")
    row["evidence"][key] = observation(criterion, data)
    if all(c["id"] in row["evidence"] for c in row["dod"]):
        complete(app, t)
        return True
    return False


def edit(app, data):
    """Apply one versioned, idempotent plan command, never run a model under the API lock."""
    with app.store.mutex:
        t = app.store.get(data["id"])
        key, op = t["id"], data["op"]
        p = planning.plan(t)
        request = clean(data["request"], 100)
        fingerprint = digest(wire(data))
        if request in p["requests"]:
            if fingerprint != p["requests"][request]:
                raise Block("Ключ плана уже использован для другой команды")
            return planning.public(t)
        if (
            data.get("planRevision") != p["revision"]
            or data.get("revision") != t["revision"]
            or data.get("generation") != t["generation"]
        ):
            raise Block("План или задача изменились. Откройте актуальную версию.")
        if (
            t["state"] == "cancelled"
            or (t["state"] == "done" and op not in ("reopen", "add"))
            or t.get("syncIntent")
            or t.get("released")
            or t.get("exerciseKind")
        ):
            raise Block("План доступен только для чтения")
        if (t.get("reviewStep") or {}).get("state") in (
            "ready",
            "sending",
            "returned",
            "held",
        ) and op != "cancel":
            raise Block("Сначала завершите рецензию или уточните задачу")
        reviewing = op == "approve" and bool(p.get("needsReview"))
        if (
            key in app.active
            or t.get("turnUnknown")
            or t.get("pendingCheck")
            or t.get("checkRunning")
            or t.get("resumeTurn")
            or t["inflight"]
            or t.get("nativePending")
            or t.get("packageIntent")
            or conversation.uncertain(t)
            or window.uncertain(t)
            or (
                not reviewing
                and (
                    t.get("delivery")
                    or t.get("question")
                    or conversation.pending(app.store, t)
                )
            )
            or reviewing
            and any(
                not r["node"]
                for r in conversation.pending(app.store, t, queued_only=True)
            )
        ):
            raise Block("Дождитесь безопасной границы хода. Черновик можно сохранить.")
        if not t.get("change"):
            raise Block("Сначала выберите изменение OpenSpec")
        limits, _ = validate(app.home, t)
        check_snapshot(t)
        book = scope.index(t)
        if not t.get("spec_version"):
            scope.remember(t, book)
            t["scopeChoice"] = scope.selection(t, book)
        scope.check_version(t, book)
        if data.get("specVersion", book["version"]) != book["version"]:
            raise Block("Условия OpenSpec устарели")
        catalog = planning.obligations(t, book)
        node = data.get("node", "")
        p["requests"][request] = fingerprint
        if op in ("pin", "unpin"):
            row = planning.item(t, node)
            if (
                row["state"] not in ("pending", "running", "suspended")
                or row.get("packageAttempts")
                and any(a["phase"] == "delivered" for a in row["packageAttempts"])
            ):
                raise Block("Закрепление доступно до первой передачи этапа")
            if op == "unpin":
                if not row.get("previewVersion") or row["previewVersion"] != data.get(
                    "version"
                ):
                    raise Block("Закреплённая версия изменилась")
                row.pop("previewVersion")
            else:
                current = packets.preview(app, t, row)
                if current["version"] != data.get("version"):
                    raise Block("Источники изменились. Откройте состав заново.")
                row["previewVersion"] = current["version"]
        elif op == "readiness":
            row = planning.item(t, node)
            facts = planning.outstanding(t, row)
            if set(data.get("terms", [])) != set(facts) or not facts:
                raise Block("Условия начала изменились")
            note = clean(data.get("note"), 1500)
            for k, term in facts.items():
                row.setdefault("inputProofs", {})[k] = dict(
                    term=term,
                    by="owner",
                    note=note,
                    at=time.time(),
                    version=t["scopeChoice"]["version"],
                    policy=t["policy"],
                )
        elif op == "evidence":
            if _accept(app, t, data):
                return planning.public(t)
        elif op in ("add", "replace"):
            if t["route"] == "steps":
                raise Block("Для этапов нужен режим с продолжением сеанса")
            entry = planning.add(
                t, data["item"], catalog, replacing=node if op == "replace" else None
            )
            node = entry["id"]
            if not t.get("focus"):
                app.store.archive(t)
                t.update(
                    result="",
                    proofs=[],
                    state="paused",
                    reason="Подтвердите обновлённый план",
                )
                p["status"] = "draft"
                if data.get("start") is True:
                    p["status"] = "approved"
                    schedule(t, limits)
        elif op == "order":
            ids = data["order"]
            if (
                not isinstance(ids, list)
                or set(ids) != {r["id"] for r in p["items"]}
                or len(ids) != len(p["items"])
            ):
                raise Block("При изменении порядка нужно указать все этапы один раз")
            p["items"] = [planning.item(t, uid) for uid in ids]
        elif op == "cancel":
            row = planning.item(t, node)
            if row["state"] in ("verified", "cancelled"):
                raise Block("Уже завершённый этап нельзя отменить")
            if node == t.get("focus"):
                suspend(t, "cancelled")
            row["state"] = "cancelled"
            if not t.get("focus"):
                t.update(
                    state="paused", reason="Для отменённого обязательства нужна замена"
                )
        elif op == "approve":
            if (t.get("focus") and not reviewing) or not p["items"]:
                raise Block("Проверьте текущий этап и состав плана")
            planning.graph(p["items"])
            p.update(status="approved", needsReview=False)
            if t.get("focus"):
                if t.get("question"):
                    from . import questions

                    questions.validate_context(app.home, t)
                    questions.enqueue(t)
                elif any(
                    planning.item(t, k)["state"] != "verified"
                    for k in planning.current(t)["after"]
                ):
                    suspend(t, "suspended")
                    schedule(t, limits)
                else:
                    t.update(
                        state="manual" if t["route"] == "manual" else "queued",
                        reason="",
                    )
            else:
                schedule(t, limits)
        elif op == "single":
            if t.get("focus") or any(r["attempt"] for r in p["items"]):
                raise Block("Сначала завершите начатую работу")
            p.update(status="declined", needsReview=False)
            t.update(
                state="manual" if t["route"] == "manual" else "queued",
                reason="",
                split="manual",
            )
        elif op == "reopen":
            if t.get("focus"):
                raise Block("Сначала завершите текущую подзадачу")
            row = planning.item(t, node)
            if row["state"] not in ("stale", "verified", "suspended"):
                raise Block("Этот этап нельзя продолжить")
            app.store.archive(t)
            t.update(result="", proofs=[])
            row.setdefault("receipts", []).append(row.get("evidence", {}))
            row.update(evidence={}, state="suspended")
            invalidate(t)
            p.update(status="approved", needsReview=False)
            if planning.ready(t, row) != "ready":
                raise Block("Зависимости этапа или среда недоступны")
            switch(t, row)
            app.store.archive(t)
            conversation.revise_candidate(t)
            t.update(
                state="paused",
                reason="Уточните действие в диалоге этапа",
                proofs=[],
                result="",
            )
            for path in t["reads"]:
                if t["reads"][path] != t["parent"]["reads"].get(path):
                    t["reads"][path] = t["parent"]["reads"][path]
                    t["modified"].pop(path, None)
        elif op == "retryCheck":
            row = planning.current(t)
            if not row:
                if (
                    node
                    or t["state"] != "review"
                    or not t["check"]
                    or not t["proofs"]
                    or not t["result"]
                ):
                    raise Block("Нет ожидающей проверки")
            elif row["id"] != node or row["state"] != "review":
                raise Block("Нет ожидающей проверки")
            else:
                row.update(state="running", evidence={})
                row.pop("candidate", None)
            t["proofs"] = []
            t["verifyOnly"] = True
            t.update(state="queued", reason="")
        else:
            raise Block("Неизвестная команда плана")
        planning.record(t, op, node=node)
        t["generation"] += 1
        app.store.save(t, "plan", "Обновлён план подзадач")
        app.wake.set()
        return planning.public(t)


def retry_check(app, t, check):
    proof = verify_result(app, t, policy(app.home)[0], "retry", check)
    if not proof.get("ok"):
        raise Block(proof["failed"])
    with app.store.mutex:
        app.guard(t)
        conversation.yield_to_queue(app, t)
        check_snapshot(t)
        validate(app.home, t, "finish")
        submit_candidate(app, t, proof)
