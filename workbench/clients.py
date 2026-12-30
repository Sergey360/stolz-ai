"""Local CLI discovery. A candidate is never permission to execute a command."""

import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from gigacode2api.runner import command

from . import volumes
from .paths import Block, clean, digest, link
from .profile import policy, route_disabled

NAMES = ("gigacode", "codex", "qwen", "claude")
SETTING = "clientDiscovery"
CHANGED = "Выбранный CLI изменился. Проверьте подключение и выберите программу заново."
INVALID = "Укажите локальный исполняемый файл нужного CLI за пределами проекта."
AMBIGUOUS = "Найдено несколько установок CLI. Выберите одну в настройках подключений."
MISSING = "Клиент не найден. Укажите путь к CLI в настройках подключений."


@dataclass(frozen=True)
class Candidate:
    path: Path
    original: Path
    source: str
    fingerprint: str
    physical: tuple

    def public(self):
        # A local path is an execution detail. The user can distinguish copies
        # by directory order, file type and a short installation identifier.
        return dict(id=self.fingerprint, source=self.source, file=self.original.name)


def preferences(store):
    return store.setting(SETTING, default=dict(revision=0, automatic=True, dismissed=False, pins={}))


def excluded(store, limits):
    roots = set(limits["projects"]) | set(limits.get("allowedRoots", []))
    roots.update(limits.get("agentAllowed", {}))
    roots.update(limits.get("apiAllowed", {}))
    with store.mutex:
        for record, in store.db.execute("SELECT value FROM settings WHERE key LIKE 'directories:%'"):
            roots.update(r["path"] for r in json.loads(record)["items"])
        for item in store.setting("navigation", default={}).get("projects", {}).values():
            roots.add(item["root"])
        for root, source in store.db.execute(
            "SELECT DISTINCT json_extract(body,'$.root'),json_extract(body,'$.source') FROM cards"
        ):
            roots.update((root, source))
    return frozenset(Path(p) for p in roots if p) | {store.home}


def local(raw):
    if (not isinstance(raw, str) or not raw or len(raw) > 4096 or not raw.isprintable()
            or raw.startswith(("//", "\\")) or ".." in Path(raw).parts):
        return False
    path = Path(raw)
    if not path.is_absolute():
        return False
    if os.name == "nt" and (
        len(path.drive) != 2 or ":" in raw[2:] or any(p.endswith((" ", ".")) for p in path.parts)
    ):
        return False
    return volumes.local(path)


