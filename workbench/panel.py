"""Sequential opinions on one sealed projection, with an explicit owner decision on disagreement."""

from . import (
    conversation, pipeline, providers, review, review_inputs, role_calls, routing, teams, turns,
)
from .paths import Block, clean, digest
from .review_protocol import Evaluation

CONFLICT = "Рецензенты разошлись в оценке. Выберите замечания для автора или проверьте результат сами."
INCOMPLETE = "Не все обязательные рецензии получены. Эта версия не прошла проверку."
STALE = "Изменились материалы или условия рецензии. Нужна повторная проверка."


def evaluation(t, step):
    data = review_inputs.build(t, step["proof"], step["paths"])
    packet = Evaluation(data)
    if "inputVersion" in step and digest(packet.prompt) != step["inputVersion"]:
        raise Block(STALE)
    return packet


def open_round(app, t, step):
    # Mark the step first. A failed preflight must not turn into a single, optional review.
    step.update(panel=[], reports=[], reviewers=[])
    group = routing.panel(app, t)
    step["panel"] = group
    endpoints = [routing.recipient(x["role"]) for x in group]
    recipients = [name or entry["role"]["recipient"] for name, entry in zip(endpoints, group)]
    for entry, name in zip(group, endpoints):
        step["reviewers"].append(dict(
            role=routing.caption(entry["role"]), required=entry["required"],
            endpoint=name, shared=recipients.count(name or entry["role"]["recipient"]) > 1,
        ))
    step["inputVersion"] = digest(evaluation(t, step).prompt)


def next_member(step):
    return step["panel"][len(step["reports"])]


def validated(app, t, member):
    a = member["role"]
    if member.get("inherited") and teams.member(t, "reviewer"):
        if teams.grant(app, t, "reviewer") != a:
            raise Block(STALE)
    return routing.current(app, t, a, "reviewer")


def compare(outputs):
    """Deduplicate exact observations. Do not rank providers or count votes."""
    decisions, expectations, findings = set(), {}, []
    conflict = False
    for report in outputs:
        decisions.add(report["decision"])
        for row in report["findings"]:
            key = row["condition"], row["path"], row["line"]
            if expectations.setdefault(key, row["expected"]) != row["expected"]:
                conflict = True
            if row not in findings:
                findings.append(row)
    if not decisions:
        raise Block(INCOMPLETE)
    decision = "conflict" if conflict or len(decisions) != 1 else decisions.pop()
    return dict(decision=decision, findings=findings)


def complete(step):
    group, reports = step["panel"], step["reports"]
    return bool(group and len(group) == len(reports)
                and any(member["required"] for member in group)
                and all((report.get("output") or not member["required"])
                        and report["version"] == step["version"]
                        for member, report in zip(group, reports)))


def ensure_reports(app, t, step, *, closing=False):
    if not complete(step):
        raise Block(INCOMPLETE)
    evaluation(t, step)
    for member, report in zip(step["panel"], step["reports"]):
        if report.get("output"):
            try:
                validated(app, t, member)
            except Block:
                if member["required"] or not closing:
                    raise
                # Preserve the receipt but do not use or forward an opinion after revocation.
                report.update(skipped="revoked", excluded=report.pop("output"))


def resume_author(app, t, step, output):
    pipeline.finish_panel(step, "returned", output)
    t.update(state="queued", reason="")
    app.store.save(t, "review", "Замечания направлены в исходный диалог автора")
    app.wake.set()


def record(app, t, step, limits, **fields):
    report = dict(position=len(step["reports"]), version=step["version"], **fields)
    step["reports"].append(report)
    turns.phase(t, "received", "review" if "output" in fields else None)
    if len(step["reports"]) < len(step["panel"]):
        pipeline.next_review(step)
        t.update(state="queued", reason="")
        app.store.save(t, "review", "Заключение сохранено" if "output" in fields
                       else "Необязательная проверка пропущена")
        app.wake.set()
        return
    ensure_reports(app, t, step, closing=True)
    result = compare([x["output"] for x in step["reports"] if "output" in x])
    if result["decision"] == "accept":
        pipeline.finish_panel(step, "accepted", result)
        review.complete(app, t)
        return
    if result["decision"] == "conflict":
        review.hold(t, CONFLICT, output=result, conflict=True)
    elif step["round"] >= t["reviewer"]["rounds"] or review.remaining(t, limits) <= 0:
        review.hold(t, review.LIMIT, output=result)
    else:
        return resume_author(app, t, step, result)
    app.store.save(t, "blocked", t["reason"])


def execute(app, t, limits, check):
    step = t["reviewStep"]
    member = next_member(step)
    index = len(step["reports"])
    name = "reviewer" if member.get("inherited") else "reviewer-" + str(index + 1)

    def guard(phase):
        check()
        conversation.yield_to_queue(app, t)
        review.validate_candidate(app, t, step["id"], phase)
        if len(step["reports"]) != index:
            raise Block(STALE)
        return evaluation(t, step)

    def resolve():
        return validated(app, t, member)

    def claim():
        guard("ready")
        app.usage(t, limits)
        pipeline.move(step, "sending")

    with app.store.mutex:
        packet = guard("ready")
        turns.start(t, limits, "reviewer")
    try:
        with app.store.mutex:
            a = resolve()
            if a["connection"] in providers.PROFILES and app.providers.waiting(teams.adapter_data(a)):
                raise Block("Для рецензента нужен вход.")
            required = sum(x["required"] for x in step["panel"][index + 1:])
            if review.remaining(t, limits) <= (0 if member["required"] else required):
                raise Block(review.LIMIT)
        raw, model = role_calls.attempt(app, t, name, packet.prompt, check, limits["turnSeconds"],
                                        before=claim, resolve=resolve)
    except Block as exc:
        # A failed dispatch might already have cost money. Never silently skip an unknown effect.
        if step["state"] != "ready":
            raise Block(review.UNKNOWN) from exc
        if member["required"]:
            raise
        with app.store.mutex:
            guard("ready")
            return record(app, t, step, limits, skipped="unavailable")
    with app.store.mutex:
        guard("sending")
        try:
            output = packet.decode(raw)
        except Block:
            if member["required"]:
                raise
            return record(app, t, step, limits, skipped="invalid", model=model)
        t.setdefault("appliedModels", {})["reviewer"] = model
        record(app, t, step, limits, output=output, model=model)


def decide(app, t, step, value, limits):
    if (not step.get("conflict") or not isinstance(value, dict)
            or set(value) != {"note", "findings"}):
        raise Block("Откройте актуальные замечания рецензентов.")
    if step["round"] >= t["reviewer"]["rounds"] or review.remaining(t, limits) <= 0:
        raise Block(review.LIMIT)
    note = clean(value["note"], 1500).strip()
    indices = value["findings"]
    entries = step["output"]["findings"]
    if (not note or not isinstance(indices, list) or not 1 <= len(indices) <= len(entries)
            or not all(type(i) is int and 0 <= i < len(entries) for i in indices)
            or len(set(indices)) != len(indices)):
        raise Block("Выберите замечания и укажите основание решения.")
    result = compare([dict(decision="revise", findings=[entries[i] for i in indices])])
    if result["decision"] == "conflict":
        raise Block("Для одного участка выберите только один ожидаемый результат.")
    step["manual"] = dict(by="owner", note=note, findings=indices)
    t["generation"] += 1
    resume_author(app, t, step, result)
