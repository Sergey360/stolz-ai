"""Bind authorized work to exact OpenSpec inputs, separately from checkbox progress."""

import re
from pathlib import Path

from .giga import wire
from .paths import Block, clean, digest, folder, stamp
from .profile import spec_gate, spec_text, validate

WORK = re.compile(r"(?m)^[ \t]*[-*] \[([ xX])\][ \t]+(.+)$")
REQUIREMENT = re.compile(r"(?m)^### Requirement:[ \t]*(.+)$")
SCENARIO = re.compile(r"(?m)^#### Scenario:[ \t]*(.+)$")
NAME = re.compile("[a-z][a-z0-9-]{0,100}")


def unbound(t):
    # No implicit opt-out for older jobs waiting for a change.
    if t.get("change") or t.get("exerciseKind") in ("tutorial", "parallel"):
        return False
    return (
        t.get("withoutSpec") is not True
        or bool(t.get("scopeChoice") or t.get("spec_version") or t.get("semanticSpec"))
    )


def planning(t):
    t.update(
        state="planning",
        reason="Выберите готовое изменение OpenSpec. Исполнение ещё не началось.",
    )


def required(t):
    if unbound(t):
        raise Block("Для выполнения проекта необходимо изменение OpenSpec")
    if t.get("change") and not NAME.fullmatch(t["change"]):
        raise Block("Некорректное имя изменения OpenSpec")


def matches(pattern, text):
    """Treat examples in fenced code as text. Keep offsets into the original file."""
    fence = None
    blocked = []
    for line in re.finditer(r"(?m)^[ \t]*(`{3,}|~{3,})[^\n]*", text):
        marker = line[1]
        if not fence:
            fence = (marker, line.start())
        elif marker.startswith(fence[0]) and not line[0].strip().strip(marker[0]):
            blocked.append((fence[1], line.end()))
            fence = None
    if fence:
        blocked.append((fence[1], len(text)))
    position = 0
    for hit in pattern.finditer(text):
        while position < len(blocked) and blocked[position][1] <= hit.start():
            position += 1
        if position == len(blocked) or hit.start() < blocked[position][0]:
            yield hit


def task_label(t):
    return "openspec/changes/" + t["change"] + "/tasks.md"


def normalize(body):
    # Only the state marker of a real checkbox is presentation. Keep punctuation,
    # numbers, indentation, code samples, and the complete task wording.
    out = list(body)
    for hit in matches(WORK, body):
        out[hit.start(1)] = " "
    return "".join(out)


def observation(t, label, content):
    if t.get("semanticSpec") and content is not None and label == task_label(t):
        return digest(normalize(content))
    return stamp(content)


def versions(t, texts):
    source = task_label(t)
    if source not in texts:
        raise Block("В изменении отсутствует tasks.md")
    normalized = {**texts, source: normalize(texts[source])}
    return dict(version=digest(wire(normalized)), files=digest(wire(texts)))


def check_version(t, book):
    if (
        t.get("spec_version")
        and t["spec_version"] != book["version" if t.get("semanticSpec") else "files"]
    ):
        raise Block("Изменились требования OpenSpec. Пересмотрите выбранную область.")


def remember(t, book):
    # Version 1.5 stored the raw checksum of even the checklist. Transfer only an
    # observation that is still exact. Do not assign new content to an old read.
    label = task_label(t)
    observed = t.get("reads", {}).get(label)
    if not t.get("semanticSpec") and observed is not None:
        if observed != book["sourceStamp"]:
            raise Block(
                "Пункт OpenSpec изменился после чтения. Сначала сверьте снимок."
            )
        t["reads"][label] = book["sourceSemantic"]
    t.update(
        spec_version=book["version"],
        semanticSpec=True,
        progressMarks={k: v["done"] for k, v in book["tasks"].items()},
    )


def slices(pattern, text):
    hits = list(matches(pattern, text))
    for i, hit in enumerate(hits):
        yield (
            hit,
            text[
                hit.end() : hits[i + 1].start() if i + 1 < len(hits) else len(text)
            ].strip(),
        )


