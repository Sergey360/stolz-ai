"""Versioned browser API. Old read routes remain available to the command-line client."""

import re
from pathlib import Path

from . import (
    VERSION,
    conversation,
    directories,
    packets,
    planning,
    preferences,
    progress,
    scope,
    shortcuts,
    stages,
    views,
    window,
)
from .paths import Block, clean
from .profile import inspect_project, policy, project, validate


def error_code(message):
    from . import studio_sharing
    if code := studio_sharing.error_code(message):
        return code
    if message == views.UNAVAILABLE:
        return "windowTarget"
    cases = (
        ("opinionRequired", "обязательного рецензента|Всего доступно до трёх"),
        ("opinionDistinct", "разные подтверждённые получатели"),
        ("opinionConflict", "рецензенты разошлись|одного участка выберите"),
        ("routeBusy", "перед передачей|смена исполнителя недоступна"),
        ("routeSame", "Для резерва выберите другое"),
        ("routeQuota", "отклонён по лимиту"),
        ("dirAuto", "В режиме «Авто» нельзя запретить запись"),
        ("dirClient", "не подтвердил поддержку дополнительных папок|не принимает выбранный путь"),
        ("dirRemoved", "папка отключена"),
        ("acp", "учётные данные от клиента ACP"),
        ("qwenVersion", "Установите Qwen Code CLI"),
        ("qwenEndpoint", "Проверьте адрес модели в Qwen"),
        ("agentTools", "встроенных инструментов|встроенные инструменты"),
        ("agentTurn", "ответ CLI|противоречивый ответ|неполный ответ"),
        ("agentSetup", "подключен|исполняемый файл (codex|qwen)|профиль CLI"),
        ("secret", "секрет|чувствител"),
        ("stale", "устарел|другом окне|изменил|прежнему|относится к другому"),
        ("spec", "openspec|сценари|привязк"),
        ("login", "авторизаци|войдите|нужен вход|требуется вход"),
        ("unknown", "сверьте последствия|не установлен|неизвестен"),
        ("policy", "политик|запрещ|прав доступа"),
        ("model", "модел|reasoning|каталог"),
        ("busy", "занят|дождитесь|остановк|сначала заверши"),
        ("path", "папк|пут[ьи]|корень|проект|каталог"),
        ("input", "формат|недопустим|укажите|выберите|длин|заполн"),
        ("budget", "лимит|бюджет|резерв"),
        ("missing", "не найден|не установлен|недоступ"),
        ("check", "проверк|доказательств|приёмк"),
    )
    return next(
        (code for code, pattern in cases if re.search(pattern, message, re.I)),
        "operation",
    )


def card(entry):
    source = entry.get("source") or entry["root"]
    return dict(
        entry,
        projectKey=preferences.project_key(
            source, entry.get("sourceId") or entry["root_id"]
        ),
        projectName=Path(source).name,
        reasonCode=error_code(entry["reason"]) if entry["reason"] else "",
    )


def content(app, key, after=None, target=None):
    """Read a single conversation without polling the profile or its task list."""
    from .server import details

    store = app.store
    with store.mutex:
        if target is not None:
            checked = views.check(store, target)
            if not key or checked.get("id") != key:
                raise Block(views.UNAVAILABLE)
        rows = store.cards([key])
        if not rows:
            return {"current": None}
        result = {
            "current": details(app, key, paged=True),
            "selected": card(rows[0]),
            "events": store.page(key, after=after),
        }
        if target and target.get("node") and target["node"] != result["current"].get("focus"):
            stage = planning.detail(store.get(key), target["node"])
            result["preview"] = {k: stage[k] for k in ("id", "goal", "state", "result")}
        elif target and target["kind"] == "task" and result["current"].get("focus"):
            # A pinned root is a message to the coordinator. Never offer the
            # active child's question or send the root's draft to that child.
            parent = planning.root(store.get(key))
            result["coordinator"] = True
            result["current"].update(
                focus="", goal=parent["goal"], result=parent.get("result", ""),
                question=None, decisions=parent.get("decisions", []),
                queue=[r for r in result["current"]["queue"] if not r["node"]],
            )
        return result


