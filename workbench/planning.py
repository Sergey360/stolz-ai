"""A flat, versioned plan of independently testable OpenSpec outcomes."""

import re
import sys
import time
import uuid

from . import scope
from .giga import wire
from .paths import Block, clean, digest

SKIP = re.compile(
    r"(?i)^(?:read (?:a |the )?file|run (?:existing )?(?:tests?|command)|"
    r"make (?:a )?plan|прочитать файл|прочитать документацию|запустить (?:существующий )?тест|"
    r"составить план|изучить репозиторий|поработать над системой|уточнить план)\b"
)
PLATFORMS = {
    "windows": r"\b(?:windows|win(?:32|64|11)?)\b",
    "macos": r"\b(?:macos|darwin|mac)\b",
    "linux": r"\blinux\b",
    "remote": r"\b(?:vdi|remote desktop|удал[её]нн\w* рабоч\w* стол\w*)\b",
}
TARGET = re.compile(r"\[env:([a-z0-9][a-z0-9._-]{0,47})\]", re.I | re.ASCII)


def root(t):
    return t.get("parent") or t


def plan(t):
    return t.setdefault(
        "plan",
        dict(revision=0, items=[], status="draft", skipped=[], history=[], requests={}),
    )


def current(t):
    if t.get("focus"):
        return item(t, t["focus"])
    return None


def item(t, uid):
    for entry in plan(t)["items"]:
        if entry["id"] == uid:
            return entry
    raise Block("Подзадача не принадлежит этому плану")


def record(t, event, who="owner", node=""):
    p = plan(t)
    p["revision"] += 1
    p["history"].append(
        dict(revision=p["revision"], event=event, author=who, at=time.time(), node=node)
    )


def environments(text, preserved=()):
    """Named targets are always external, even if a label resembles a local OS."""
    tags = ["env:" + name.lower() for name in TARGET.findall(text)]
    plain = TARGET.sub(" ", text)
    if re.search(r"\[\s*env\s*:", plain, re.I):
        raise Block("Проверьте метку среды. Пример: [env:lab-1]")
    matches = [k for k, rule in PLATFORMS.items() if re.search(rule, plain, re.I)]
    return list(dict.fromkeys([*matches, *tags, *preserved])) or ["local"]


def local(name):
    return name == "local" or name == {
        "win32": "windows",
        "darwin": "macos",
        "linux": "linux",
    }.get(sys.platform)


def external_targets(t, choice):
    """Retain the need for a site check, never the result of that check."""
    version = choice.get("version")
    binding = [t.get("change"), version]
    existing = t.get("externalTargets", {})
    rows = existing.get("items", []) if existing.get("binding") == binding else []
    saved = {tuple(row) for row in rows}
    previous = [
        goal
        for item in (t.get("plan") or {}).get("items", [])
        if item.get("dor", {}).get("version") == version
        for goal in item.get("dod", [])
    ]
    for proof in root(t).get("proofs", []):
        previous.extend(proof.get("conditions", []))
    for goal in previous:
        target = goal.get("platform", "")
        if (
            not target
            or target in PLATFORMS
            or target == "local"
            or target.startswith("env:")
        ):
            continue
        sid = goal["scenario"]
        for key in goal["tasks"]:
            if sid in choice.get("links", {}).get(key, []):
                saved.add((key, sid, target))
    return sorted(saved)


def remember_external_targets(t):
    """Migrate older rows before a message or retry retires the receipt."""
    choice = t.get("scopeChoice") or {}
    if choice.get("version"):
        rows = external_targets(t, choice)
        if rows:
            t["externalTargets"] = dict(
                binding=[t.get("change"), choice["version"]], items=rows
            )


def obligations(t, book):
    """Several task lines can refer to the same observation. Keep all source links."""
    result = {}
    choice = scope.selection(t, book)
    saved = {}
    for key, scenario, target in external_targets(t, choice):
        saved.setdefault((key, scenario), []).append(target)
    for work, ids in choice["links"].items():
        task = book["tasks"][work]
        for sid in ids:
            example = book["scenarios"][sid]
            for env in environments(
                " ".join(
                    (
                        task["text"],
                        task["dod"],
                        example["name"],
                        example["when"],
                        example["then"],
                    )
                ),
                saved.get((work, sid), ()),
            ):
                code = digest(wire([sid, env]))[:24]
                outcome = result.setdefault(
                    code,
                    dict(
                        id=code,
                        scenario=sid,
                        requirement=example["requirement"],
                        name=example["name"],
                        when=example["when"],
                        then=example["then"],
                        platform=env,
                        tasks=[],
                        path=example["path"],
                        criteria=[],
                        inputs=[],
                    ),
                )
                outcome["tasks"].append(work)
                if task["dod"] and task["dod"] not in outcome["criteria"]:
                    outcome["criteria"].append(task["dod"])
                if task["dor"] and task["dor"] not in outcome["inputs"]:
                    outcome["inputs"].append(task["dor"])
    return result


