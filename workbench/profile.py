"""Rules come from user input or a separate local policy. Agent output cannot edit them."""

import json
import os
import re
import time
import uuid
from pathlib import Path

from gigacode2api.policy import pinned_command

from .paths import (
    PRIVATE,
    Block,
    clean,
    digest,
    extra_target,
    folder,
    identity,
    inventory,
    read,
    relative,
    split_directory,
    stamp,
    target,
)
from .runner import executable, run

DEFAULT = {
    "projects": {},
    "maxWorkers": 2,
    "disabled": [],
    "checks": {},
    "strict": False,
    "requiredSkills": [],
    "turnSeconds": 180,
    "maxSteps": 80,
    "maxRestarts": 2,
    "rotateAfter": 12,
}


def unique_entries(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("ambiguous policy")
    return values


def project_rules(p):
    seen = set()
    for path, config in p["projects"].items():
        root = Path(path)
        if (
            not root.is_absolute() or ".." in root.parts or "\0" in path
            or path.startswith(("//", "\\\\"))
            or not isinstance(config, dict)
            or type(config.get("requireSpec", False)) is not bool
            or config.get("scenarioExport", "allow") not in ("deny", "structure", "allow")
        ):
            raise ValueError("invalid project rule")
        # A policy root may be temporarily offline. Resolve existing aliases.
        root = root.resolve(strict=False)
        if root in seen:
            raise ValueError("ambiguous project rule")
        seen.add(root)
        if config.get("requireSpec"):
            yield root


def requires_spec(p, source, labels=(), note="", directories=None):
    """Use the source project for a feature, even before a worktree exists."""
    protected = set(project_rules(p))
    parents = {root for root in protected if source.is_relative_to(root)}
    if protected:
        targets = []
        for label in labels:
            if label != "@note":
                row, tail = split_directory(label, directories)
                targets.append(extra_target(source, row, tail, True) if row else source.joinpath(*relative(label)))
        if note:
            targets.append(Path(note))
        for path in targets:
            if any(path.is_relative_to(root) for root in protected - parents):
                raise Block("Для записи в другой проект с обязательным OpenSpec откройте его отдельно.")
    return p.get("requireSpec", False) or bool(parents)


def policy(home):
    try:
        raw = read(home / "policy.json")
        p = {**DEFAULT, **(json.loads(raw, object_pairs_hook=unique_entries) if raw is not None else {})}
        if (
            set(p)
            - set(DEFAULT)
            - {
                "isolatedAgent",
                "isolatedClaude",
                "requiredCheck",
                "requireSpec",
                "allowedRoots",
                "apiAllowed",
                "agentAllowed",
                "progressRoots",
            }
        ):
            raise ValueError()
        if not (
            isinstance(p["checks"], dict)
            and isinstance(p["disabled"], list)
            and isinstance(p["requiredSkills"], list)
            and isinstance(p["strict"], bool)
            and isinstance(p["projects"], dict)
            and type(p.get("requireSpec", False)) is bool
            and isinstance(p.get("progressRoots", []), list)
            and all(isinstance(s, str) for s in p.get("progressRoots", []))
            and type(p["maxWorkers"]) is int
            and 1 <= p["maxWorkers"] <= 4
        ):
            raise ValueError()
        tuple(project_rules(p))
        if "apiAllowed" in p:
            access = p["apiAllowed"]
            if not isinstance(access, dict) or not all(
                Path(root).is_absolute() and isinstance(addresses, list)
                and all(isinstance(url, str) for url in addresses)
                for root, addresses in access.items()
            ):
                raise ValueError()
        if "agentAllowed" in p:
            access = p["agentAllowed"]
            if not isinstance(access, dict) or not all(
                Path(root).is_absolute() and isinstance(keys, list)
                and all(isinstance(key, str) for key in keys)
                for root, keys in access.items()
            ):
                raise ValueError()
        for k, maximum in dict(
            maxSteps=500, maxRestarts=5, turnSeconds=1800, rotateAfter=40
        ).items():
            if type(p[k]) is not int or not (1 <= p[k] <= maximum):
                raise ValueError()
        return p, stamp(raw)
    except (OSError, ValueError, TypeError, RuntimeError) as e:
        raise Block("Проверьте локальный policy.json. Запуск остановлен.") from e


def project(home, value):
    from .features import pool

    root = folder(value)
    p, _ = policy(home)
    if (
        root == home
        or root in home.parents
        or home in root.parents
        or root == Path.home()
        or root.is_relative_to(pool(home))
        or any(
            re.fullmatch(r"aw-trees-[0-9a-f]{12}|\.stolz-import-[0-9a-f]{32}", part.casefold())
            for part in root.parts
        )
    ):
        raise Block("Выберите отдельную рабочую папку без хранилища Stolz AI")
    if "allowedRoots" in p and str(root) not in p["allowedRoots"]:
        raise Block("Папка не разрешена локальным профилем")
    return root


def skills(root):
    result = {}
    for folder_name in (".agents", ".gigacode"):
        directory = root / folder_name / "skills"
        if not directory.is_dir():
            continue
        folder(str(directory))
        for sub in sorted(directory.iterdir()):
            if (
                not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", sub.name)
                or sub.name.startswith(".")
                or not sub.is_dir()
            ):
                continue
            folder(str(sub))
            if (sub / "SKILL.md").is_file():
                result.setdefault(
                    sub.name, (sub / "SKILL.md").relative_to(root).as_posix()
                )
    return result


def skill_text(root, names):
    found = skills(root)
    result = {}
    for name in sorted(set(names)):
        if name not in found:
            raise Block("Не найден обязательный навык " + str(name))
        result[name] = clean(read(root / found[name]), 40000)
    if sum(map(len, result.values())) > 64000:
        raise Block("Навыки не помещаются в контекст. Сократите набор.")
    return result


def instructions(root, labels, directories=None, note=""):
    dirs = {(root, root, "")}
    for label in labels:
        if label == "@note":
            if not note or Path(note).is_relative_to(root):
                continue
            row = next((r for r in directories or [] if Path(note).is_relative_to(r["path"])), None)
            if not row:
                continue
            tail = Path(note).relative_to(row["path"]).as_posix()
        else:
            row, tail = split_directory(label, directories)
        if row:
            extra_target(root, row, tail, True)
        base = Path(row["path"]) if row else root
        prefix = row["alias"] + "/" if row else ""
        current = base
        dirs.add((base, base, prefix))
        for item in relative(tail)[:-1]:
            current = current / item
            dirs.add((current, base, prefix))
    rules = {}
    for directory, base, prefix in sorted(dirs):
        for name in ("AGENTS.md", "GIGACODE.md"):
            path = directory / name
            content = read(path)
            if content:
                rules[prefix + path.relative_to(base).as_posix()] = clean(content, 40000)
    return rules


def change_names(root):
    spec = root / "openspec" / "changes"
    changes = []
    if spec.is_dir():
        folder(str(spec))
        changes = sorted(
            x.name
            for x in spec.iterdir()
            if x.is_dir()
            and x.name != "archive"
            and re.fullmatch("[a-z][a-z0-9-]*", x.name)
        )
    return changes


def inspect_project(home, root):
    root = project(home, root)
    p, _ = policy(home)
    changes = change_names(root)
    return dict(
        root=str(root),
        files=inventory(root, limit=2000),
        skills=list(skills(root)),
        requiredSkills=p["requiredSkills"],
        changes=changes,
        checks=list(p["checks"]),
        requiredCheck=p.get("requiredCheck"),
        preferences=[
            key
            for key, base in (("owner", home), ("project", root))
            if (base / "DECISION_POLICY.md").is_file()
        ],
        requireSpec=requires_spec(p, root),
    )


def route_disabled(p, route):
    # Existing profiles which forbid headless calls must also cover CLI resume.
    blocked = set(p["disabled"])
    if route == "auto":
        # A native tools session cannot enforce per-operation exclusions.
        return bool(
            blocked.intersection(
                {
                    "auto",
                    "cli",
                    "steps",
                    "agent",
                    "code",
                    "write",
                    "read",
                    "ask",
                    "status",
                    "list",
                    "search",
                    "replace",
                    "verify",
                    "finish",
                    "shell",
                }
            )
        ) or (p.get("allowedRoots") is not None and not p["strict"])
    return route in blocked or (route == "cli" and "steps" in blocked)


def create(home, data, feature=None, *, preflight=False, directories=None):
    p, version = policy(home)
    root = folder(data["root"]) if feature else project(home, data["root"])
    mode = data["mode"]
    route = data["route"]
    if (mode == "agent") != (route == "auto"):
        raise Block("Для прямых инструментов выберите доверенный режим GigaCode · Авто")
    if mode not in ("analysis", "document", "code", "agent") or route not in (
        "auto",
        "cli",
        "acp",
        "steps",
        "manual",
    ):
        raise Block("Неизвестный режим")
    if mode in p["disabled"] or route_disabled(p, route):
        raise Block("Режим запрещён локальной политикой")
    if "read" in p["disabled"] or (mode != "analysis" and "write" in p["disabled"]):
        raise Block("Чтение или запись недоступны для выбранного профиля")
    if p["strict"] and route != "manual":
        pinned_command(p.get("isolatedAgent"))
    answer_by = data.get("answerBy", "user")
    if answer_by not in ("agent", "user") or (
        answer_by == "agent"
        and (
            route == "manual"
            or {"steps", "cli", "subagent", "ask"}.intersection(p["disabled"])
        )
    ):
        raise Block("Выбранный способ ответа недоступен для текущего профиля")
    note = data.get("note", "").strip()
    labels = data.get("write", [])
    if not isinstance(labels, list) or len(labels) > 80:
        raise Block("Выберите до 80 файлов")
    if mode == "analysis" and (labels or note):
        raise Block("В профиле анализа запись запрещена")
    if mode == "code" and not labels:
        raise Block("Укажите разрешённые для изменения файлы")
    if mode == "document" and not note:
        raise Block("Укажите целевой документ")
    if mode == "document" and labels:
        raise Block("В этом профиле доступна только запись документа")
    if note:
        dest = Path(note)
        if dest.suffix.lower() not in (".md", ".txt", ".rst", ".csv"):
            raise Block("Выберите текстовый документ .md, .txt, .rst или .csv")
        relative(dest.name)
        parent = project(home, str(dest.parent))
        note = str(parent / dest.name)
        if root == parent or root in parent.parents:
            local_note = Path(note).relative_to(root)
            relative(local_note.as_posix())
            if local_note.parts[0].casefold() == "openspec":
                raise Block("Документы OpenSpec защищены от записи исполнителя")
        if dest.name.casefold() in (
            "agents.md",
            "gigacode.md",
            "skill.md",
            "decision_policy.md",
        ):
            raise Block("Файл правил нельзя выбрать в качестве заметки")
    names = set(data.get("skills", [])) | set(p["requiredSkills"])
    check = p.get("requiredCheck") or data.get("check", "")
    if check:
        pinned_command(p["checks"].get(check))
    change = data.get("change", "")
    if not isinstance(change, str) or change and not re.fullmatch("[a-z][a-z0-9-]{0,100}", change):
        raise Block("Некорректное имя изменения")
    choice = data.get("scope", {})
    if not isinstance(choice, dict) or (not change and choice):
        raise Block("Для выбранных пунктов укажите изменение OpenSpec")
    source = Path(feature["source"]) if feature else root
    mandatory = requires_spec(p, source, labels, note, directories)
    goal = clean(data["goal"].strip())
    from .models import selection
    from .research import configure

    consultation = configure(home, root, data, p)
    models = selection(data, p)
    if preflight:
        for label in labels:
            if label == "@note":
                raise Block("Укажите заметку отдельным полем")
            relative(label)
        return
    texts = skill_text(root, names)
    t = dict(
        id=feature["key"] if feature else uuid.uuid4().hex,
        feature=feature,
        created=time.time(),
        revision=1,
        generation=0,
        root=str(root),
        root_id=identity(root),
        note=note,
        note_id=identity(parent) if note else None,
        goal=goal,
        decisions=[],
        answerBy=answer_by,
        consultation=consultation,
        models=models,
        question=None,
        mode=mode,
        write=sorted(set(labels)) + (["@note"] if note else []),
        route=route,
        state="queued" if route != "manual" else "manual",
        skills={k: digest(v) for k, v in texts.items()},
        check=check,
        change=change,
        scopeChoice=choice,
        withoutSpec=not change and not mandatory,
        policy=version,
        reads={},
        modified={},
        proofs=[],
        restarts=0,
        steps=0,
        session=None,
        inflight=None,
        memory=[],
        result="",
        reason="",
        repeat=0,
        prior="",
        required=[clean(x.strip(), 160) for x in data.get("required", []) if x.strip()][
            :30
        ],
        spec_version=None,
        workspace=None,
        last_fault="",
        cycles=0,
    )
    if "@note" in labels:
        raise Block("Укажите заметку отдельным полем")
    if directories:
        from . import directories as access, providers

        t["directories"] = directories
        access.validate(home, t, p, connection=providers.connection(data).id)
    t["rules"] = {k: digest(v) for k, v in instructions(root, t["write"], directories, note).items()}
    for label in t["write"]:
        path = target(t, label, True)
        before = read(path)
        if before is not None and PRIVATE.search(before):
            raise Block("Целевой файл может содержать секрет")
        t["reads"][label] = stamp(before)
    return t


def validate(home, t, action=None):
    p, current = policy(home)
    if (
        current != t["policy"]
        or action in p["disabled"]
        or t["mode"] in p["disabled"]
        or route_disabled(p, t["route"])
    ):
        raise Block(
            "Политика изменилась или запретила действие. Создайте задачу с актуальными правами."
        )
    if t.get("feature"):
        from .features import bound

        project(home, t["feature"]["source"])
        r = folder(t["root"])
        bound(
            t["feature"],
            r,
            full=action in (None, "finish", "accept", "write", "verify", "apiModels"),
        )
    else:
        r = project(home, t["root"])
    source = Path(t["feature"]["source"]) if t.get("feature") else r
    if t.get("directories"):
        from . import directories

        directories.validate(home, t, p)
    mandatory = requires_spec(p, source, t["write"], t.get("note", ""), t.get("directories"))
    if t.get("withoutSpec") and (mandatory or t.get("change") or t.get("scopeChoice") or t.get("spec_version")):
        raise Block("Проверьте обязательность и выбранное изменение OpenSpec")
    if identity(r) != t["root_id"]:
        raise Block("Корень проекта изменился")
    texts = skill_text(r, t["skills"])
    if {k: digest(v) for k, v in texts.items()} != t["skills"]:
        raise Block("Навык изменился. Требуется повторный выбор профиля.")
    rules = instructions(r, t["write"], t.get("directories"), t.get("note"))
    if {k: digest(v) for k, v in rules.items()} != t.get("rules"):
        raise Block("Изменились AGENTS.md или GIGACODE.md. Требуется новая задача.")
    return p, {**texts, **rules}


def spec_text(t):
    if not t["change"]:
        return {}
    root = Path(t["root"])
    base = root / "openspec" / "changes" / t["change"]
    folder(str(base))
    result = {}
    total = 0
    folder(str(base / "specs"))
    labels = [
        "proposal.md",
        "design.md",
        "tasks.md",
        *inventory(base / "specs", limit=1001),
    ]
    if len(labels) > 1003:
        raise Block("Слишком много документов OpenSpec для одного изменения")
    for i, label in enumerate(labels):
        path = (base if i < 3 else base / "specs") / label
        document = clean(read(path), 1_000_000)
        total += len(document)
        if total > 4_000_000:
            raise Block("Материалы OpenSpec превышают лимит чтения")
        result[path.relative_to(root).as_posix()] = document
    if len(result) <= 3:
        raise Block("В изменении отсутствуют спецификации")
    return result


def spec_gate(t, check, require_complete=False):
    if not t["change"]:
        raise Block("Не указано изменение OpenSpec")
    root, name = Path(t["root"]), t["change"]
    if t.get("specProgram"):
        from .bootstrap_tools import bound_command

        cli = bound_command(t["specProgram"])
    else:
        cli = [executable("openspec")]
    env = dict(os.environ, OPENSPEC_TELEMETRY="0", DO_NOT_TRACK="1")

    def get(*args):
        rc, data = run([*cli, *args], root, check, env=env)
        if rc:
            raise Block("Не пройдена проверка OpenSpec")
        try:
            return json.loads(data)
        except ValueError as exc:
            raise Block("Некорректный ответ OpenSpec") from exc

    listing = get("list", "--json")
    status = get("status", "--change", name, "--json")
    state = get("instructions", "apply", "--change", name, "--json")
    if (
        any(
            Path((x.get("root") or {}).get("path", "/")).resolve() != root
            for x in (listing, status, state)
        )
        or name not in {x["name"] for x in listing.get("changes", [])}
        or state.get("schemaName") != "spec-driven"
        or status.get("schemaName") != "spec-driven"
        or status.get("changeName") != name
        or state.get("changeName") != name
        or Path(state.get("changeDir", "/")).resolve()
        != root / "openspec" / "changes" / name
        or not status.get("isPlanningComplete", status.get("isComplete"))
        or state.get("state") not in ("ready", "all_done")
        or status.get("lifecycleError")
        or status.get("missingArtifacts")
        or state.get("lifecycleError")
        or state.get("missingArtifacts")
        or not isinstance(state.get("progress"), dict)
        or type(state["progress"].get("remaining")) is not int
        or (state.get("lifecycle") or {}).get("before")
    ):
        raise Block(
            "OpenSpec не готов или указывает на другой проект. Проверьте изменение."
        )
    if require_complete and (
        state["state"] != "all_done" or state["progress"]["remaining"]
    ):
        raise Block("Пункты изменения OpenSpec ещё открыты")
    if run(
        [*cli, "validate", "--all", "--strict", "--no-interactive"], root, check, env=env
    )[0]:
        raise Block("Строгая валидация OpenSpec не прошла")
    return state["progress"]