def desktop_content(app, data):
    store = app.store
    with store.mutex:
        key = data["id"]
        target = data.get("windowView")
        if target is None:
            rows = store.cards([key])
            if not rows:
                raise Block(views.UNAVAILABLE)
            row = rows[0]
            target = dict(views.base(store), kind="task", project=views.key_for(row), id=key)
            if row.get("focus"):
                target.update(kind="stage", node=row["focus"])
        return content(app, key, data.get("after"), target)


def snapshot(app, data):
    store, key = app.store, data.get("id")
    with store.mutex:
        if "windowView" in data:
            dest = views.check(store, data["windowView"], full=bool(data.get("open")))
            if (key or "") != dest.get("id", ""):
                raise Block(views.UNAVAILABLE)
        changes = store.changes(data.get("cursor"))
        active = dict(app.active)
        state = dict(
            cursor=store.cursor(),
            active=active,
            waiting=dict(app.waiting),
            login=app.login,
            fault=bool(app.fault),
            busy=app.busy,
        )
        full = changes is None or len(changes) > 90
        if not full and not changes and not data.get("open"):
            return state
        if full or changes:
            state["attention"] = store.attention_counts()
        if full or None in changes:
            p, _ = policy(app.home)
            from . import teams

            state.update(
                settings=preferences.get(store),
                teams=teams.summary(store),
                shortcutOffer=shortcuts.offered(app.home, app.argv),
                navigation=preferences.groups(store),
                version=VERSION,
                strict=p["strict"],
                limit=p["maxSteps"],
                maxRestarts=p["maxRestarts"],
                home=str(app.home),
                turnSeconds=p["turnSeconds"],
                disabled=p["disabled"],
                workers=app.limits()[0],
                maxWorkers=p["maxWorkers"],
                profile=store.setting("profileId"),
                windowProtocol=views.VERSION,
                connections=app.providers.info(),
                pendingTrees=[
                    item
                    for phase, item in store.features()
                    if phase in ("creating", "removing", "inspect")
                ],
            )
        if full:
            batch = store.cards(limit=121)
            state.update(
                reset=True, tasks=[card(t) for t in batch[:120]], more=len(batch) > 120
            )
        elif changes:
            affected = [k for k in changes if k]
            latest = [card(t) for t in store.cards(affected)]
            state.update(
                tasks=latest, removed=sorted(set(affected) - {t["id"] for t in latest})
            )
        if key and (full or key in changes or data.get("open")):
            state.update(content(app, key, None if full else data.get("after")))
        return state


def coverage(app, data):
    evidence = {}
    certified = []
    may_write = False
    stale = False
    if data.get("id"):
        t = app.store.get(data["id"])
        limits, _ = validate(app.home, t)
        if data.get("change") and data["change"] != t["change"]:
            t = {**t, "change": clean(data["change"], 101), "scopeChoice": {}}
    else:
        root = project(app.home, data["root"])
        t = dict(root=str(root), change=clean(data["change"], 101))
    book = scope.index(t)
    stale = bool(
        t.get("scopeChoice", {}).get("version")
        and t["scopeChoice"]["version"] != book["version"]
    )
    try:
        catalog = planning.obligations(t, book)
        if data.get("id") and t.get("scopeChoice"):
            from .operations import check_snapshot

            evidence = progress.evidence(t, book)
            try:
                check_snapshot(t)
            except (Block, OSError):
                stale = True
            if not stale and not t.get("syncIntent"):
                certified = sorted(progress.confirmed(t, book, evidence))
                may_write = bool(t["state"] == "done" and progress.allowed(t, limits))
    except Block:
        catalog = {}
    return dict(
        version=book["version"],
        files=book["files"],
        evidence=evidence,
        confirmed=certified,
        canMark=may_write,
        stale=stale,
        tasks=list(book["tasks"].values()),
        scenarios=[
            {k: v for k, v in row.items() if k not in ("text", "rule")}
            for row in book["scenarios"].values()
        ],
        choices=t.get("scopeChoice", {}),
        outcomes=list(catalog.values()),
    )