def field(body, name):
    item = re.search(
        r"(?im)^[ \t]*(?:[-*]\s*)?(?:\*\*)?" + name + r"(?:\*\*)?\s*(?:[:—-]\s*)?(.+)$",
        body,
    )
    return item.group(1).strip() if item else ""


def index(t, texts=None):
    """IDs depend on meaning, never a path alone or the position of a checkbox."""
    required(t)
    texts = spec_text(t) if texts is None else texts
    base = "openspec/changes/" + t["change"] + "/"
    scenarios = {}
    tasks = {}
    source = base + "tasks.md"
    if source not in texts:
        raise Block("В изменении отсутствует tasks.md")
    hits = list(matches(WORK, texts[source]))
    single_task = len(hits) == 1
    for path, body in texts.items():
        if not (path.startswith(base + "specs/") and path.endswith("/spec.md")):
            continue
        for match, block in slices(REQUIREMENT, body):
            title = match[1].strip()
            rule = SCENARIO.split(block, maxsplit=1)[0].strip()
            for hit, example in slices(SCENARIO, block):
                name = hit[1].strip()
                sid = digest(wire([path, title, name, rule, example]))[:24]
                if sid in scenarios:
                    raise Block("Неоднозначное имя сценария OpenSpec")
                scenarios[sid] = dict(
                    id=sid,
                    path=path,
                    requirement=title,
                    rule=rule,
                    name=name,
                    when=field(example, "WHEN"),
                    then=field(example, "THEN"),
                    text=example,
                )
    line = 1
    at = 0
    for i, match in enumerate(hits):
        line += texts[source].count("\n", at, match.start())
        at = match.start()
        block = texts[source][
            match.end() : hits[i + 1].start() if i + 1 < len(hits) else None
        ]
        text = match[2].strip()
        body = re.split(r"(?m)^#{1,4} ", block)[0].strip()
        label = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", text)
        key = digest(wire([source, label, body]))[:24]
        if key in tasks:
            raise Block("У двух пунктов одинаковое основание. Уточните tasks.md.")
        links = re.findall(
            r"\[([^\]\n]+)\]\((?:\./)?(specs/[^#)]+)(?:#[^)]*)?\)", text + "\n" + body
        )
        linked = []
        for sid, item in scenarios.items():
            if any(
                base + target == item["path"]
                and title in (item["requirement"], item["name"])
                for title, target in links
            ):
                linked.append(sid)
        if not linked and len(scenarios) == 1 and single_task:
            linked = list(scenarios)
        tasks[key] = dict(
            id=key,
            text=text,
            line=line,
            path=source,
            done=match[1].lower() == "x",
            scenarios=linked,
            dor=field(body, "DoR"),
            dod=field(body, "DoD"),
        )
    if not tasks or not scenarios:
        raise Block("OpenSpec должен содержать пункты работ и проверяемые сценарии")
    return dict(
        name=t["change"],
        **versions(t, texts),
        sourceStamp=stamp(texts[source]),
        sourceSemantic=digest(normalize(texts[source])),
        tasks=tasks,
        scenarios=scenarios,
    )


def selection(t, book):
    requested = t.get("scopeChoice", {})
    if not isinstance(requested, dict) or set(requested) - {
        "tasks",
        "links",
        "version",
    }:
        raise Block("Проверьте выбранные пункты OpenSpec")
    if requested.get("version", book["version"]) != book["version"]:
        raise Block("Требования OpenSpec изменились. Проверьте выбранные пункты.")
    keys = requested.get(
        "tasks", [k for k, item in book["tasks"].items() if not item["done"]]
    )
    links = requested.get("links", {})
    if (
        not isinstance(keys, list)
        or not keys
        or len(set(keys)) != len(keys)
        or not isinstance(links, dict)
        or set(links) - set(keys)
    ):
        raise Block("Выберите непустую область работ OpenSpec")
    result = {}
    for key in keys:
        item = book["tasks"].get(key)
        if not item:
            raise Block("Выбранный пункт OpenSpec не найден")
        scenarios = links.get(key, item["scenarios"])
        if (
            not isinstance(scenarios, list)
            or not scenarios
            or set(item["scenarios"]) - set(scenarios)
            or len(scenarios) != len(set(scenarios))
        ):
            raise Block("Свяжите каждый пункт с проверяемыми сценариями OpenSpec")
        for sid in scenarios:
            x = book["scenarios"].get(sid)
            if not x or not all((x["when"], x["then"], x["rule"])):
                raise Block("Для исполнения нужны требование и сценарий WHEN / THEN")
        result[key] = scenarios
    return dict(tasks=keys, links=result, version=book["version"])