def criterion(t, outcome, method=None):
    """The same OpenSpec obligations apply to a single turn and a decomposed job."""
    method = method or ("check" if t["check"] else "owner")
    terms = " ".join(
        [outcome["requirement"], outcome["name"], outcome["then"], *outcome["criteria"]]
    )
    if re.search(
        r"(?i)(?:independent (?:review|check)|независим[а-я]+ (?:реценз|проверк|при[её]мк))",
        terms,
    ):
        method = "independent"
    if not local(outcome["platform"]):
        method = "external"
    return dict(
        outcome, method=method, reviewer=t["check"] if method == "check" else method
    )


def root_criteria(t):
    if not t.get("scopeChoice") or t.get("focus"):
        return []
    p = t.get("plan") or {}
    if p.get("status") == "integrating":
        # Re-test machine-observable behavior against the assembled tree.
        # External and independent receipts stay attached to their own candidates.
        return [
            c
            for row in p["items"]
            if row["state"] == "verified"
            for c in row["dod"]
            if c["method"] == "check"
        ]
    return [criterion(t, c) for c in obligations(t, scope.index(t)).values()]


def prove_inputs(t, entry):
    """Recognize only explicit machine facts. Other preconditions need a dated receipt."""
    facts = {}
    for term in entry["dor"]["terms"]:
        rule = term.strip().rstrip(".").strip()
        names = re.split(r"\s*,\s*", rule)
        if rule == "OpenSpec.current":
            continue
        if entry["after"] and all(re.fullmatch(r"\d+(?:\.\d+)+", x) for x in names):
            linked = {
                item(t, key)["goal"].split()[0].rstrip(".") for key in entry["after"]
            }
            if set(names) <= linked:
                continue
        key = digest(
            wire(
                [
                    entry["id"],
                    term,
                    t["scopeChoice"]["version"],
                    t["policy"],
                    t["root_id"],
                ]
            )
        )[:24]
        facts[key] = term
    return facts


def clear_inputs(t):
    """External prerequisites must be affirmed again on a different accepted basis."""
    for entry in (t.get("plan") or {}).get("items", []):
        if entry.get("inputProofs") and entry["state"] not in ("verified", "cancelled"):
            entry.setdefault("pastInputs", []).append(entry.pop("inputProofs"))


def outstanding(t, entry):
    return {
        k: v
        for k, v in prove_inputs(t, entry).items()
        if k not in entry.get("inputProofs", {})
    }


def graph(items):
    edges = {}
    for entry in items:
        key = entry["id"]
        if key in edges or len(set(entry["after"])) != len(entry["after"]):
            raise Block("Повтор идентификатора или зависимости")
        edges[key] = set(entry["after"])
    if any(references - edges.keys() for references in edges.values()):
        raise Block("В плане есть зависимость от неизвестного этапа")
    # Kahn's algorithm avoids recursion on deep but flat chains.
    children = {key: [] for key in edges}
    for key, dependencies in edges.items():
        for dep in dependencies:
            children[dep].append(key)
    ready = [key for key, needs in edges.items() if not needs]
    while ready:
        finished = ready.pop()
        for key in children[finished]:
            edges[key].remove(finished)
            if not edges[key]:
                ready.append(key)
    if any(edges.values()):
        raise Block("Цикл зависимостей. Измените порядок или список предшественников.")


def material(t, requested, write):
    if (
        not isinstance(requested, dict)
        or set(requested) - {"path", "offset", "required", "version"}
        or type(requested.get("required")) is not bool
        or type(requested.get("offset")) is not int
        or requested["offset"] < 0
    ):
        raise Block("Неверная ссылка на материал подзадачи")
    from . import memo
    from .operations import fetch

    name = clean(requested["path"], 512)
    if name == "@note" and name not in write:
        raise Block("Материал недоступен роли")
    data = fetch({**t, **root(t)}, name)
    if not data or requested["offset"] >= len(data):
        raise Block("Выбранный материал недоступен")
    version = digest(data)
    if requested.get("version") and version != requested["version"]:
        raise Block("Источник изменился после просмотра. Выберите новый фрагмент.")
    excerpt = clean(data[requested["offset"] : requested["offset"] + 2800], 2800)
    if memo.SENSITIVE.search(excerpt) or memo.LOCATION.search(excerpt):
        raise Block("Фрагмент содержит закрытые данные и не может быть передан")
    return dict(requested, version=version), excerpt