def api(app, method, data):
    store = app.store
    if method == "desktop-content":
        return desktop_content(app, data)
    if method == "workspace":
        return snapshot(app, data)
    if method == "tasks":
        offset = data["offset"]
        if type(offset) is not int or not 0 <= offset < 2**31:
            raise Block("Неверная страница списка")
        with store.mutex:
            search = data.get("search", "")
            if not isinstance(search, str) or len(search) > 512:
                raise Block("Недопустимый формат поиска")
            if (not search or offset) and data.get("cursor") != store.cursor():
                return dict(reset=True)
            rows = store.cards(
                offset=offset,
                limit=121,
                search=search,
                pending=data.get("pending") is True,
            )
            return dict(
                items=[card(t) for t in rows[:120]],
                more=len(rows) > 120,
                cursor=store.cursor(),
            )
    if method == "attention":
        offset = data.get("offset", 0)
        if type(offset) is not int or not 0 <= offset < 2**31:
            raise Block("Неверная страница событий")
        with store.mutex:
            if offset and data.get("cursor") != store.cursor():
                return dict(reset=True)
            rows = store.attention(offset=offset, limit=121)
            return dict(
                items=[card(t) for t in rows[:120]],
                more=len(rows) > 120,
                cursor=store.cursor(),
                counts=store.attention_counts(),
            )
    if method == "seen":
        store.mark_read(data["id"], data["event"])
        return dict(ok=True)
    if method == "desktop-shortcuts":
        return shortcuts.handle(app, data)
    if method == "settings":
        return preferences.update(store, data)
    if method == "navigate":
        return preferences.navigate(store, data)
    if method == "drafts":
        return preferences.drafts(store, data)
    if method == "draft":
        return preferences.draft(store, data)
    if method == "project-directories":
        return directories.save(app, data)
    if method == "task-directories":
        return directories.apply(app, data)
    if method == "inspect":
        if "id" in data:
            from .profile import change_names

            t = store.get(data["id"])
            if t.get("released") or t.get("exerciseKind"):
                raise Block("Рабочее дерево недоступно для выбора изменения")
            validate(app.home, t)
            return dict(root=t["root"], changes=change_names(Path(t["root"])), requireSpec=True)
        info = inspect_project(app.home, data["root"])
        info.update(preferences.describe(app.home, info["root"]))
        info.update(directories.describe(store, info["key"]))
        return info
    if method == "message":
        return conversation.enqueue(app, data)
    if method == "message-status":
        return dict(message=conversation.lookup(store, data))
    if method == "withdraw-decision":
        return conversation.withdraw_decision(app, data)
    if method == "withdraw":
        return conversation.withdraw(app, data)
    if method == "history":
        return store.page(data["id"], data.get("before"), data.get("after"))
    if method == "results":
        return store.result_page(data["id"], data.get("before"))
    if method == "coverage":
        return coverage(app, data)
    if method == "mark":
        return progress.synchronize(app, data)
    if method == "bind":
        return scope.bind(app, data)
    if method in ("remove-preview", "remove"):
        from . import removal

        return (removal.preview if method == "remove-preview" else removal.confirm)(app, data)
    if method == "plan":
        return stages.edit(app, data)
    if method == "stage":
        t = store.get(data["id"])
        return planning.detail(t, data["node"])
    if method == "material":
        t = store.get(data["id"])
        limits, _ = validate(app.home, t, "read")
        if "read" in limits["disabled"]:
            raise Block("Чтение запрещено")
        descriptor, excerpt = planning.material(
            t, data["material"], planning.root(t)["write"]
        )
        return dict(material=descriptor, excerpt=excerpt)
    if method == "package":
        t = store.get(data["id"])
        return packets.preview(app, t, planning.item(t, data["node"]))
    if method == "window":
        return window.change(app, data)
    if method == "preferences":
        return preferences.get(store)
    if method == "submit-status":
        return dict(id=app.submitted(data["request"]))
    raise Block("Неизвестный метод")
