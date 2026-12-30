"""Local team templates. Jobs pin roles, never secrets or live template defaults."""

import uuid

from . import api_profiles, api_transport, models, preferences, providers
from .giga import wire
from .paths import Block, clean, digest
from .profile import policy, route_disabled

TEAM_KEY = "providerTeams"
STALE = "Состав команды изменился. Выберите его заново."
REVOKED = "Для этой команды отозван доступ к проекту. Передача остановлена."
ROLES = {
    "primary": ("task",),
    "planner": ("goal",),
    "delegate": ("goal", "question"),
    "reviewer": ("conditions", "checks", "changes"),
    "documentation": ("selection",),
}
AUX = frozenset(ROLES) - {"primary"}


def limit(value, ceiling=500):
    if type(value) is not int or not 1 <= value <= ceiling:
        raise Block("Укажите целое число в пределах лимита.")
    return value


def project_id(task):
    feature = task.get("feature") or {}
    path = feature.get("source", task["root"])
    return preferences.project_key(path, feature.get("sourceId", task["root_id"]))


def get(store):
    return store.setting(TEAM_KEY, default={"revision": 0, "items": {}})


def public(row):
    result = {k: v for k, v in row.items() if k != "grants"}
    result["roles"] = {role: {k: v for k, v in item.items() if k != "authRef"}
                       for role, item in row["roles"].items()}
    return result


def summary(store):
    config = get(store)
    return dict(revision=config["revision"], items=[public(t) for t in config["items"].values()])


def adapter_data(a):
    return dict(route="cli", connectionId=a["connection"], agentProfile=a.get("agentProfile"))


def check_role(p, role):
    blocked = set(p["disabled"])
    if "teams" in blocked or role in blocked or (role != "primary" and blocked & {"subagent", "steps"}):
        raise Block("Политика профиля запрещает эту роль.")
    if role == "reviewer" and blocked & {"review", "read", "verify", "finish"}:
        raise Block("Политика профиля запрещает рецензию.")
    if role == "delegate" and "ask" in blocked:
        raise Block("Политика профиля запрещает передачу вопросов.")


def resolve(app, value, role, paths, *, studio=False):
    """Derive identity, capacity group and input classes on the server."""
    p = policy(app.home)[0]
    check_role(p, role)
    if not isinstance(value, dict):
        raise Block("Проверьте назначение роли.")
    key = value.get("connection")
    choice = value.get("model", {})
    if not isinstance(choice, dict) or set(choice) - {"id", "effort"}:
        raise Block("Проверьте модель и уровень рассуждения.")
    if choice and "models" in p["disabled"]:
        raise Block("Управление моделями отключено локальной политикой")
    row = dict(connection=key, budget=limit(value.get("budget", p["maxSteps"])),
               inputs=list(ROLES[role]))
    if key == "api":
        if "models" in p["disabled"]:
            raise Block("Политика профиля запрещает выбор модели API.")
        if role == "primary":
            raise Block("Для работы с проектом нужен агент.")
        profile = app.api_steps.profiles.get(value["profile"], value["profileRevision"])
        for project_key, path in paths.items():
            api_profiles.allowed(p, profile["base"], path)
            if profile["projects"].get(project_key) != path:
                raise Block("Сначала разрешите проект в настройках подключения API.")
        if profile["protocol"] == "effects" and not studio:
            raise Block("Подключение звуковых эффектов доступно только в сценариях.")
        if profile["protocol"] == "messages" or profile.get("billing"):
            row["authRef"] = app.api_steps.profiles.generation(profile)
        name = api_transport.identifier(choice.get("id", profile["model"]))
        effort = choice.get("effort", "")
        if "effort" in choice and (name != profile["model"] or effort not in profile["efforts"]):
            raise Block("Уровень рассуждения не подтверждён для этой модели API.")
        row.update(profile=profile["id"], profileRevision=profile["revision"],
                   label=profile["name"], protocol=profile["protocol"], recipient=profile["base"],
                   quota="api:" + digest(profile["base"]), model={"id": name, **({"effort": effort} if effort else {})})
    elif key == "claude":
        row.update(app.providers.adapters[key].resolve(value, role, paths, p))
    else:
        identity = providers.connection(adapter_data(value))
        if route_disabled(p, "cli"):
            raise Block("Запуск CLI запрещён локальной политикой.")
        for path in paths.values():
            providers.checked_profile(adapter_data(value), p, path, app.store)
        row.update(model=models.selection(dict(adapter_data(value), models={"primary": choice}), p)["primary"],
                   label=identity.label, recipient=identity.recipient, quota=identity.quota)
        if key in providers.EXTERNAL:
            row["agentProfile"] = dict(value["agentProfile"])
            row["recipient"] = value["agentProfile"]["recipient"]
        else:
            # The trusted system CLI has no verified account identifier. Pin the launcher.
            command = app.providers.resolve(adapter_data(value)).command()
            row["launcher"] = digest(wire([providers.program(command[0]), *command[1:]]))
    return row


