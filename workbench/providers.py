"""Provider boundary. Bind a task to one recipient before reading its inputs."""

import os
import re
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from . import clients, giga, models
from .paths import digest, identity
from .profile import pinned_command, policy, route_disabled
from .runner import Block, Login

executable = clients.default


@dataclass(frozen=True)
class Connection:
    id: str
    label: str
    kind: str
    recipient: str
    auth: str
    quota: str

    def snapshot(self):
        return asdict(self)


GIGACODE = Connection(
    "gigacode",
    "GigaCode CLI",
    "agent",
    "gigacode-cli",
    "gigacode:system",
    "gigacode:system",
)
LOCAL = Connection("manual", "Local", "local", "local", "none", "local")
CODEX = Connection("codex", "Codex CLI", "agent", "openai", "codex:system", "codex:system")
QWEN = Connection("qwen", "Qwen Code CLI", "agent", "qwen-cli", "qwen:system", "qwen:system")
EXTERNAL = {CODEX.id: CODEX, QWEN.id: QWEN}
PROFILES = {GIGACODE.id: GIGACODE, LOCAL.id: LOCAL, **EXTERNAL}


def connection(data):
    manual = data["route"] == "manual"
    saved = data.get("connection", {})
    if not isinstance(saved, dict):
        raise Block("Неизвестный профиль подключения")
    key = data.get("connectionId", saved.get("id", "manual" if manual else "gigacode"))
    expected = PROFILES.get(key) if isinstance(key, str) else None
    if (
        expected is None
        or (expected == LOCAL) != manual
        or (key in EXTERNAL and data["route"] != "cli")
        or (data.get("agentProfile") and key not in EXTERNAL)
    ):
        raise Block("Подключение для этого режима не установлено")
    if "connection" in data and data["connection"] != expected.snapshot():
        raise Block(
            "Назначение исполнителя изменилось. Нужен прежний профиль подключения."
        )
    return expected


def allowed(p, key, root=None):
    if key not in EXTERNAL:
        return
    if p.get("strict") or route_disabled(p, "cli") or key in p["disabled"]:
        raise Block("Профиль запрещает запуск выбранного агента")
    if root is not None and ("agentAllowed" in p or "allowedRoots" in p):
        if key not in p.get("agentAllowed", {}).get(str(Path(root).resolve()), []):
            raise Block("Подключение не разрешено для этого проекта")


def checked_profile(data, p, root=None, store=None):
    key = connection(data).id
    selected = data.get("agentProfile")
    if key not in EXTERNAL:
        if selected:
            raise Block("Сбросьте параметры предыдущего подключения")
        return
    allowed(p, key, root)
    if not (
        isinstance(selected, dict)
        and set(selected) == {"connection", "program", "account", "recipient", "version"}
        and selected.get("connection") == key
        and all(isinstance(s, str) for s in selected.values())
        and all(re.fullmatch(r"[a-f0-9]{64}", selected[k]) for k in ("account", "program"))
        and re.fullmatch(r"[a-zA-Z0-9.:\[\]_-]{1,253}", selected["recipient"])
        and re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][\w.-]+)?", selected["version"])
    ):
        raise Block("Проверьте подключение в настройках и сохраните выбор")
    path = Path(clients.selected(store, key, executable))
    if (root and path.is_relative_to(Path(root).resolve())) or program(path) != selected["program"]:
        raise Block("Изменилась программа агента. Проверьте подключение заново.")


def program(path):
    path = Path(path).resolve(strict=True)
    return digest(str(path) + "|" + str(identity(path)))


def environment():
    """Only provide OS/runtime settings needed for CLI-managed sign-in and networking."""
    permitted = {
        "ALLUSERSPROFILE",
        "APPDATA",
        "COMMONPROGRAMFILES",
        "COMSPEC",
        "COMPUTERNAME",
        "HOMEDRIVE",
        "HOMEPATH",
        "HOME",
        "LANG",
        "LOCALAPPDATA",
        "LOGNAME",
        "PATH",
        "PATHEXT",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PSMODULEPATH",
        "PUBLIC",
        "SHELL",
        "SYSTEMDRIVE",
        "SYSTEMROOT",
        "TEMP",
        "TERM",
        "TMP",
        "TMPDIR",
        "USER",
        "USERNAME",
        "USERPROFILE",
        "WINDIR",
        "USERDOMAIN",
        "XDG_DATA_HOME",
        "XDG_CONFIG_HOME",
        "XDG_STATE_HOME",
        "XDG_RUNTIME_DIR",
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "DBUS_SESSION_BUS_ADDRESS",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "NODE_EXTRA_CA_CERTS",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "TZ",
    }
    return {
        k: v
        for k, v in os.environ.items()
        if k.upper() in permitted or k.upper().startswith("LC_")
    }


class Adapter(Protocol):
    """Implementations must validate their selected recipient and never try another."""

    identity: Connection

    def command(self) -> list[str]: ...
    def catalog(self) -> dict: ...
    def conversation(self, task, sandbox, check, timeout): ...
    def evaluate(self, assignment, prompt, check, timeout, claim): ...


