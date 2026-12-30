"""Profile preferences are conveniences. They never convey permissions or file access."""

import os
import re
import time
from pathlib import Path

from . import models, providers
from .paths import Block, clean, digest, identity
from .profile import policy, project, route_disabled

DEFAULT_WINDOW = {"mode": "suggest", "suggest": 70, "auto": 80}
DEFAULTS = dict(
    revision=0,
    language="ru",
    width=304,
    scale=100,
    route="cli",
    connectionId="gigacode",
    agentProfile=None,
    answerBy="user",
    models=dict(primary={}, delegate="inherit"),
    reviewer=dict(enabled=False, model="inherit", rounds=3),
    window=DEFAULT_WINDOW,
    split="suggest",
)


def window_policy(value):
    if (
        not isinstance(value, dict)
        or set(value) != {"mode", "suggest", "auto"}
        or value["mode"] not in ("cli", "auto", "suggest")
        or type(value["suggest"]) is not int
        or type(value["auto"]) is not int
        or not 1 <= value["suggest"] < value["auto"] <= 99
    ):
        raise Block(
            "Укажите целые пороги от 1 до 99. Порог предложения должен быть ниже автоматического."
        )
    return dict(value)


def valid_scale(value):
    return type(value) is int and value in (100, 125, 150)


def get(store):
    base = dict(DEFAULTS)
    if store.setting("legacyProfile"):
        base.update(split="manual", window=dict(DEFAULT_WINDOW, mode="cli"))
    current = store.setting("workspace", default={})
    if not isinstance(current, dict):
        raise Block("Проверьте настройки профиля")
    if not valid_scale(current.get("scale", 100)):
        current = dict(current, scale=100)
    if current.get("language", "ru") not in ("ru", "en"):
        current = dict(current, language="ru", languageFallback=True)
    if current.get("route") == "manual" and "connectionId" not in current:
        current = dict(current, connectionId="manual")
    return {**base, **current}


def compare(current, value):
    if type(value) is not int or value != current["revision"]:
        raise Block("Параметры изменились в другом окне. Обновите данные.")


def validate(config, p, store=None):
    if config["language"] not in ("ru", "en"):
        raise Block("Язык интерфейса недоступен")
    if type(config["width"]) is not int or not 232 <= config["width"] <= 580:
        raise Block("Недопустимая ширина панели")
    if not valid_scale(config["scale"]):
        raise Block("Выберите масштаб 100%, 125% или 150%")
    if config["split"] not in ("manual", "auto", "suggest"):
        raise Block("Выберите способ создания подзадач")
    window_policy(config["window"])
    mode = config["route"]
    if mode not in ("auto", "cli", "steps", "manual", "acp") or route_disabled(p, mode):
        raise Block("Режим запрещён локальной политикой")
    if config["answerBy"] not in ("user", "agent") or (
        config["answerBy"] == "agent"
        and (
            mode == "manual"
            or {"subagent", "ask", "steps", "cli"}.intersection(p["disabled"])
        )
    ):
        raise Block("Недоступен выбранный ответчик")
    providers.checked_profile(config, p, store=store)
    models.selection(config, p)
    models.reviewer(config, p)


def update(store, data):
    with store.mutex:
        current = get(store)
        compare(current, data.get("revision"))
        patch = data.get("values")
        if (
            not isinstance(patch, dict)
            or not patch
            or set(patch) - (DEFAULTS.keys() - {"revision"})
        ):
            raise Block("Неизвестный параметр профиля")
        if "route" in patch and "connectionId" not in patch:
            if current["connectionId"] in ("manual", "gigacode"):
                patch = dict(patch, connectionId="manual" if patch["route"] == "manual" else "gigacode")
        updated = {**current, **patch, "revision": current["revision"] + 1}
        # A language or geometry change must still work when an execution mode was revoked.
        if set(patch) <= {"language", "width", "scale"}:
            validate({**DEFAULTS, **patch}, {"disabled": []})
        else:
            validate(updated, policy(store.home)[0], store)
        if "language" in patch:
            updated.pop("languageFallback", None)
        stored = {
            **store.setting("workspace", default={}),
            **patch,
            "revision": updated["revision"],
        }
        store.setting("workspace", stored)
        return updated