def begin(t, check):
    required(t)
    if not t["change"]:
        return
    root = Path(t["root"])
    folder(str(root / "openspec" / "changes" / t["change"]))
    documents = spec_text(t)
    status = spec_gate(t, check)
    if status.get("remaining") == 0 and not t.get("scopeChoice"):
        raise Block(
            "Все пункты отмечены. Сначала сопоставьте доказательства с областью работы."
        )
    book = index(t, documents)
    selected = selection(t, book)
    check_version(t, book)
    t["scopeChoice"] = selected
    remember(t, book)


def _ready_for_binding(app, data):
    from . import conversation, turns, window

    t = app.store.get(data["id"])
    if (
        t["id"] in app.active
        or t["state"]
        not in ("planning", "blocked", "paused", "manual", "review", "done")
        or t["revision"] != data.get("revision")
        or t["generation"] != data.get("generation")
        or t.get("nativePending")
        or turns.uncertain(t)
        or t.get("resumeTurn") or t.get("pendingCheck")
        or t.get("inflight")
        or t.get("delivery")
        or t.get("syncIntent")
        or t.get("packageIntent")
        or window.uncertain(t)
        or t.get("released")
        or t.get("exerciseKind")
        or conversation.pending(app.store, t)
    ):
        raise Block(
            "Привязка доступна только между ходами после сверки последствий и очереди"
        )
    if (
        t.get("change")
        and t["change"] != data["change"]
        and (t.get("session") or t["steps"] or (t.get("plan") or {}).get("items"))
    ):
        raise Block("Продолжаемый сеанс относится к другому изменению")
    validate(app.home, t)
    t.pop("withoutSpec", None)
    t["change"] = clean(data["change"], 101)
    required(t)
    return t


def _rebase(app, t, previous, book, documents):
    """Keep only unambiguous work. Changed rows and dependants stay in the archive."""
    from . import conversation, planning, stages
    from .operations import check_snapshot

    p = planning.plan(t)
    active = planning.current(t)
    selected_scope = t["scopeChoice"]
    # A revision cannot silently drop obligations still present in the new source.
    old_items = set(previous["tasks"]) & set(book["tasks"])
    old_scenarios = {
        s
        for values in previous["links"].values()
        for s in values
        if s in book["scenarios"]
    }
    selected = {s for values in selected_scope["links"].values() for s in values}
    if not old_items <= set(selected_scope["tasks"]) or not old_scenarios <= selected:
        raise Block("Сохраните действующие пункты и сценарии прежней области")
    for key in old_items:
        if not (set(previous["links"][key]) & set(book["scenarios"])) <= set(
            selected_scope["links"][key]
        ):
            raise Block("Действующая связь сценария с пунктом должна сохраниться")

    app.store.archive(t)
    if t.get("question"):
        p.setdefault("closedQuestions", []).append(
            dict(
                question=t.pop("question"),
                node=t.get("focus", ""),
                version=previous["version"],
            )
        )
        t["question"] = None
    conversation.revise_candidate(t)
    if active:
        stages.suspend(t, "suspended")
        app.store.archive(t)
    validate(app.home, t)

    # The archived receipt belongs to the previous version, including any
    # environment requirements learned from a legacy profile.
    t["proofs"] = []
    t.pop("externalTargets", None)
    # Re-observe specification documents only. A changed input outside OpenSpec
    # requires the separate review of files, even if an updated spec is valid.
    t["semanticSpec"] = True
    for name in set(t["reads"]).intersection(documents):
        t["reads"][name] = observation(t, name, documents[name])
    remember(t, book)
    check_snapshot(t)
    available = planning.obligations(t, book)

    def equivalent(row):
        for old in row["dod"]:
            current = available.get(old["id"])
            if not current or any(current[key] != old.get(key) for key in current):
                return False
        return True

    retire = {row["id"] for row in p["items"] if not equivalent(row)}
    while True:
        dependent = {row["id"] for row in p["items"] if set(row["after"]) & retire}
        if dependent <= retire:
            break
        retire.update(dependent)
    survivors = []
    for row in p["items"]:
        if row["id"] in retire:
            row.update(previousState=row["state"], state="stale", outdated="scope")
            p.setdefault("retired", []).append(row)
            continue
        row["dor"]["version"] = book["version"]
        row.pop("previewVersion", None)
        if row["state"] == "verified":
            row.setdefault("revalidated", []).append(
                dict(before=previous["version"], after=book["version"])
            )
        dialog = row.get("dialog")
        if dialog:
            for name in set(dialog["reads"]).intersection(documents):
                dialog["reads"][name] = observation(t, name, documents[name])
            dialog.update(answerVersion=None, proofs=[])
        survivors.append(row)
    p["items"] = survivors
    stages.invalidate(t)
    planning.clear_inputs(t)
    p.update(status="draft", needsReview=bool(survivors), skipped=[])
    if not survivors:
        # Keep the new scope on hold until the owner explicitly resumes it.
        p.pop("examined", None)
        if t.get("split") == "auto":
            t["split"] = "suggest"
    p.setdefault("scopeHistory", []).append(
        dict(old=previous, new=selected_scope, retired=sorted(retire))
    )
    planning.record(t, "rebind")
    conversation.advance(t)
    t.pop("verifyOnly", None)
    t.update(
        state="paused",
        reason="Требования обновлены. Проверьте оставшиеся условия и план.",
    )
    return len(retire)


