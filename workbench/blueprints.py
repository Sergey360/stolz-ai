"""Portable instructions, local assignments and readiness are separate contracts."""

import json
import re

from . import api_profiles, api_steps, conversation, materials, operations, profile, providers, teams
from . import studio_actions as ops
from .paths import Block, clean, digest
from .store import compact

MODES = ("manual", "author", "api", "agent", "tool")
TYPES = materials.TYPES
TOOLS = tuple(materials.TOOLS)
MAX_INPUTS = 16
MAX_STEPS = 64
MAX_TEXT = materials.MAX_TEXT
STALE = "Сценарий изменился. Откройте актуальную версию."
PROJECT = "Откройте сценарий из задачи с завершённым ходом автора."
POSITION = "Проверьте порядок и связи шагов."


def fields(item, allowed):
    if not isinstance(item, dict) or set(item) - set(allowed):
        raise Block("Неизвестные данные в сценарии.")


def key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,47}", value):
        raise Block("Проверьте обозначения шагов и входов.")
    if value in ("constructor", "prototype", "toString", "valueOf"):
        raise Block("Недопустимое обозначение шага.")
    return value


def choice(value, options):
    if value not in options:
        raise Block("Проверьте формат, исполнителя и условие продолжения.")
    return value


def entries(values, limit):
    if not isinstance(values, list) or len(values) > limit:
        raise Block("Слишком много шагов или входов.")
    return values


def optional(value, limit):
    return clean(value, limit).strip() if value and str(value).strip() else ""


def blueprint(value):
    """Allow an unfinished draft. Disallow private payloads, references to real jobs and credentials."""
    fields(value, ("format", "name", "inputs", "steps"))
    if value.get("format") != 1:
        raise Block("Нужен поддерживаемый формат сценария.")
    result = dict(format=1, name=clean(value["name"], 100).strip(), inputs=[], steps=[])
    seen = set()
    for kind, maximum in (("inputs", MAX_INPUTS), ("steps", MAX_STEPS)):
        for row in entries(value[kind], maximum):
            keys = ("id", "name", "type")
            if kind == "steps":
                keys += ("instruction", "accept", "mode", "enabled", "needs", "skills", "next", "tool", "operation", "options")
            fields(row, keys)
            ident = key(row["id"])
            if ident in seen:
                raise Block("Совпали обозначения двух шагов или входов.")
            seen.add(ident)
            item = dict(id=ident, name=clean(row["name"], 100).strip(),
                        type=choice(row.get("type", "text"), TYPES))
            if kind == "steps":
                needs = [key(n) for n in entries(row.get("needs", []), MAX_STEPS + MAX_INPUTS)]
                skills = [clean(n, 100).strip() for n in entries(row.get("skills", []), 24)]
                if len(needs) != len(set(needs)) or type(row.get("enabled", True)) is not bool:
                    raise Block(POSITION)
                item.update(instruction=optional(row.get("instruction"), 6000),
                            accept=optional(row.get("accept"), 2000),
                            enabled=row.get("enabled", True), needs=needs, skills=list(dict.fromkeys(skills)),
                            mode=choice(row["mode"], MODES), next=choice(row.get("next", "auto"), ("auto", "ask")))
                ops.configure(item, row)
                if item["mode"] == "tool":
                    item["tool"] = choice(row.get("tool", "join"), TOOLS)
            result[kind].append(item)
    if len(compact(result).encode()) > 260000:
        raise Block("Сократите инструкции сценария.")
    return result


def bindings(data):
    """A local preset references inspected adapter identities. It never contains an API key."""
    fields(data, ("name", "members"))
    rows = data["members"]
    if not isinstance(rows, dict) or len(rows) > MAX_STEPS:
        raise Block("Проверьте назначения.")
    result = {}
    for ident, raw in rows.items():
        fields(raw, ("connection", "model", "budget", "profile", "profileRevision", "agentProfile"))
        conn = choice(raw["connection"], ("api", "gigacode", "claude", *providers.EXTERNAL))
        fields(raw.get("model", {}), ("id", "effort"))
        model = {k: clean(v, 210) for k, v in raw.get("model", {}).items()}
        stored = dict(connection=conn, model=model, budget=teams.limit(raw.get("budget", 3)))
        if conn == "api":
            stored.update(profile=clean(raw["profile"], 64), profileRevision=raw["profileRevision"])
            if type(stored["profileRevision"]) is not int:
                raise Block("Проверьте версию подключения.")
        elif conn in (*providers.EXTERNAL, "claude") and raw.get("agentProfile"):
            p = raw["agentProfile"]
            fields(p, ("connection", "program", "account", "recipient", "version"))
            stored["agentProfile"] = {k: clean(v, 253) for k, v in p.items()}
        result[key(ident)] = stored
    return dict(name=clean(data["name"], 100).strip(), members=result)


