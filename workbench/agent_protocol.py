"""Bounded JSON-RPC for managed task clients. Never expose a host tool service."""

import json
import re
import time
from pathlib import Path

from . import providers
from .paths import Block, clean, digest
from .runner import Child, Login, QuotaRejected, Retry, Stop

INCOMPATIBLE = "CLI не подтвердил режим без встроенных инструментов. Проверьте версию."
CHANGED = "Изменился получатель или профиль CLI. Проверьте подключение в настройках."
CHOICE = "CLI не подтвердил выбранную модель или уровень рассуждения."
PROTOCOL = "Получен неполный или противоречивый ответ CLI."
TOOL = "Встроенные инструменты CLI запрещены. Ответ остановлен."
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+-]{0,255}")
QWEN_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+()-]{0,255}")
EFFORT = re.compile(r"[a-z0-9_-]{1,32}")


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise Block(PROTOCOL)
        result[key] = value
    return result


def identifier(value, pattern=MODEL):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise Block(CHOICE)
    return clean(value, 256)


def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", value
    ):
        raise Block("CLI не подтвердил идентификатор сеанса")
    return value


def choice(rows, selected):
    if not selected:
        return
    row = next((r for r in rows if r["id"] == selected["id"]), None)
    if row is None or ("effort" in selected and selected["effort"] not in row["efforts"]):
        raise Block(CHOICE)


def encode(frame):
    return (json.dumps({"jsonrpc": "2.0", **frame}, ensure_ascii=False) + "\n").encode()


def quota_refusal(frame):
    """A rejected request is different from a failed, already started turn."""
    error = frame.get("error")
    if (set(frame) - {"id", "jsonrpc", "error"} or not isinstance(error, dict)
            or set(error) - {"code", "message", "data"} or type(error.get("code")) is not int
            or not isinstance(error.get("message"), str)):
        return False
    data = error.get("data")
    return (isinstance(data, dict) and (
        set(data) == {"code"} and data["code"] in QuotaRejected.CODES
        or data == {"codexErrorInfo": "usageLimitExceeded"}
    ))


class Client:
    dialect = ""
    sid = None
    sample = None
    active = None
    ready = False

    def __init__(self, argv, cwd, check, timeout, salt):
        self.cwd = Path(cwd).resolve()
        self.check, self.timeout, self.salt = check, timeout, salt
        self.argv = argv
        self.number = 0
        self.preface = b""
        self.deadline()
        self.program = providers.program(argv[0])
        command = self.launch()
        check()
        self.child = Child(command, self.cwd, self.environment())

    def environment(self):
        return providers.environment()

    def deadline(self):
        self.check()
        self.until = time.monotonic() + self.timeout
        self.remaining, self.events = 32_000_000, 30_000

    def profile(self, name, recipient, *scope):
        return dict(
            connection=name, program=self.program, recipient=recipient, version=self.version,
            account=digest(json.dumps([self.salt, name, recipient, *scope], sort_keys=True)),
        )

    def require(self, profile):
        self.check()
        if self.binding != profile or providers.program(self.argv[0]) != self.program:
            raise Block(CHANGED)

    def send(self, method, params, before=None):
        self.number += 1
        data = self.preface + encode(dict(method=method, params=params, id=self.number))
        self.preface = b""
        if len(data) > 2_000_000:
            raise Block("Запрос превышает лимит CLI")
        self.check()
        if time.monotonic() >= self.until:
            raise Block("Истекло время подготовки запроса CLI")
        if before is not None:
            before()
        self.child.send(data)

    def read(self):
        line = self.child.read(self.until, self.check)
        self.remaining -= len(line)
        self.events -= 1
        if not line or self.remaining < 0 or self.events < 0:
            raise Block(PROTOCOL)
        try:
            frame = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
        except (ValueError, RecursionError):
            raise Block(PROTOCOL) from None
        if not isinstance(frame, dict) or frame.get("jsonrpc", "2.0") != "2.0":
            raise Block(PROTOCOL)
        if "method" in frame and "id" in frame:
            # There are no permitted server-initiated requests, even in auto mode.
            raise Block(TOOL)
        return frame

    def error(self, detail):
        raise Block(PROTOCOL)

    def notification(self, method, params):
        if not isinstance(method, str) or not isinstance(params, dict):
            raise Block(PROTOCOL)
        if self.sid and params.get("threadId", self.sid) != self.sid:
            raise Block(PROTOCOL)

    def rpc(self, method, params, before=None):
        self.send(method, params, before)
        unopened = method in ("turn/start", "session/prompt")
        while True:
            frame = self.read()
            if "id" not in frame:
                unopened = False
                if "result" in frame or "error" in frame:
                    raise Block(PROTOCOL)
                self.notification(frame.get("method"), frame.get("params", {}))
                continue
            if type(frame["id"]) is not int or frame["id"] != self.number:
                raise Block(PROTOCOL)
            if "error" in frame:
                if "result" in frame:
                    raise Block(PROTOCOL)
                if unopened and quota_refusal(frame):
                    raise QuotaRejected()
                self.error(frame["error"])
                raise Block(PROTOCOL)
            if not isinstance(frame.get("result"), dict):
                raise Block(PROTOCOL)
            return frame["result"]

    def interrupt(self):
        return None

    def close(self):
        if self.active and not self.child.closed.is_set():
            packet = self.interrupt()
            if packet:
                self.child.send(encode(packet))
        self.child.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def guarded(method):
    """Retries are decided by the scheduler. Never replay a managed CLI request."""
    from functools import wraps

    @wraps(method)
    def call(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        except (Stop, Login, Block):
            raise
        except Retry:
            raise Block("Истекло время ответа CLI. Автоматический повтор отключён.") from None
        except (KeyError, ValueError, TypeError, IndexError, AttributeError, RecursionError):
            raise Block(PROTOCOL) from None

    return call
