"""Select the smallest confirmed inputs for one role before enforcing transport limits."""

import time
import uuid

from . import planning, scope
from .giga import wire
from .paths import Block, digest
from .profile import spec_text, validate


def excluded_decisions(t):
    excluded = set(t.get("withdrawnDecisions", {}))
    if t.get("handoff"):
        # The answer may include private justification. Filter once, before projecting
        # top-level decisions, OpenSpec restrictions or a focused user's next message.
        excluded.update(str(r["decision"]) for r in t.get("decisionLog", [])
                        if not r.get("withdrawn") and r["decision"] < t["handoff"]["priorDecisions"])
    return excluded


def decisions(t):
    excluded = excluded_decisions(t)
    return [text for i, text in enumerate(t["decisions"]) if str(i) not in excluded]


def focus_request(t, data):
    """Frame a delivered follow-up as the current request, never as an answer to a tool."""
    span = t.get("progress", {}).get("userTurn")
    if not span or not t.get("withoutSpec"):
        return ""
    start, stop = span
    retired = excluded_decisions(t)
    messages, prior = [], []
    for index, text in enumerate(t["decisions"]):
        if str(index) not in retired:
            (messages if start <= index < stop else prior).append(text)
    if not messages:
        return ""
    data["initialGoal"] = data["goal"]
    data["decisions"] = prior
    data["goal"] = "\n\n".join(messages)
    return (
        "Продолжи диалог. В goal находятся новые сообщения пользователя по порядку. "
        "Ответь на текущий запрос в goal. В initialGoal дано исходное поручение для "
        "контекста. Учитывай его условия и прежние решения. Права остаются прежними.\n"
    )


def withdrawals(t):
    return [
        dict(index=int(i) + 1, replace=value)
        for i, value in t.get("withdrawnDecisions", {}).items()
    ]


def select(t, role="primary", *, node=None):
    if not t.get("change"):
        return {}
    if not t.get("scopeChoice"):
        raise Block("Сначала подтвердите выбранные условия OpenSpec")
    documents = spec_text(t)
    book = scope.index(t, documents)
    scope.check_version(t, book)
    entry = node or planning.current(t)
    parent = planning.root(t)
    choice = scope.selection(t, book)
    selected = (
        {i["scenario"] for i in entry["dod"]}
        if entry
        else {key for refs in choice["links"].values() for key in refs}
    )
    selected_tasks = {
        key for key, refs in choice["links"].items() if selected.intersection(refs)
    }
    data = dict(
        name=t["change"],
        revision=book["version"],
        role=role,
        rootGoal=parent["goal"],
        restrictions=decisions(parent),
        targets=entry["write"] if entry else parent["write"],
        withdrawn=withdrawals(parent),
        tasks=[
            {k: row[k] for k in ("path", "line", "text", "dor", "dod")}
            for key, row in book["tasks"].items()
            if key in selected_tasks
        ],
        scenarios=[
            {k: row[k] for k in ("path", "requirement", "rule", "name", "text")}
            for key, row in book["scenarios"].items()
            if key in selected
        ],
        references=[
            key for key in documents if key.endswith(("/proposal.md", "/design.md"))
        ],
    )
    if entry:
        data.update(
            goal=entry["goal"],
            allowedWrite=entry["write"],
            readiness=entry["dor"],
            inputEvidence=[
                dict(term=s["term"], by=s["by"], note=s["note"])
                for s in entry.get("inputProofs", {}).values()
            ],
            checks=[
                dict(
                    condition=c["id"],
                    method=c["method"],
                    platform=c["platform"],
                    reviewer=c["reviewer"],
                )
                for c in entry["dod"]
            ],
        )
        data["dependencies"] = []
        for reference in entry["after"]:
            other = planning.item(t, reference)
            if other["state"] != "verified":
                raise Block("Предыдущий этап ещё не проверен")
            data["dependencies"].append(
                dict(
                    id=reference,
                    goal=other["goal"],
                    result=other["summary"],
                    evidence=[
                        dict(id=k, proof=v["snapshot"], method=v["method"])
                        for k, v in other["evidence"].items()
                    ],
                )
            )
        if role == "primary":
            data["excerpts"] = excerpts(t, entry)
    if len(wire(data)) > 92000:
        raise Block(
            "Обязательные условия этапа не помещаются. Сузьте область OpenSpec."
        )
    return data