def issues(plan):
    """The order is both the execution order and a topological ordering of the inputs."""
    rows = {r["id"]: r for r in plan["inputs"] + plan["steps"]}
    active = {r["id"] for r in plan["inputs"]}
    result = []
    for step in plan["steps"]:
        if not step["enabled"]:
            continue
        for need in step["needs"]:
            if need not in active:
                row = rows.get(need)
                code = "missing" if not row else "disabled" if not row.get("enabled", True) else "order"
                result.append(dict(step=step["id"], code=code, input=need))
        if step["mode"] == "tool" and not step["needs"]:
            result.append(dict(step=step["id"], code="empty"))
        if step["mode"] in ("api", "agent", "author") and not step["instruction"]:
            result.append(dict(step=step["id"], code="instruction"))
        result.extend(materials.format_issues(step, [rows[n] for n in step["needs"] if n in rows]))
        active.add(step["id"])
    if not any(s["enabled"] for s in plan["steps"]):
        result.append(dict(step="", code="steps"))
    return result


def skeleton(plan):
    """Generate fresh labels and keys, retaining the graph and no user-authored text."""
    result = dict(format=1, name="Из истории", inputs=[], steps=[])
    mapping = {}
    for i, row in enumerate(plan["inputs"], 1):
        mapping[row["id"]] = f"p{i}"
        result["inputs"].append(dict(id=f"p{i}", name=f"Материал {i}", type=row["type"]))
    for row in plan["steps"]:
        if not row["enabled"]:
            continue
        i = len(result["steps"]) + 1
        mapping[row["id"]] = f"s{i}"
        step = dict(id=f"s{i}", name=f"Шаг {i}", type=row["type"], mode=row["mode"],
                    needs=[mapping[k] for k in row["needs"]], next="ask")
        if row.get("operation"):
            step["operation"] = row["operation"]
        if row["mode"] == "tool":
            step["tool"] = row["tool"]
        result["steps"].append(step)
    return blueprint(result)


def history(app, task):
    """Only reconstruct the kinds and order of actions. No prompt, response or session in a draft."""
    if task["state"] not in ("done", "review") or not task.get("result"):
        raise Block("Сохранить порядок можно после завершения хода.")
    # Recreate the last completed flow of this dialog before falling back to flat role receipts.
    for (body,) in app.store.db.execute(
            "SELECT body FROM scenario_runs WHERE task=? AND state='done' ORDER BY changed DESC",
            (task["id"],)):
        run = json.loads(body)
        if run["owner"]["node"] == task.get("focus", "") and run["owner"]["revision"] == task["revision"]:
            return skeleton(run["plan"])
    actions = [(r["at"], r["role"]) for r in task.get("roleAttempts", [])
               if r.get("state") in ("received", "sent")]
    events = app.store.db.execute(
        "SELECT created FROM api_steps WHERE task=? AND state='complete' ORDER BY created", (task["id"],))
    actions.extend((stamp, "api") for (stamp,) in events)
    if not any(role == "primary" for _, role in actions):
        actions.append((task["created"], "primary" if task["route"] != "manual" else "manual"))
    template = dict(format=1, name="Из истории",
                    inputs=[dict(id="start", name="Исходный материал", type="text")], steps=[])
    labels = {"planner": "План", "primary": "Работа автора", "delegate": "Уточнение",
              "reviewer": "Проверка", "documentation": "Документ", "manual": "Ручной шаг",
              "api": "Запрос к модели"}
    previous = "start"
    for _, role in sorted(actions):
        member = teams.member(task, role)
        mode = {"primary": "author", "api": "api", "manual": "manual"}.get(
            role, "api" if member and member["connection"] == "api" else "agent")
        if role == "primary" and template["steps"] and template["steps"][-1]["mode"] == "author":
            continue
        ident = "s" + str(len(template["steps"]) + 1)
        template["steps"].append(dict(id=ident, name=labels[role], mode=mode,
                                      needs=[previous], next="ask"))
        previous = ident
    return blueprint(template)