class SignIn:
    """One sign-in gate per credential profile. No credential crosses this boundary."""

    def __init__(self, store, identity):
        self.store = store
        self.label = "GigaCode" if identity == GIGACODE else identity.label
        self.key = "login:" + identity.auth
        old = store.setting("login", default=False) if identity == GIGACODE else False
        self.pending = store.setting(self.key, default=old)
        self.generation = 0
        self.warm = threading.Event()
        self.first = threading.Lock()

    def set_pending(self, pending):
        with self.store.mutex:
            self.generation += 1
            self.warm.clear()
            self.pending = self.store.setting(self.key, pending)

    @contextmanager
    def turn(self, check):
        held = False
        try:
            while not self.warm.is_set():
                check()
                if self.first.acquire(timeout=0.1):
                    held = True
                    break
            check()
            if self.pending:
                raise Login("Ожидается вход в " + self.label)
            try:
                yield
            except Login:
                self.set_pending(True)
                raise
            if held and not self.pending:
                self.warm.set()
        finally:
            if held:
                self.first.release()


class GigaCode:
    identity = GIGACODE

    def __init__(self, app):
        self.app = app
        self.auth = SignIn(app.store, self.identity)

    def command(self):
        p, _ = policy(self.app.home)
        if "gigacode" in p["disabled"]:
            raise Block("Запуск GigaCode запрещён локальной политикой.")
        if p["strict"]:
            return pinned_command(p.get("isolatedAgent"))
        return self.app.argv or [clients.selected(self.app.store, "gigacode", executable)]

    def catalog(self):
        return models.catalog(self.app)

    def conversation(self, task, sandbox, check, timeout):
        return Dialog(self, task, sandbox, check, timeout)

    def direct(self, task, limits):
        from . import native

        return native.task(self.app, task, limits)

    def evaluate(self, assignment, prompt, check, timeout, claim):
        if assignment["connection"] != self.identity.id:
            raise Block("Получатель рецензии изменился")
        with self.auth.turn(check):
            return models.read_only(
                self.command(), assignment["model"], prompt, check, timeout, claim
            )

    def consult(self, task, check, spend):
        from . import questions

        with self.auth.turn(check):
            return questions.consult(self.app.home, task, self.command(), check, spend)


class Dialog:
    """One controlled conversation, either a persistent ACP process or stateless turns."""

    def __init__(self, provider, task, cwd, check, timeout):
        self.provider, self.app, self.t = provider, provider.app, task
        self.cwd, self.check, self.timeout = cwd, check, timeout
        self.client = None
        # GigaCode currently exposes no verified command + postcondition pair.
        self.compaction_channel = None

    def close(self):
        if self.client:
            self.client.close()
            self.client = None

    def ask(self, prompt, before_send):
        t = self.t
        from .window import capabilities

        command, previous = self.provider.command(), t["session"]
        if previous is not None and not self.client:
            self.app.check_owner(t, previous)
        if models.chosen(t):
            sid, raw = models.controlled(
                t,
                "primary",
                command,
                self.cwd,
                prompt,
                self.check,
                self.timeout,
                previous if t["route"] == "cli" else None,
                before_send,
            )
        elif t["route"] == "cli":
            capabilities(t, {}, "json", version=t.get("cliVersion"))
            before_send()
            sid, raw = giga.cli_turn(
                command,
                self.cwd,
                prompt,
                self.check,
                self.timeout,
                previous,
                observe=lambda event: self.observe(event),
            )
        elif t["route"] == "acp":
            if self.client is None:
                self.client = giga.ACP(command, self.cwd, self.check, self.timeout)
                exact = t.get("resumeTurn") or (t.get("delivery") or {}).get("material")
                kind = self.client.start(previous, exact=bool(exact))
                if kind != "resume":
                    t["session_turns"] = 0
                self.app.bind(t, self.client.session, kind)
                self.client.observe = self.observe
                capabilities(t, self.client.info, "acp")
            before_send()
            return self.client.ask(prompt)
        elif t["route"] == "steps":
            capabilities(t, {}, "json", version=t.get("cliVersion"))
            before_send()
            return giga.single(command, self.cwd, prompt, self.check, self.timeout)
        else:
            raise Block("Подключение не поддерживает выбранный режим")
        if t["route"] == "cli":
            self.app.bind(t, sid, "resume" if previous else "new")
        return raw

    def observe(self, event):
        from .window import observe

        observe(self.t, event, channel=self.t["route"])


class Registry:
    def __init__(self, app):
        from .claude import Claude
        from .cli_agents import ManagedAgent
        from .codex import Codex
        from .qwen import Qwen

        self.adapters = {
            GIGACODE.id: GigaCode(app),
            CODEX.id: ManagedAgent(app, CODEX, Codex),
            QWEN.id: ManagedAgent(app, QWEN, Qwen),
            "claude": Claude(app),
        }

    def resolve(self, task):
        identity = connection(task)
        adapter = self.adapters.get(identity.id)
        if not adapter or adapter.identity != identity:
            raise Block("Исполнитель недоступен. Проверьте подключение.")
        return adapter

    def pending(self, task):
        from . import role_calls, teams

        role = "reviewer" if (task.get("reviewStep") or {}).get("state") == "ready" else (
            "planner" if role_calls.needs_plan(task) else "primary"
        )
        step = task.get("reviewStep") or {}
        if role == "reviewer" and step.get("panel"):
            from .panel import next_member

            member = next_member(step)
            if not member["required"]:
                return None
            a = member["role"]
        else:
            a = teams.member(task, role)
        if a and a["connection"] in ("api", "claude"):
            return None
        dest = teams.adapter_data(a) if a else task
        return self.resolve(dest).auth if self.waiting(dest) else None

    def waiting(self, task):
        return connection(task) != LOCAL and self.resolve(task).auth.pending

    def info(self):
        return [
            dict(adapter.identity.snapshot(), login=adapter.auth.pending)
            for adapter in self.adapters.values() if adapter.identity.id in PROFILES
        ]
