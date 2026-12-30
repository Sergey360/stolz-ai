"""Schedule a separate review between author turns without holding a second slot."""

from . import conversation, models, pipeline, planning, resources, review_inputs, role_calls, routing, turns
from .operations import check_snapshot, snapshot
from .paths import Block, clean, digest
from .profile import policy, validate
from .review_protocol import Evaluation, review_conditions
from .runner import Login

LIMIT = (
    "Достигнут предел рецензий или общий бюджет задачи. Проверьте результат вручную."
)
UNKNOWN = "Передача рецензенту прервана. Повтор отключён. Проверьте результат вручную."


def state(t):
    return (t.get("reviewStep") or {}).get("state")


def remaining(t, limits):
    return limits["maxSteps"] - t["steps"] - int(bool(t.get("focus")))


def assignment(t):
    return role_calls.assigned(t, "reviewer") or dict(
        connection=t["connection"]["id"],
        model=models.chosen(t, "reviewer"),
        author=digest(t.get("session") or ""),
        **({"agentProfile": t["agentProfile"]} if t.get("agentProfile") else {}),
    )


def hold(t, reason, **fields):
    step = t["reviewStep"]
    pipeline.move(step, "held", reason=reason, **fields)
    t.update(state="blocked", reason=reason, proofs=[])


def offer(app, t, proof):
    """Called under the scheduler lock. Don't expose an unreviewed proof to acceptance."""
    if not review_inputs.enabled(t):
        return False
    previous = t.get("reviewStep")
    paths, problem = {}, ""
    try:
        paths = review_inputs.materials(t)
    except Block as exc:
        problem = str(exc)
    if (
        t.get("withoutSpec") is True
        and not t.get("change") and not t.get("scopeChoice")
        and (t["route"] == "auto" or (t.get("reviewFiles") or {}).get("reviewed"))
        and not paths and not problem
        and (not previous or previous["state"] in ("accepted", "manual"))
    ):
        if routing.has_panel(t):
            proof["noReviewChanges"] = True
        return False
    step = pipeline.create(
        t,
        "review",
        assignment(t),
        proof["snapshot"],
        review_inputs.content_version(paths),
        previous,
    )
    step.update(proof=proof, paths=paths)
    t.update(reviewStep=step, proofs=[])
    if routing.has_panel(t):
        from . import panel

        try:
            panel.open_round(app, t, step)
        except Block as exc:
            problem = str(exc)
    stop = pipeline.stop_reason(
        step, remaining(t, policy(app.home)[0]), t["reviewer"]["rounds"]
    )
    if not t.get("session"):
        problem = "Не установлен исходный сеанс автора."
    if stop == "unchanged":
        problem = "Автор повторно предложил отклонённое содержимое. Сверьте результат вручную."
    if stop == "budget":
        problem = LIMIT
    if problem:
        hold(t, problem)
        app.store.save(t, "blocked", problem)
    else:
        t.update(state="queued", reason="")
        app.store.save(t, "review", f"Рецензия · раунд {step['round']} в очереди")
        app.wake.set()
    return True


def check_author(t):
    if state(t) != "returned":
        return
    step = t["reviewStep"]
    if (
        not t.get("session")
        or step["assignment"] != assignment(t)
        or step["address"] != pipeline.address(t)
    ):
        raise Block("Для исправления нужен прежний сеанс автора и та же задача.")


def validate_candidate(app, t, expected, phase):
    step = t.get("reviewStep")
    pipeline.current(step, t, snapshot(t), expected=expected, state=phase)
    if (
        not review_inputs.enabled(t)
        or step["kind"] != "review"
        or step["assignment"] != assignment(t)
        or step["proof"]["snapshot"] != step["snapshot"]
        or not step["proof"].get("ok")
        or conversation.pending(app.store, t)
        or t.get("question")
        or t.get("delivery")
        or t["inflight"]
        or t.get("nativePending")
        or t.get("packageIntent")
    ):
        raise Block("Проверьте адресата, состояние и версию рецензии.")
    limits, _ = validate(app.home, t, "finish")
    models.reviewer(t, limits)
    check_snapshot(t)
    expected_conditions = (planning.current(t) or {}).get(
        "dod"
    ) or planning.root_criteria(t)
    if step["proof"].get("conditions", []) != expected_conditions:
        raise Block("Условия рецензии изменились")
    if phase != "held" and (
        review_inputs.materials(t) != step["paths"]
        or review_inputs.content_version(step["paths"]) != step["version"]
    ):
        raise Block("Состав проверяемых материалов изменился")
    return limits


def complete(app, t):
    from .stages import finalize

    step = t["reviewStep"]
    proof = step.pop("proof")
    proof["review"] = pipeline.receipt(step)
    finalize(app, t, proof)


