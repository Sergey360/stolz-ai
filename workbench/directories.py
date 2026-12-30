"""Project-local directory grants. A task may keep or explicitly add grants, never inherit changes."""

import json
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path

from . import preferences, providers
from .paths import Block, clean, component, digest, folder, identity
from .profile import policy, project, project_rules

PREFIX = "directories:"
STALE = "Изменились папки проекта. Откройте настройки заново."
REVOKED = "Папка отключена, заменена или права изменились. Начните новую задачу."
READ_ONLY = "В режиме «Авто» нельзя запретить запись. Выберите управляемый режим или отключите дополнительные папки для этой задачи."
BUSY = "Сначала остановите работу с папками проекта и сверьте незавершённые действия."
EMPTY = {"revision": 0, "last": 0, "items": []}


def get(store, key):
    return store.setting(PREFIX + key, default=EMPTY)


def public(rows):
    return [dict(path=r["path"], mode=r["mode"], alias=r["alias"]) for r in rows]


def describe(store, key):
    record = get(store, key)
    return dict(directoryRevision=record["revision"], directories=public(record["items"]))


def intersects(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def checked(home, root, value):
    """Use the same project policy for every declared root, including a common parent."""
    from . import resources, volumes

    if (not isinstance(value, str) or not value.isprintable() or ".." in Path(value).parts
            or not volumes.local_tree(Path(value))):
        raise Block("Выберите локальную папку без подключённых сетевых дисков.")
    base = project(home, clean(value, 4096))
    if (not volumes.local_tree(base) or base.is_relative_to(root) or Path.home().is_relative_to(base)
            or intersects(base, resources.DIRECTORY) or identity(base) == identity(root)):
        raise Block("Выберите отдельную рабочую папку или общий каталог проектов.")
    for part in base.parts[1:]:
        component(part)
    return base


def check_form(home, data):
    info = preferences.describe(home, data["root"])
    if info["key"] != data.get("projectKey") or info["policy"] != data.get("policyVersion"):
        raise Block(STALE)
    return info


def save(app, data):
    store = app.store
    with store.mutex:
        info = check_form(app.home, data)
        key = info["key"]
        root = Path(info["root"])
        current = get(store, key)
        request = clean(data["request"], 96)
        rows = data["directories"]
        if not isinstance(rows, list) or len(rows) > 24:
            raise Block("Укажите до 24 дополнительных папок проекта.")
        intent = digest(json.dumps([data["directoryRevision"], rows], sort_keys=True))
        if current.get("request") == request:
            if current.get("intent") != intent:
                raise Block(STALE)
            return describe(store, key)
        preferences.compare(current, data.get("directoryRevision"))
        chosen = []
        last = current["last"]
        for item in rows:
            if (not isinstance(item, dict) or set(item) != {"path", "mode"}
                    or item["mode"] not in ("read", "write")):
                raise Block("Укажите папку и режим доступа.")
            base = checked(app.home, root, item["path"])
            stamp = identity(base)
            if any(intersects(base, Path(r["path"])) or stamp == r["identity"] for r in chosen):
                raise Block("Папки совпадают или одна из них входит в другую.")
            prior = next((r for r in current["items"] if Path(r["path"]) == base), None)
            if prior and prior["identity"] != stamp:
                raise Block("Папка заменена. Уберите старую связь и выберите папку заново.")
            if not prior:
                last += 1
            keep = prior and prior["mode"] == item["mode"]
            chosen.append(dict(path=str(base), identity=stamp, mode=item["mode"],
                               alias=prior["alias"] if prior else f"@dir{last}",
                               grant=prior["grant"] if keep else uuid.uuid4().hex))
        if chosen != current["items"]:
            # An in-flight direct process cannot be stripped of an OS capability.
            changed = [r for r in current["items"] if r not in chosen]
            if changed:
                ids = set(app.active)
                ids.update(row[0] for row in store.db.execute(
                    "SELECT task FROM api_steps WHERE state IN ('sending','connecting')"
                ))
                if any(any(r in changed for r in store.get(task).get("directories", [])) for task in ids):
                    raise Block(BUSY)
            check_form(app.home, data)
            store.setting(PREFIX + key, dict(items=chosen, revision=current["revision"] + 1,
                                             last=last, request=request, intent=intent))
        return describe(store, key)


def scope(store, data):
    """An old client or a deliberately single-root task cannot accidentally opt in."""
    if "directories" in data or "directoryGrants" in data:
        raise Block("Выберите папки в настройках проекта.")
    if "directoryRevision" not in data:
        return []
    info = check_form(store.home, data)
    row = get(store, info["key"])
    preferences.compare(row, data["directoryRevision"])
    if data.get("useDirectories") is False:
        return []
    if row["items"] and data.get("feature") is not None:
        raise Block("Для отдельного дерева Git отключите дополнительные папки в этой задаче.")
    return row["items"]


def confirm(store, t, data):
    if "directoryRevision" in data:
        key = check_form(store.home, data)["key"]
        preferences.compare(get(store, key), data["directoryRevision"])
    if t.get("directories"):
        validate(store.home, t, policy(store.home)[0])


def project_paths(t):
    return {preferences.project_key(r["path"], r["identity"]): r["path"]
            for r in t.get("directories", [])}


def check_recipient(limits, task, connection):
    """A parent grant cannot erase a stricter recipient policy in a nested project."""
    if connection not in (*providers.EXTERNAL, "claude"):
        return
    for item in task.get("directories", []):
        base = Path(item["path"])
        providers.allowed(limits, connection, base)
        for path, keys in limits.get("agentAllowed", {}).items():
            if Path(path).resolve().is_relative_to(base) and connection not in keys:
                raise Block("Подключение не разрешено для вложенного проекта.")


def validate(home, t, limits, *, connection=None):
    rows = t.get("directories")
    if not rows:
        return
    root = Path(t["root"])
    key = preferences.project_key(root, t["root_id"])
    if t.get("feature") or "directories" in limits["disabled"]:
        raise Block("Для этой задачи дополнительные папки запрещены.")
    # profile.validate is also used by readers without a Store handle. Consult
    # only a committed grant, never a cached or task-supplied snapshot alone.
    try:
        uri = (home / "workbench.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
            row = db.execute("SELECT value FROM settings WHERE key=?", (PREFIX + key,)).fetchone()
            granted = json.loads(row[0])["items"] if row else []
    except (sqlite3.Error, ValueError, KeyError, TypeError) as exc:
        raise Block("Не удалось проверить права на папки проекта.") from exc
    for item in rows:
        if item not in granted:
            raise Block(REVOKED)
        base = checked(home, root, item["path"])
        if str(base) != item["path"] or identity(base) != item["identity"]:
            raise Block(REVOKED)
        if t["route"] == "auto" and item["mode"] == "read":
            raise Block(READ_ONLY)
        if item["mode"] == "write":
            if "write" in limits["disabled"]:
                raise Block("Политика запрещает запись в дополнительные папки.")
            if t["route"] == "auto" and any(
                intersects(base, protected) and protected != root for protected in project_rules(limits)
            ):
                raise Block("В этой папке есть проект с обязательным OpenSpec. Выберите управляемый режим.")
    check_recipient(limits, t, connection or providers.connection(t).id)
    if t.get("note"):
        from .paths import target

        target(t, "@note", True)


def apply(app, data):
    """Add grants to one stopped task. Preserve the owner and session, never start work here."""
    from . import initiative_store, operations, resources, routing, teams
    from .profile import validate as validate_task

    store = app.store
    with store.mutex:
        t = store.get(data["id"])
        info = check_form(app.home, data)
        record = get(store, info["key"])
        preferences.compare(record, data["directoryRevision"])
        request = clean(data["request"], 96)
        intent = digest(repr((info["key"], data["revision"], data["generation"], record["revision"])))
        previous = t.get("directoryChange") or {}
        if request == previous.get("request"):
            if intent != previous["intent"]:
                raise Block(STALE)
            return dict(ok=True)
        if (t["root"] != info["root"] or t["revision"] != data["revision"]
                or t["generation"] != data["generation"] or t.get("feature")):
            raise Block(STALE)
        app.api_steps.available(t)
        if (resources.retained(t) or t.get("focus") or app.api_steps.activity(t["id"])["active"]
                or t.get("plan") or initiative_store.membership(store.db, t["id"])[0]
                or (t.get("reviewStep") or {}).get("state") in ("sending", "ready")):
            raise Block(BUSY)
        validate_task(app.home, t)
        operations.check_snapshot(t)
        items = record["items"]
        old = t.get("directories", [])
        if not all(r in items for r in old) or not any(r not in old for r in items):
            raise Block(STALE)
        if any(re.match(r"^@dir\d+/", name) and not any(
                name.startswith(r["alias"] + "/") for r in old) for name in t["reads"]):
            raise Block("В задаче уже используется такое имя папки. Начните новую задачу.")
        t.update(directories=items, generation=t["generation"] + 1,
                 directoryChange=dict(request=request, intent=intent))
        validate_task(app.home, t)
        teams.grant(app, t, "primary")
        if t.get("handoff"):
            t["handoff"]["scope"] = routing.scope(t)
            routing.grant_author(app, t)
        store.save(t, "control", "Добавлены папки проекта. Следующее сообщение продолжит этот диалог.")
        return dict(ok=True)