def project_key(path, stamp):
    return digest(os.path.normcase(str(path)) + "|" + str(stamp))


def describe(home, root):
    root = project(home, str(root))
    return dict(
        key=project_key(root, identity(root)),
        root=str(root),
        name=root.name,
        policy=policy(home)[1],
    )


def groups(store):
    return store.setting(
        "navigation", default={"revision": 0, "projects": {}, "last": ""}
    )


def navigate(store, data):
    with store.mutex:
        nav = groups(store)
        compare(nav, data.get("revision"))
        action = data.get("action")
        if action == "add":
            item = describe(store.home, data["root"])
            item.pop("policy")
            if item["key"] not in nav["projects"]:
                nav["projects"][item["key"]] = item
            nav["projects"][item["key"]].update(hidden=False, collapsed=False)
            nav["added"] = item["key"]
        elif action == "open":
            nav["last"] = store.get(data["id"])["id"] if data.get("id") else ""
        elif (
            action in ("hidden", "collapsed", "pinned")
            and type(data.get("value")) is bool
        ):
            key = data["key"]
            if key not in nav["projects"]:
                task = store.get(data["id"])
                feature = task.get("feature") or {}
                path = feature.get("source", task["root"])
                if project_key(path, feature.get("sourceId", task["root_id"])) != key:
                    raise Block("Проект не совпадает с задачей")
                nav["projects"][key] = dict(key=key, root=path, name=Path(path).name)
            nav["projects"][key][action] = data["value"]
        else:
            raise Block("Неизвестная команда проекта")
        nav["revision"] += 1
        return store.setting("navigation", nav)


def prepare(store, data):
    """Legacy callers retain explicit arguments. New clients use a revisioned snapshot."""
    data = dict(data)
    saved = get(store)
    # Older clients never opted in. Apply profile defaults only to versioned forms.
    data.setdefault(
        "reviewer",
        saved["reviewer"] if "settingsRevision" in data else DEFAULTS["reviewer"],
    )
    if "settingsRevision" in data:
        compare(saved, data["settingsRevision"])
        project_info = describe(store.home, data["root"])
        if project_info["key"] != data.get("projectKey") or project_info[
            "policy"
        ] != data.get("policyVersion"):
            raise Block("Папка или политика изменились. Откройте проект заново.")
        for key in ("route", "models", "answerBy", "window", "split"):
            data.setdefault(key, saved[key])
        data.setdefault("mode", "analysis")
        default = saved["connectionId"]
        if "connectionId" not in data:
            if default in providers.EXTERNAL:
                raise Block("Подтвердите исполнителя новой задачи")
            data["connectionId"] = "manual" if data["route"] == "manual" else "gigacode"
        if not isinstance(data["connectionId"], str):
            raise Block("Неизвестное подключение")
        if data["connectionId"] != default and data["connectionId"] in providers.EXTERNAL:
            if not {"models", "reviewer", "agentProfile"}.issubset(data):
                raise Block("Выберите настройки ролей для нового подключения")
        data.setdefault("agentProfile", saved["agentProfile"])
        if data["route"] == "auto" and data.get("trust") != project_info["key"]:
            raise Block("Подтвердите прямой доступ GigaCode для выбранного проекта")
        if data["route"] == "auto" and data.get("feature"):
            if data.get("trustFeature") != data["feature"]:
                raise Block("Подтвердите прямой доступ GigaCode для выбранной фичи")
        validate(
            {
                **saved,
                **{
                    k: data[k]
                    for k in (
                        "route",
                        "connectionId",
                        "agentProfile",
                        "models",
                        "answerBy",
                        "window",
                        "split",
                        "reviewer",
                    )
                },
            },
            policy(store.home)[0], store,
        )
    data["window"] = window_policy(data.get("window", saved["window"]))
    data.setdefault("split", "manual")
    if data["split"] not in ("auto", "suggest", "manual"):
        raise Block("Неизвестная настройка подзадач")
    chosen = providers.connection(data)
    if chosen.id in providers.EXTERNAL:
        if "settingsRevision" not in data or data.get("connectionId") != chosen.id:
            raise Block("Подтвердите исполнителя и проект перед запуском")
        providers.checked_profile(data, policy(store.home)[0], data["root"], store)
    reviewer = models.reviewer(data, policy(store.home)[0])
    if data["mode"] not in ("agent", "code"):
        reviewer["enabled"] = False
    data["reviewer"] = reviewer
    return data