def add(t, patch, catalog, *, author="owner", uid=None, replacing=None):
    if not isinstance(patch, dict) or set(patch) - {
        "goal",
        "outcomes",
        "after",
        "write",
        "method",
        "materials",
        "title",
    }:
        raise Block(
            "Подзадача не может менять проект, права или создавать вложенный план"
        )
    p, parent = plan(t), root(t)
    goal = clean(patch["goal"].strip(), 4000)
    if SKIP.search(goal):
        raise Block(
            "Это шаг текущего диалога. Укажите самостоятельный проверяемый результат."
        )
    keys, after = patch.get("outcomes"), patch.get("after", [])
    if (
        not isinstance(keys, list)
        or not keys
        or len(set(keys)) != len(keys)
        or set(keys) - catalog.keys()
        or not isinstance(after, list)
    ):
        raise Block("Укажите применимые обязательства из выбранного OpenSpec")
    occupied = {
        c["id"]: i for i in p["items"] if i["id"] != replacing for c in i["dod"]
    }
    covered = [occupied[k] for k in keys if k in occupied]
    remaining = [k for k in keys if k not in occupied]
    if covered and author == "owner":
        raise Block(
            "Условие уже назначено. Откройте этап «" + covered[0]["title"] + "»."
        )
    if not remaining:
        return None
    if any(row["state"] == "cancelled" for row in covered):
        return None
    after = list(dict.fromkeys([*after, *(i["id"] for i in covered)]))
    write = patch.get("write", [])
    if (
        not isinstance(write, list)
        or len(set(write)) != len(write)
        or not set(write) <= set(parent["write"])
    ):
        raise Block("Права подзадачи выходят за пределы корня")
    if "@note" in write and len(write) > 1:
        raise Block("Выделите документ в отдельный этап")
    if t["route"] == "auto" and set(write) != set(parent["write"]):
        raise Block(
            "Прямой CLI не изолирует суженную область записи. Выберите управляемое исполнение."
        )
    method = patch.get("method", "check" if t["check"] else "owner")
    if (
        method not in ("check", "owner", "independent")
        or method == "check"
        and not t["check"]
    ):
        raise Block("Укажите доступный способ проверки")
    if t["check"] and method == "owner":
        raise Block("Назначенную проверку нельзя заменить личной приёмкой")
    if author == "planner" and not all(
        catalog[key]["inputs"] and catalog[key]["criteria"] for key in remaining
    ):
        raise Block("Для автоматического плана нужны явные DoR и DoD каждого пункта")
    items = [criterion(t, catalog[key], method) for key in remaining]
    inputs = []
    for requested in patch.get("materials", []):
        descriptor, _ = material(t, requested, write)
        if any(
            m["path"] == descriptor["path"] and m["offset"] == descriptor["offset"]
            for m in inputs
        ):
            raise Block("Этот фрагмент уже включён в пакет")
        inputs.append(descriptor)
    entry = dict(
        id=uid or uuid.uuid4().hex,
        goal=goal,
        title=clean(patch.get("title") or goal.splitlines()[0][:96], 160),
        write=write,
        after=after,
        author=author,
        state="pending",
        materials=inputs,
        dor=dict(
            change=t["change"],
            version=t["scopeChoice"]["version"],
            terms=list(dict.fromkeys(term for i in items for term in i["inputs"])),
            skills=list(t["skills"]),
            rules=list(parent["rules"]),
            permissions=write,
            mode=t["route"],
            agent=t.get("connection", {}).get("id", "gigacode"),
        ),
        dod=items,
        evidence={},
        attempt=0,
        consumer="root",
        created=time.time(),
    )
    if not replacing:
        graph([*p["items"], entry])
    if replacing:
        old = item(t, replacing)
        if old["state"] != "cancelled" and (
            old.get("attempt") or old["state"] != "pending"
        ):
            raise Block("Начатый этап изменяется только через уточнение в его диалоге")
        if not {i["id"] for i in old["dod"]} <= set(keys) or set(old["after"]) - set(
            after
        ):
            raise Block("Нельзя потерять обязательство или зависимость при замене")
        p.setdefault("retired", []).append(old)
        p["history"].append(
            dict(
                replaced=old["id"],
                replacement=entry["id"],
                title=old["title"],
                goal=old["goal"],
            )
        )
        p["items"][p["items"].index(old)] = entry
        for other in p["items"]:
            other["after"] = [
                entry["id"] if ref == replacing else ref for ref in other["after"]
            ]
        graph(p["items"])
    else:
        p["items"].append(entry)
    return entry