def directories():
    seen = set()
    for pos, entry in enumerate(os.environ.get("PATH", "").split(os.pathsep)[:128], 1):
        if not local(entry) or Path(entry) in seen:
            continue
        seen.add(Path(entry))
        yield Path(entry), "PATH " + str(pos)
    home = Path.home()
    if os.name == "nt":
        known = [home / ".local/bin", home / ".cargo/bin"]
        if local(os.environ.get("APPDATA")):
            known.append(Path(os.environ["APPDATA"]) / "npm")
        if local(os.environ.get("LOCALAPPDATA")):
            base = Path(os.environ["LOCALAPPDATA"]) / "Programs"
            known.extend(base / n / "bin" for n in ("GigaCode", "Codex", "Qwen", "Claude"))
    else:
        known = [home / ".local/bin", home / ".npm-global/bin", home / ".cargo/bin",
                 Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin")]
    for pos, directory in enumerate(known, 1):
        if local(str(directory)) and directory not in seen:
            yield directory, "CLI " + str(pos)


def names(key):
    return tuple(key + ext for ext in ((".exe", ".cmd", ".bat") if os.name == "nt" else ("",)))


def outside(path, roots):
    return path.parent != Path.cwd() and not any(path.is_relative_to(r) for r in roots)


def candidate(key, raw, source, roots):
    """Reject before following links. Allow a local POSIX package-manager alias
    only after every component and its final target have been checked.
    """
    if key not in (*NAMES, "git", "openspec", "node") or not local(raw):
        return None
    original = path = Path(raw)
    if (path.name.lower() if os.name == "nt" else path.name) not in names(key):
        return None
    try:
        for _ in range(12):
            if not volumes.local(path) or not outside(path, roots):
                return None
            for part in (*reversed(path.parents), path):
                info = part.lstat()
                if link(info):
                    if os.name == "nt" or not stat.S_ISLNK(info.st_mode):
                        return None
                    target = os.readlink(part)
                    if target.startswith(("//", "\\")):
                        return None
                    path = Path(os.path.normpath(part.parent / target / path.relative_to(part)))
                    break
                if os.name != "nt":
                    if info.st_uid not in (0, os.geteuid()):
                        return None
                    if info.st_mode & stat.S_IWOTH and not (
                        stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_ISVTX and part != path.parent
                    ):
                        return None
                if part != path and not stat.S_ISDIR(info.st_mode):
                    return None
            else:
                if not stat.S_ISREG(info.st_mode) or not os.access(path, os.X_OK):
                    return None
                if os.name == "nt" and path.suffix.casefold() in (".cmd", ".bat"):
                    command([path])
                physical = (info.st_dev, info.st_ino)
                stamp = (os.path.normcase(str(path)), physical, info.st_mtime_ns, info.st_size)
                return Candidate(path, original, source, digest(repr(stamp)), physical)
        return None
    except (OSError, ValueError, RuntimeError, Block):
        return None


class SearchTimeout(Block):
    pass


@volumes.snapshot
def scan(keys, roots):
    deadline = time.monotonic() + 2.5
    hits = {key: {} for key in keys}
    for directory, source in directories():
        # Check the directory before resolving it or trying any candidate.
        if not outside(directory / "_", roots):
            continue
        if time.monotonic() > deadline:
            raise SearchTimeout("Поиск занял слишком много времени. Укажите путь к CLI.")
        for key, group in hits.items():
            for name in names(key):
                item = candidate(key, str(directory / name), source, roots)
                if item and len(group) < 24:
                    group.setdefault(item.physical, item)
    return {key: list(group.values()) for key, group in hits.items()}


def default(key, roots=()):
    items = scan((key,), roots)[key]
    if not items:
        raise Block(MISSING)
    if len(items) != 1:
        raise Block(AMBIGUOUS)
    return str(items[0].path)


def selected(store, key, automatic):
    if store is None:
        return automatic(key)
    pin = preferences(store)["pins"].get(key)
    limits = policy(store.home)[0]
    roots = excluded(store, limits)
    if key in limits["disabled"]:
        raise Block("Запуск CLI запрещён локальной политикой.")
    if pin:
        item = candidate(key, pin["path"], "manual", roots)
        if not item or item.fingerprint != pin["id"]:
            raise Block(CHANGED)
        return str(item.path)
    path = Path(default(key, roots) if automatic is default else automatic(key))
    if not outside(path, roots):
        raise Block(INVALID)
    return str(path)


def prohibited(limits, key):
    disabled = set(limits["disabled"])
    return (route_disabled(limits, "cli") or key in disabled
            or (key != "gigacode" and limits["strict"]))


def locked(app, key, limits):
    return (key == "gigacode" and (limits["strict"] or bool(app.argv))
            or key == "claude" and "isolatedClaude" in limits)


def options(app, data):
    store = app.store
    with store.mutex:
        config = preferences(store)
        if type(data.get("revision")) is not int or data["revision"] != config["revision"]:
            raise Block("Список подключений изменился. Обновите его.")
        action = data.get("action")
        limits = policy(store.home)[0]
        if action in ("automatic", "dismissed") and type(data.get("value")) is bool:
            config[action] = data["value"]
        elif action in ("pin", "reset"):
            key = data.get("key")
            if (key not in NAMES or locked(app, key, limits) or prohibited(limits, key)
                    or "discovery" in limits["disabled"] or app.busy or app.submitting):
                raise Block("Выбор программы недоступен. Проверьте политику и активные задачи.")
            if action == "reset":
                config["pins"].pop(key, None)
            else:
                roots = excluded(store, limits)
                raw = data.get("path")
                if raw:
                    raw = clean(raw, 4096)
                    item = candidate(key, raw, "manual", roots)
                else:
                    item = next((v for v in scan((key,), roots)[key]
                                 if v.fingerprint == data.get("choice")), None)
                    raw = str(item.original) if item else None
                if not item:
                    raise Block(INVALID)
                config["pins"][key] = dict(path=raw, id=item.fingerprint)
        else:
            raise Block("Проверьте параметры поиска.")
        config["revision"] += 1
        store.setting(SETTING, config)
    return dict(revision=config["revision"])


def inventory(app, *, refresh=False):
    """Metadata only. Profiles.public() also reads credentials; do not call it here."""
    from . import api_profiles

    store = app.store
    with store.mutex:
        limits = policy(app.home)[0]
        config = preferences(store)
        roots = excluded(store, limits)
        profiles = list(app.api_steps.profiles.read().values())
    enabled = "discovery" not in limits["disabled"]
    search = enabled and (refresh or config["automatic"])
    keys = [k for k in NAMES if not prohibited(limits, k) and not locked(app, k, limits)]
    timeout = False
    try:
        matches = scan(keys, roots) if search and keys else {}
    except SearchTimeout:
        matches, timeout = {}, True
    entries = []
    for key in NAMES:
        pin = config["pins"].get(key)
        selected_id = ""
        items = matches.get(key, [])
        fixed = locked(app, key, limits)
        blocked = prohibited(limits, key)
        if blocked or not enabled:
            code = "blocked"
        elif fixed:
            code = "configured"
        elif pin:
            picked = candidate(key, pin["path"], "manual", roots)
            if picked and picked.fingerprint == pin["id"]:
                selected_id = picked.fingerprint
                items = [picked] + [v for v in items if v.physical != picked.physical]
                code = "pinned"
            else:
                code = "changed"
        elif timeout:
            code = "timeout"
        elif not search:
            code = "off"
        elif len(items) > 1:
            code = "choose"
        elif items:
            selected_id = items[0].fingerprint
            code = "found"
        else:
            code = "missing"
        entries.append(dict(key=key, kind="cli", label=app.providers.adapters[key].identity.label,
                            status=code, selected=selected_id, pinned=bool(pin), fixed=fixed,
                            choices=[v.public() for v in items]))
    for row in profiles:
        try:
            api_profiles.allowed(limits, row["base"])
            code = "configured"
        except Block:
            code = "blocked"
        entries.append(dict(key=row["id"], kind="api", label=row["name"], status=code,
                            protocol=row["protocol"], revision=row["revision"]))
    return dict(entries=entries, enabled=enabled, automatic=config["automatic"],
                dismissed=config["dismissed"], revision=config["revision"])


def current_pin(store, key):
    return preferences(store)["pins"].get(key, {}).get("id", "")


def verify_task(app, task):
    key = task.get("connection", {}).get("id", "gigacode")
    if task["route"] == "manual" or key != "gigacode":
        return
    if current_pin(app.store, key) != task.get("clientPin", ""):
        raise Block("В этой задаче использовалась другая установка GigaCode. Верните прежний выбор.")
    if app.argv or policy(app.home)[0]["strict"]:
        return
    path = Path(app.agent()[0])
    info = path.stat()
    generation = digest(repr((str(path), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)))
    if task.setdefault("clientGeneration", generation) != generation:
        raise Block(CHANGED)