def apply(t, original, effective):
    t["connection"] = providers.connection(effective).snapshot()
    if t["connection"]["id"] in providers.EXTERNAL:
        t["agentProfile"] = dict(effective["agentProfile"])
    t["windowPolicy"] = effective["window"]
    t["split"] = effective["split"]
    t["reviewer"] = effective["reviewer"]
    t["settingsRevision"] = effective.get("settingsRevision")
    t["overrides"] = [
        k
        for k in ("connectionId", "route", "models", "answerBy", "window", "split", "reviewer")
        if k in original
    ]
    if "settingsRevision" in effective:
        source = t.get("feature") or {}
        if (
            t["policy"] != effective["policyVersion"]
            or project_key(
                source.get("source", t["root"]), source.get("sourceId", t["root_id"])
            )
            != effective["projectKey"]
        ):
            raise Block("Корень или политика изменились во время создания задачи")


def drafts(store, data):
    """List local, nonempty earlier replies without guessing their new addressee."""
    key = data["id"]
    with store.mutex:
        store.get(key)
        if "drafts" in policy(store.home)[0]["disabled"]:
            return dict(items=[])
        rows = store.db.execute(
            "SELECT address,rev,changed FROM drafts WHERE address LIKE ? AND body!='' ORDER BY changed DESC LIMIT 100",
            ("task:" + key + ":%",),
        ).fetchall()
        return dict(
            items=[dict(address=a, revision=rev, changed=when) for a, rev, when in rows]
        )


def draft(store, data):
    """Tombstones retain the version after clearing, so an old tab cannot revive a draft."""
    address = data.get("address", "")
    if not isinstance(address, str) or not re.fullmatch(
        r"(?:new:(?:[a-f0-9]{64}|blank)|task:[a-f0-9]{32}:[a-f0-9]{0,32}:(?:chat|stage|[a-f0-9]{32}))",
        address,
    ):
        raise Block("Проверьте адрес черновика")
    with store.mutex, store.db:
        if address.startswith("task:"):
            _, key, node, _ = address.split(":")
            task = store.get(key)
            if node and not any(
                entry["id"] == node for entry in (task.get("plan") or {}).get("items", [])
            ):
                raise Block("Подзадача больше не входит в план")
        row = store.db.execute(
            "SELECT rev,body,request FROM drafts WHERE address=?", (address,)
        ).fetchone()
        version, body, request = row or (0, "", None)
        if "drafts" in policy(store.home)[0]["disabled"]:
            raise Block("Профиль запрещает сохранение черновиков")
        if "body" not in data:
            return dict(address=address, revision=version, body=body, request=request)
        incoming = data["body"]
        if not isinstance(incoming, str):
            raise Block("Неверный формат черновика")
        if incoming:
            clean(incoming, 64000)
            if address.startswith("task:"):
                from .profile import validate

                validate(store.home, task, "read")
                question = address.rsplit(":", 1)[-1]
                if question not in ("stage", "chat") and (
                    question != (task.get("question") or {}).get("id") or node != (task.get("focus") or "")
                ):
                    raise Block("Вопрос устарел или ответ уже принят")
        if data.get("request") and data["request"] == request and incoming == body:
            return dict(address=address, revision=version)
        compare(dict(revision=version), data.get("revision"))
        request = clean(data["request"], 100)
        store.db.execute(
            "INSERT OR REPLACE INTO drafts VALUES (?,?,?,?,?)",
            (address, version + 1, incoming, request, time.time()),
        )
        return dict(address=address, revision=version + 1)