def bind(app, data):
    """Check a changed specification outside the store lock, commit one guarded transition."""
    from . import resources

    with app.store.mutex:
        candidate = _ready_for_binding(app, data)
        previous = candidate.get("scopeChoice", {})
        version = previous.get("version")
        rebase = data.get("rebind") is True
        if rebase:
            if (
                not version
                or version != data.get("previousVersion")
                or data.get("planRevision")
                != (candidate.get("plan") or {}).get("revision", 0)
                or candidate.get("needsDirection")
                or not isinstance(data.get("scope"), dict)
                or not data["scope"].get("version")
            ):
                raise Block(
                    "Просмотрите прежнюю и новую область OpenSpec перед изменением плана"
                )
        elif (
            candidate.get("question")
            or candidate.get("focus")
            or (candidate.get("plan") or {}).get("items")
            or candidate["state"] in ("review", "done")
        ):
            raise Block(
                "Сначала пересмотрите изменение OpenSpec и подтвердите новую привязку"
            )
        if rebase:
            locks = resources.acquire(candidate, app.home)
            if not locks:
                raise Block("Рабочее дерево занято")
        else:
            locks = []
    try:
        if rebase:
            app.authorize()
            spec_gate(candidate, app.authorize)
        with app.store.mutex:
            t = _ready_for_binding(app, data)
            if t.get("scopeChoice", {}) != previous:
                raise Block("Ранее выбранные условия изменились")
            documents = spec_text(t)
            book = index(t, documents)
            t["scopeChoice"] = data.get("scope", {})
            t["scopeChoice"] = selection(t, book)
            if rebase:
                if version == book["version"]:
                    raise Block("Требования OpenSpec не изменились")
                retired = _rebase(app, t, previous, book, documents)
            else:
                if version and t["steps"] and version != book["version"]:
                    raise Block("Подтвердите смену версии требований OpenSpec")
                if (
                    previous
                    and t["steps"]
                    and set(previous.get("tasks", [])) - set(t["scopeChoice"]["tasks"])
                ):
                    raise Block(
                        "Начатые обязательства нельзя исключить из текущей задачи"
                    )
                app.store.archive(t)
                t.pop("reviewStep", None)
                t.pop("formatCorrection", None)
                remember(t, book)
                retired = 0
                t.update(
                    proofs=[],
                    result="",
                    state="paused",
                    reason="Изменение выбрано. Для начала работы нажмите «Продолжить».",
                )
            t["generation"] += 1
            app.store.save(t, "control", t["reason"])
            return dict(id=t["id"], state=t["state"], retired=retired)
    finally:
        if locks:
            resources.release(locks)