def execute(app, t, limits, check):
    step = t["reviewStep"]
    if "panel" in step:
        from . import panel

        return panel.execute(app, t, limits, check)
    expected = step["id"]
    evaluation = Evaluation(review_inputs.build(t, step["proof"], step["paths"]))
    independent = role_calls.assigned(t, "reviewer")
    def guard(phase):
        check()
        conversation.yield_to_queue(app, t)
        validate_candidate(app, t, expected, phase)

    def claim(sid):
        with app.store.mutex:
            guard("ready")
            stamp = digest(sid)
            if (
                stamp in t.get("used_sessions", [])
                or app.store.retired("retiredSession", stamp)
                or app.store.db.execute(
                    "SELECT 1 FROM session_owners WHERE stamp=? LIMIT 1", (stamp,)
                ).fetchone()
            ):
                raise Block("Рецензенту нужен отдельный новый сеанс. ID уже занят.")
            pipeline.move(step, "sending")
            turns.phase(t, "sending")
            app.store.save(
                t,
                "intent",
                "Подготовлена передача материалов рецензенту",
                mutation=lambda db: db.execute(
                    "INSERT INTO session_owners(stamp,id,node) VALUES(?,?,?)",
                    (stamp, t["id"], "review:" + expected),
                ),
            )

    with app.store.mutex:
        check()
        conversation.yield_to_queue(app, t)
        turns.start(t, limits, "reviewer")
        if not step.get("charged"):
            step["charged"] = True
            app.usage(t, limits)
        else:
            t["turn"]["step"] = t["steps"]
    try:
        if independent:
            def before():
                guard("ready")
                pipeline.move(step, "sending")

            raw, model = role_calls.attempt(app, t, "reviewer", evaluation.prompt, check,
                                            limits["turnSeconds"], before=before)
        else:
            raw, model = app.providers.resolve(t).evaluate(
                step["assignment"], evaluation.prompt, check, limits["turnSeconds"], claim
            )
    except Login:
        if step["state"] == "sending":
            raise Block(UNKNOWN) from None
        raise
    with app.store.mutex:
        guard("sending")
        output = evaluation.decode(raw)
        turns.phase(t, "received", "review")
        t.setdefault("appliedModels", {})["reviewer"] = model
        if output["decision"] == "accept":
            pipeline.move(step, "accepted", model=model, output=output)
            complete(app, t)
        elif step["round"] >= t["reviewer"]["rounds"] or remaining(t, limits) <= 0:
            hold(t, LIMIT, model=model, output=output)
            app.store.save(t, "blocked", t["reason"])
        else:
            pipeline.move(step, "returned", model=model, output=output)
            t.update(state="queued", reason="")
            app.store.save(t, "review", "Замечания направлены в исходный диалог автора")
            app.wake.set()


def manual(app, t, expected, note, *, send_back=False):
    if (
        t["id"] in app.active
        or t["state"] not in ("blocked", "paused")
        or state(t) != "held"
        or (t.get("plan") or {}).get("needsReview")
    ):
        raise Block("Нет остановленной рецензии для ручной проверки")
    if not send_back:
        note = clean(note, 1500).strip()
        if not note:
            raise Block("Опишите результат своей проверки.")
    app.authorize()
    locks = resources.acquire(t, app.home)
    if not locks:
        raise Block("Дождитесь освобождения рабочего дерева")
    try:
        validate(app.home, t, "accept")
        limits = validate_candidate(app, t, expected, "held")
        step = t["reviewStep"]
        if "panel" in step:
            from . import panel

            panel.ensure_reports(app, t, step)
            if send_back:
                return panel.decide(app, t, step, note, limits)
        elif send_back:
            raise Block("Сейчас нет расхождений рецензентов.")
        pipeline.move(step, "manual", manual=dict(by="owner", note=note))
        t["generation"] += 1
        complete(app, t)
        resources.release_owner(app.home, t)
    finally:
        resources.release(locks)
    app.wake.set()


def public(t):
    """Expose the current round without preimages, raw input, session or private proof."""
    step = t.get("reviewStep")
    if not step:
        return None
    proof = step.get("proof") or (t.get("proofs") or [{}])[-1]
    result = pipeline.receipt(step)
    if t.get("team"):
        from .teams import presentation

        result["recipient"] = presentation(step["assignment"])
    result.update(
        paths=sorted(step["paths"]),
        attempts=step["attempts"],
        checks=proof.get("checks", []),
        conditions={c["id"]: c["name"] for c in review_conditions(t, proof)},
    )
    if "panel" in step:
        from . import panel

        result["complete"] = panel.complete(step)
        result["canReturn"] = bool(step.get("conflict") and step["state"] == "held"
                                   and result["complete"] and step["round"] < t["reviewer"]["rounds"])
    if step["state"] == "held":
        reason = step.get("reason", "")
        result["messageKey"] = (
            "reviewInterrupted"
            if reason == UNKNOWN
            else "reviewLimit"
            if reason == LIMIT
            else "reviewRepeat"
            if "повторно предложил" in reason
            else "reviewIncomplete"
            if not step["paths"]
            else "reviewNoDecision"
        )
    return result