def propose(t, book):
    """Derive a conservative plan locally, with no paid planning loop or write access."""
    p = plan(t)
    stamp = digest(wire([t["scopeChoice"], t["policy"], t["mode"], t["write"]]))
    if p.get("examined") == stamp or p["items"] or t.get("focus"):
        return
    p["examined"] = stamp
    if t.get("split", "manual") == "manual" or t["route"] in ("manual", "steps"):
        return
    available = obligations(t, book)
    groups = {}
    for key, outcome in available.items():
        task = outcome["tasks"][0]
        groups.setdefault((task, outcome["platform"]), []).append(key)
    if len(groups) < 2:
        return
    anchors = {}
    authors = {}
    for (work, env), outcomes in groups.items():
        row = book["tasks"][work]
        if (
            row["done"]
            or not row["dor"]
            or not row["dod"]
            or SKIP.search(re.sub(r"^\d+(?:\.\d+)*\s+", "", row["text"]))
        ):
            p["skipped"].append(dict(task=work, reason="insufficient"))
            continue
        references = re.findall(r"(?<![\d.])\d+(?:\.\d+)+(?!\d)", row["dor"])
        if any(ref not in anchors for ref in references):
            p["skipped"].append(dict(task=work, reason="dependency"))
            continue
        files = [key for key in t["write"] if key in (row["text"] + " " + row["dod"])]
        if t["mode"] == "agent":
            # Never infer the right to delegate a process with unbounded writes.
            p["skipped"].append(dict(task=work, reason="direct"))
            continue
        if (
            t["write"]
            and not files
            and not re.search(
                r"(?i)\b(?:analysis|анализ|исследование|обзор)\b", row["text"]
            )
        ):
            p["skipped"].append(dict(task=work, reason="writeScope"))
            continue
        if any(file in authors for file in files):
            p["skipped"].append(dict(task=work, reason="sharedTarget"))
            continue
        try:
            entry = add(
                t,
                dict(
                    goal=row["text"],
                    outcomes=outcomes,
                    write=files,
                    after=[anchors[ref] for ref in references],
                ),
                available,
                author="planner",
            )
        except Block:
            p["skipped"].append(dict(task=work, reason="incomplete"))
            continue
        if entry:
            if match := re.match(r"\d+(?:\.\d+)+", row["text"]):
                anchors[match[0]] = entry["id"]
            authors.update(dict.fromkeys(files, entry["id"]))
    covered = {c["id"] for e in p["items"] for c in e["dod"]}
    if (
        len(p["items"]) < 2
        or covered != set(available)
        or set(authors) != set(t["write"])
    ):
        p["items"].clear()
        p["skipped"].append(dict(reason="singleSession"))
        return
    p["status"] = "approved" if t["split"] == "auto" else "proposed"
    record(t, p["status"], "planner")


def ready(t, entry):
    if entry["state"] not in ("pending", "suspended"):
        return entry["state"]
    if any(item(t, key)["state"] != "verified" for key in entry["after"]):
        return "dependency"
    if entry["dor"]["version"] != t["scopeChoice"]["version"]:
        return "requirements"
    if outstanding(t, entry):
        return "prerequisite"
    if t.get("nativePending") or t.get("inflight") or t.get("syncIntent"):
        return "uncertain"
    if t.get("question"):
        return "question"
    if any(not local(c["platform"]) for c in entry["dod"]):
        return "platform"
    return "ready"


def public(t):
    p = t.get("plan") or {}
    result = dict(
        revision=p.get("revision", 0),
        status=p.get("status", "none"),
        retired=[
            dict(id=x["id"], title=x["title"], state=x["state"])
            for x in p.get("retired", [])
        ],
        skipped=p.get("skipped", []),
        needsReview=p.get("needsReview", False),
        complete=0,
        items=[],
    )
    for entry in p.get("items", []):
        if entry["state"] == "verified":
            result["complete"] += 1
        status = {
            k: v
            for k, v in entry.items()
            if k
            not in (
                "dialog",
                "receipts",
                "reads",
                "candidate",
                "packageAttempts",
                "decisionHistory",
            )
        }
        status["readiness"] = ready(t, entry)
        status["unconfirmedInputs"] = outstanding(t, entry)
        if entry.get("candidate"):
            status["snapshot"] = entry["candidate"]["snapshot"]
            if entry["candidate"].get("review"):
                status["review"] = entry["candidate"]["review"]
        if entry.get("packageAttempts"):
            status["lastPackage"] = entry["packageAttempts"][-1]
        result["items"].append(status)
    return result


def detail(t, key):
    entry = next(
        (x for x in plan(t).get("retired", []) if x["id"] == key), None
    ) or item(t, key)
    source = t if t.get("focus") == key else entry.get("dialog") or {}
    return dict(
        id=entry["id"],
        goal=entry["goal"],
        result=source.get("result", ""),
        decisions=source.get("decisions", []),
        proofs=source.get("proofs", []),
        sessionHint=(source.get("session") or "")[:8],
        diffs=source.get("diffs", []),
        state=entry["state"],
        packages=entry.get("packageAttempts", []),
    )