def authority(app, task):
    """Every external transition validates the original project, even if a run was paused."""
    app.authorize()
    if app.shutdown.is_set():
        raise Block("Служба останавливается.")
    limits, stamp = profile.policy(app.home)
    if "scenarios" in limits["disabled"]:
        raise Block("Сценарии отключены политикой профиля.")
    if task:
        profile.validate(app.home, task)
        operations.check_snapshot(task)
        teams.active(app.store, task)
        if task.get("released") or task.get("exerciseKind") or task["state"] == "cancelled":
            raise Block(PROJECT)
    return limits, stamp


def target(app, data):
    if not data:
        return None
    task = app.store.get(data["id"])
    api_steps.match_target(task, data)
    app.api_steps.available(task)
    if (task["state"] not in ("done", "review") or task.get("question")
            or app.api_steps.activity(task["id"])["active"]):
        raise Block(PROJECT)
    return task


def owner(task):
    return dict(id=task["id"], revision=task["revision"], generation=task["generation"],
                node=task.get("focus", ""), anchor=api_steps.anchor(task),
                session=digest(task.get("session") or ""), state=task["state"]) if task else None


def resolve(app, task, step, member, limits, *, trial=False):
    mode = step["mode"]
    if step["skills"] and (not task or mode != "author" or not set(step["skills"]) <= set(task["skills"])):
        raise Block("Выберите диалог автора с нужными навыками проекта.")
    if mode == "author":
        if not task or conversation.planned(task) and not task.get("focus"):
            raise Block(PROJECT)
        app.api_steps.owner(task)
        if task["route"] == "auto":
            raise Block("Для автоматической передачи автору нужен управляемый диалог.")
        if task["steps"] + int(bool(task.get("focus"))) >= limits["maxSteps"]:
            raise Block("Исчерпан лимит шагов задачи.")
        identity = providers.connection(task)
        return dict(connection=identity.id, label=identity.label,
                    model=task.get("models", {}).get("primary", {}),
                    recipient=(task.get("agentProfile") or {}).get("recipient", identity.recipient))
    if mode in ("manual", "tool"):
        return dict(connection=mode)
    if (not member or (member["connection"] == "api") != (mode == "api")):
        raise Block("Назначьте исполнителя этого шага.")
    paths = {}
    if task:
        paths[teams.project_id(task)] = (task.get("feature") or {}).get("source", task["root"])
    elif limits["strict"] or any(k in limits for k in ("allowedRoots", "apiAllowed", "agentAllowed")):
        raise Block("Политика профиля требует выбрать проект.")
    if mode == "api":
        row = app.api_steps.profiles.get(member["profile"], member["profileRevision"])
        if task:
            api_profiles.grant(app.home, task, row)
        elif not row.get("standalone"):
            raise Block("Разрешите этому подключению запросы без проекта.")
        api_profiles.allowed(limits, row["base"], next(iter(paths.values()), None))
        app.api_steps.profiles.credential(row)
        if not member["model"].get("id"):
            raise Block("Выберите модель API.")
    elif not task and member["connection"] != "claude":
        providers.checked_profile(teams.adapter_data(member), limits, store=app.store)
    assignment = teams.resolve(app, member, "documentation", paths, studio=True)
    if mode == "api":
        action = step.get("operation")
        proof = app.api_steps.profiles.evidence(row, action) if action in ops.NEW else None
        ops.available(step, row, assignment["model"], trial or proof)
        if action:
            assignment["operation"] = action
            if action in ops.NEW:
                assignment["adapterVersion"] = ops.ADAPTER
                assignment["authRef"] = app.api_steps.profiles.generation(row)
                if action in (*ops.LONG, ops.WATCH):
                    from . import studio_media
                    studio_media.decoder()
                if row.get("videoCancel") and action in ops.LONG:
                    assignment["videoCancel"] = True
        if row.get("billing"):
            assignment["billing"] = row["billing"]
        features = row.get("features", []) if assignment["model"]["id"] == row["model"] else []
        if step["type"] == "image":
            if "generate" not in features or assignment["model"].get("effort"):
                raise Block("Для создания изображения выберите модель с Images API без уровня рассуждения.")
            assignment["protocol"] = "images"
        if features:
            assignment["features"] = features
    assignment["inputs"] = list(step["needs"])
    return assignment