def compile_team(app, data, old=None):
    if data.get("approved") is not True:
        raise Block("Подтвердите роли, проекты и состав передаваемых данных.")
    name = clean(data["name"], 80).strip()
    if not name or not name.isprintable():
        raise Block("Укажите название команды.")
    projects = data["roots"]
    if not isinstance(projects, list) or not 1 <= len(projects) <= 200:
        raise Block("Выберите проекты для этой команды.")
    paths = {}
    for value in projects:
        item = preferences.describe(app.home, clean(value, 1024))
        paths[item["key"]] = item["root"]
    roles = data["roles"]
    if not isinstance(roles, dict) or set(roles) - ROLES.keys() or "primary" not in roles:
        raise Block("Выберите исполнителя и проверьте состав команды.")
    assignments = {k: resolve(app, v, k, paths) for k, v in roles.items()}
    row = dict(id=old["id"] if old else uuid.uuid4().hex,
               revision=old["revision"] + 1 if old else 1, name=name, projects=paths,
               roles=assignments, rounds=limit(data.get("rounds", 3), 5))
    # Removed projects never regain an old grant, even when re-added later.
    row["grants"] = {k: (old or {}).get("grants", {}).get(k) or uuid.uuid4().hex for k in paths}
    if app.api_steps.profiles.contains_key(row):
        raise Block("Удалите ключ из параметров команды.")
    return row


def handle(app, method, data):
    if method == "team-document":
        from .role_calls import document

        return document(app, data)
    with app.store.mutex:
        app.authorize()
        if method == "teams":
            return summary(app.store)
        config = get(app.store)
        preferences.compare(config, data.get("revision"))
        items = config["items"]
        old = items.get(data.get("id"))
        if data.get("id") and not old:
            raise Block(STALE)
        if method == "team-save":
            if not old and len(items) >= 64:
                raise Block("Достигнут лимит сохранённых команд.")
            row = compile_team(app, data, old)
            items[row["id"]] = row
        elif method == "team-drop" and old and data.get("confirmed") is True:
            del items[old["id"]]
        else:
            raise Block("Проверьте действие с командой.")
        config["revision"] += 1
        app.store.setting(TEAM_KEY, config)
        app.wake.set()
        return dict(summary(app.store), saved=row["id"] if method == "team-save" else "")


def prepare(app, data):
    """Explicit, versioned choice. Older clients never opt in through global defaults."""
    selected = data.get("team")
    if selected is None:
        return data, None
    if not isinstance(selected, dict) or "settingsRevision" not in data:
        raise Block(STALE)
    t = get(app.store)["items"].get(selected.get("id"))
    key = data.get("projectKey")
    if (not t or selected != {"id": t["id"], "revision": t["revision"]}
            or key not in t["projects"] or t["projects"][key] != data["root"]):
        raise Block(STALE)
    roles = t["roles"]
    author = roles["primary"]
    route = data.get("route", "cli")
    if route != "cli":
        raise Block("Для команды нужен управляемый диалог CLI без прямого доступа.")
    if data["connectionId"] != author["connection"]:
        raise Block("Проверьте режим и исполнителя команды.")
    for role, a in roles.items():
        if resolve(app, a, role, {key: data["root"]}) != a:
            raise Block(STALE)
    assigned = dict(id=t["id"], revision=t["revision"], name=t["name"],
                    project=key, grant=t["grants"][key], roles=roles)
    return dict(data, route=route, agentProfile=author.get("agentProfile"),
                models=dict(primary=author["model"], delegate="inherit"),
                answerBy="agent" if "delegate" in roles else "user",
                reviewer=dict(enabled="reviewer" in roles, model="inherit", rounds=t["rounds"])), assigned


def member(task, role):
    return (task.get("team") or {}).get("roles", {}).get(role)


def active(store, task):
    """Check current authority separately from the immutable assignment."""
    t = task.get("team")
    if not t:
        return
    if task["route"] != "cli":
        raise Block("Для команды нужен управляемый диалог CLI без прямого доступа.")
    config = get(store)["items"].get(t["id"])
    key = t["project"]
    if not config or config["grants"].get(key) != t["grant"] or key != project_id(task):
        raise Block(REVOKED)


def grant(app, task, role):
    if not task.get("team"):
        return
    active(app.store, task)
    key = task["team"]["project"]
    feature = task.get("feature") or {}
    path = feature.get("source", task["root"])
    a = member(task, role)
    from .directories import check_recipient, project_paths

    if a:
        check_recipient(policy(app.home)[0], task, a["connection"])
    if not a or resolve(app, a, role, {key: path, **project_paths(task)}) != a:
        raise Block(STALE)
    if a["connection"] == "api":
        profile = app.api_steps.profiles.get(a["profile"], a["profileRevision"])
        api_profiles.grant(app.home, task, profile)
    return a


def task_view(task):
    t = task["team"]
    return {k: t[k] for k in ("id", "name", "revision")} | {
        "roles": {role: presentation(a) for role, a in t["roles"].items()}
    }


def presentation(a):
    return {key: a[key] for key in ("connection", "label", "recipient", "protocol", "model",
                                     "budget", "inputs", "features", "operation", "billing", "videoCancel") if key in a}