def excerpts(t, entry):
    result = []
    for material in entry["materials"]:
        path = material["path"]
        base = dict(
            path=path,
            offset=material["offset"],
            version=material["version"],
            required=material["required"],
            kind="reference",
        )
        if t.get("focus") == entry["id"] and path in t["modified"]:
            result.append(dict(base, included=False, reason="updated"))
            continue
        try:
            _, text = planning.material(t, material, entry["write"])
        except (OSError, Block):
            if material["required"]:
                raise Block(
                    "Обязательный фрагмент изменился или недоступен. Пересмотрите выбор."
                ) from None
            result.append(dict(base, included=False, reason="unavailable"))
            continue
        result.append(dict(base, included=True, data=text))
    return result


def version(t, data):
    parent = planning.root(t)
    return digest(
        wire(
            [
                data,
                t["root_id"],
                t["policy"],
                t["skills"],
                parent["rules"],
                t["route"],
                t.get("models"),
                t.get("connection"),
            ]
        )
    )


def preview(app, t, entry):
    from pathlib import Path
    from .profile import instructions

    limits, _ = validate(app.home, t)
    data = select(t, node=entry)
    rules = instructions(Path(t["root"]), entry["write"], t.get("directories"), t.get("note"))
    if (
        not {k: digest(v) for k, v in rules.items()}.items()
        <= planning.root(t)["rules"].items()
    ):
        raise Block("Изменились правила для выбранных файлов")
    return dict(
        content=data,
        version=version(t, data),
        role="primary",
        requiredRules=list(rules),
        skills=list(t["skills"]),
        permissions=entry["write"],
        remaining=limits["maxSteps"] - t["steps"],
        transmitted=False,
    )


def preparing(app, t, prompt):
    """Tie the rendered payload to its sources at the last possible moment."""
    from .operations import check_snapshot

    validate(app.home, t)
    if not t.get("scopeChoice"):
        return
    check_snapshot(t)
    current = select(t)
    if wire(current) not in prompt:
        raise Block(
            "Состав изменился после формирования поручения. Сверьте входные данные."
        )
    if not t.get("focus"):
        return
    entry = planning.current(t)
    package_version = version(t, current)
    if entry.get("previewVersion") and entry["previewVersion"] != package_version:
        raise Block("Изменились условия после просмотра. Проверьте пакет этапа.")
    for part in current.get("excerpts", []):
        if part["included"]:
            from .operations import fetch, observe

            content = fetch(t, part["path"])
            if content is None or digest(content) != part["version"]:
                raise Block("Источник изменился во время подготовки передачи")
            observe(t, part["path"], content)
    request = dict(
        id=uuid.uuid4().hex,
        phase="sending",
        at=time.time(),
        role="primary",
        generation=t["generation"],
        version=digest(prompt),
        chars=len(prompt),
        step=t["steps"],
        spec=t["spec_version"],
        packageVersion=package_version,
        pinned=bool(entry.get("previewVersion")),
        attempt=entry["attempt"],
        node=entry["id"],
        target=t.get("connection", {}).get("id", "gigacode"),
        session=(t.get("session") or "")[:8],
        mode="continue" if t.get("session_turns") else "start",
        outcomes=[row["id"] for row in entry["dod"]],
        after=entry["after"],
        sources=[
            {k: v for k, v in x.items() if k != "data"}
            for x in current.get("excerpts", [])
        ],
    )
    entry.setdefault("packageAttempts", []).append(request)
    t["packageIntent"] = request["id"]
    app.save(t, "intent", "Подготовлена передача входных данных подзадачи")


def delivered(app, t, *, save=True):
    uid = t.get("packageIntent")
    if not uid:
        return
    item = planning.current(t)
    attempt = item["packageAttempts"][-1]
    if attempt["id"] != uid or attempt["generation"] != t["generation"]:
        raise Block("Ответ относится к другой попытке")
    attempt.update(phase="delivered", session=(t.get("session") or "")[:8])
    item.pop("previewVersion", None)
    t.pop("packageIntent")
    if save:
        app.save(t, "delivery", "Получен ответ на поручение этапа")


def interrupt(t, phase):
    if not t.get("packageIntent"):
        return
    current = planning.current(t)["packageAttempts"][-1]
    if current["id"] == t["packageIntent"]:
        current["phase"] = phase
    if phase != "uncertain":
        t.pop("packageIntent")
