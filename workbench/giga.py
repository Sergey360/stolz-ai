"""GigaCode speaks ACP v1 or headless JSON. Never give it direct worktree tools."""

import json
import re
import secrets
import time
from pathlib import Path

from gigacode2api.protocol import EXCLUDED, FLAGS, MAX_REPLY, wire

from . import VERSION
from .runner import Block, Child, Login, LostReply, QuotaRejected, Retry, run


class ClientCredentialsRequired(Block):
    """This ACP transport expects a credential broker in the calling IDE."""


class Gone(Retry):
    pass


class ACP:
    def __init__(self, argv, cwd, check=lambda: None, timeout=180, env=None):
        self.check, self.timeout = check, timeout
        self.cwd, self.session, self.serial = str(Path(cwd).resolve()), None, 0
        self.check()
        from .providers import environment

        self.observe = lambda event: None
        self.child = Child(
            [*argv, *FLAGS, "--acp"], self.cwd, environment() if env is None else env
        )
        try:
            info, _ = self.call(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {},
                    "clientInfo": {"name": "giga-ai-sdlc", "version": VERSION},
                },
            )
            if info.get("protocolVersion") != 1:
                raise Block("Требуется агент с поддержкой ACP v1")
            self.info = info.get("agentInfo") or {}
            self.caps = info.get("agentCapabilities") or {}
        except BaseException:
            self.close()
            raise

    def close(self):
        self.child.close()

    def send(self, **fields):
        self.child.send((wire(dict(jsonrpc="2.0", **fields)) + "\n").encode())

    def call(self, method, params):
        self.serial += 1
        self.check()
        self.send(id=self.serial, method=method, params=params)
        until = time.monotonic() + self.timeout
        parts, size, denials = [], 0, 0
        while True:
            try:
                line = self.child.read(until, self.check)
            except Retry as exc:
                raise LostReply(
                    f"ACP {method} · {exc}. Проверьте вход и доступность GigaCode."
                ) from exc
            if not line:
                raise LostReply(f"ACP {method} · Соединение с GigaCode прекратилось")
            try:
                msg = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
                continue
            op, body = msg.get("method"), msg.get("params") or {}
            if op in (
                "session/requestCredentialsRefresh",
                "_session/requestCredentialsRefresh",
            ):
                raise ClientCredentialsRequired(
                    "GigaCode запросил учётные данные от клиента ACP. Stolz AI их не передаёт. "
                    "Используйте «GigaCode · диалог CLI» со штатным входом."
                )
            if op and "id" in msg:
                if op == "session/request_permission":
                    self.send(
                        id=msg["id"], result={"outcome": {"outcome": "cancelled"}}
                    )
                    denials += 1
                    if denials >= 3:
                        raise Block(
                            "Агент повторно просит прямой доступ. Разрешены только операции Stolz AI."
                        )
                else:
                    self.send(
                        id=msg["id"], error={"code": -32601, "message": "Unsupported"}
                    )
            elif op == "session/update":
                if method != "session/prompt" or body.get("sessionId") != self.session:
                    continue
                ev = body.get("update") or {}
                self.observe(ev)
                if ev.get("sessionUpdate") == "agent_message_chunk":
                    c = ev.get("content") or {}
                    if c.get("type") == "text":
                        size += len(c["text"])
                        if size > MAX_REPLY:
                            raise Block("Ответ агента слишком велик")
                        parts.append(c["text"])
                elif ev.get("sessionUpdate") == "tool_call":
                    raise Block(
                        "GigaCode пытается использовать встроенный инструмент. Проверьте профиль."
                    )
            elif not op and msg.get("id") == self.serial:
                if "error" in msg:
                    err = msg["error"]
                    code = err.get("code")
                    if code == -32000 or re.search(
                        "auth|login|авторизац", str(err), re.I
                    ):
                        raise Login(
                            "Нужна авторизация. Войдите в GigaCode CLI и продолжите задачу."
                        )
                    if method in ("session/resume", "session/load") and code in (
                        -32002,
                        -32601,
                    ):
                        raise Gone("Восстановление диалога недоступно")
                    if code == -32602:
                        raise Block("Версия GigaCode отклонила параметры ACP")
                    raise Retry("Ошибка ответа ACP")
                return msg.get("result") or {}, "".join(parts)

    def start(self, previous=None, *, exact=False):
        cfg = {"cwd": self.cwd, "mcpServers": []}
        method = None
        caps = self.caps.get("sessionCapabilities") or {}
        if previous:
            if caps.get("resume") is not None:
                method = "session/resume"
            elif self.caps.get("loadSession"):
                method = "session/load"
        if method:
            try:
                r, _ = self.call(method, dict(cfg, sessionId=previous))
                if r.get("sessionId", previous) != previous:
                    raise Block("Получен ID другого сеанса")
                self.session = previous
                return "resume"
            except Gone:
                pass
        if previous and exact:
            raise Block("Для продолжения нужен сохранённый диалог ACP.")
        result, _ = self.call("session/new", cfg)
        sid = result.get("sessionId")
        if not isinstance(sid, str) or not re.fullmatch(r"[-a-zA-Z0-9._:]{1,200}", sid):
            raise Block("Некорректный ID сеанса")
        self.session = sid
        return "restore" if previous else "new"

    def ask(self, prompt):
        r, text = self.call(
            "session/prompt",
            {"sessionId": self.session, "prompt": [{"type": "text", "text": prompt}]},
        )
        if r.get("stopReason") != "end_turn":
            raise Retry("GigaCode прервал шаг")
        return text


_SESSION_ID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
)


def _session_id(value):
    if not isinstance(value, str) or not _SESSION_ID.fullmatch(value):
        raise Block("GigaCode не подтвердил корректный ID диалога CLI")
    return value


def quota_refusal(event, previous, model=None):
    if (not isinstance(event, dict)
            or set(event) - {"type", "subtype", "is_error", "code", "session_id", "model",
                             "result", "permission_denials", "num_turns"}
            or event.get("type") != "result" or event.get("is_error") is not True
            or event.get("subtype", "error") != "error"
            or event.get("code") not in QuotaRejected.CODES
            or event.get("result") not in (None, "")
            or event.get("permission_denials", []) != []
            or type(event.get("num_turns", 0)) is not int or event.get("num_turns", 0) != 0
            or event.get("model", model) != model):
        return False
    sid = event.get("session_id")
    return (_session_id(sid) == previous) if previous else (sid is None or bool(_session_id(sid)))


def cli_turn(
    argv, cwd, prompt, check, timeout, previous=None, *, independent=False, observe=None
):
    """Run one headless turn. Only an exact, previously verified ID may reach argv."""
    from .providers import environment

    args = [*argv, *FLAGS, "--output-format", "json"]
    for tool in EXCLUDED:
        args.extend(["--exclude-tools", tool])
    if previous is not None:
        args.extend(["--resume", _session_id(previous)])
    check()
    rc, data = run(
        args,
        cwd,
        check,
        data=prompt.encode(),
        timeout=timeout,
        env=environment(),
    )
    check()
    if data:
        try:
            from .agent_protocol import unique

            response = json.loads(data, object_pairs_hook=unique)
            final = (
                response[-1] if isinstance(response, list) and response else response
            )
            if (not independent and (not isinstance(response, list) or len(response) == 1)
                    and quota_refusal(final, previous)):
                raise QuotaRejected()
            if (previous and isinstance(final, dict)
                    and (rc or final.get("is_error"))
                    and final.get("code") == "session_not_found"):
                raise Gone("Сохранённый диалог CLI недоступен")
            if (
                isinstance(final, dict)
                and (rc or final.get("is_error"))
                and re.search(
                    r"authentication required|login required|not authenticated|требуется авторизация|нужна авторизация",
                    str(final.get("error", "")) + str(final.get("result", "")),
                    re.I,
                )
            ):
                raise Login(
                    "Войдите в GigaCode, затем возобновите очередь."
                )
        except ValueError:
            pass
    if rc:
        if previous is not None:
            raise Block("Не удалось продолжить диалог CLI по сохранённому ID")
        raise Block("Ошибка запуска GigaCode. Проверьте вход в CLI.")
    try:
        entries = json.loads(data)
        if isinstance(entries, dict):
            entries = [entries]
        if (
            not isinstance(entries, list)
            or not entries
            or not all(isinstance(x, dict) for x in entries)
        ):
            raise ValueError()
        last = entries[-1]
        if (
            last.get("type") != "result"
            or last.get("is_error") is not False
            or not isinstance(last.get("result"), str)
            or any(x.get("type") == "result" for x in entries[:-1])
        ):
            raise ValueError()
        sid = None
        if not independent or any("session_id" in item for item in entries):
            sid = _session_id(last.get("session_id"))
        if previous is not None and sid != previous:
            raise Block("CLI вернул ID другого сеанса. Ответ отклонён.")
        for event in entries:
            if event.get("tools"):
                raise Block(
                    "CLI оставил доступные инструменты. Проверьте версию и изоляцию GigaCode."
                )
            if sid and event.get("session_id", sid) != sid:
                raise Block("В ответе CLI смешаны разные диалоги")
            if "cwd" in event and Path(event["cwd"]) != Path(cwd).resolve():
                raise Block("CLI вернул другую рабочую папку")
            content = (event.get("message") or {}).get("content", [])
            if (
                event.get("permission_denials")
                or event.get("type") in ("tool_use", "tool_result")
                or (
                    isinstance(content, list)
                    and any(
                        isinstance(item, dict)
                        and item.get("type") in ("tool_use", "tool_result")
                        for item in content
                    )
                )
            ):
                raise Block(
                    "GigaCode вызвал встроенный инструмент. Разрешены только операции Stolz AI."
                )
        if observe:
            for event in entries:
                observe(event)
        if len(last["result"]) > MAX_REPLY:
            raise Block("Ответ агента слишком велик")
        return (None if independent else sid), last["result"]
    except (ValueError, TypeError, AttributeError) as e:
        raise Block("Нет результата в формате JSON от CLI") from e


def single(argv, cwd, prompt, check, timeout):
    return cli_turn(argv, cwd, prompt, check, timeout, independent=True)[1]


def check_cli_dialog(argv, directory, check, timeout=180):
    """The second process must recall a fresh challenge with no hint in its input."""
    number = str(100000 + secrets.randbelow(900000))
    sid = None
    for step, prompt in enumerate(
        (
            f"Remember {number}. Return only these six digits. Do not use any tools.",
            "Return only the six digits previously provided by me. Do not use any tools.",
        ),
        1,
    ):
        sid, answer = cli_turn(argv, directory, prompt, check, timeout, sid)
        if answer.strip() != number:
            raise Block("CLI не подтвердил контрольное число на шаге " + str(step))
    return {"dialog": True, "resumed": True, "route": "cli"}


def check_dialog(argv, directory, check, timeout=60):
    """Deliberately small test independent of the selected project or history."""
    previous = None
    for step in (1, 2):
        agent = ACP(argv, directory, check=check, timeout=timeout)
        try:
            route = agent.start(previous)
            if previous and (agent.session != previous or route != "resume"):
                raise Block(
                    "Диалог создан, но точное продолжение после перезапуска не подтверждено."
                )
            previous = agent.session
            prompt = (
                "Remember the number 42. Reply with only this number. Use no tools."
                if step == 1
                else "Return just the number from my previous message. Use no tools."
            )
            response = agent.ask(prompt)
            if response.strip() != "42":
                raise Block("Ответ не совпал с ожидаемым на шаге " + str(step))
        finally:
            agent.close()
    return {"dialog": True, "resumed": True}


def probe(argv, directory, env=None, check=lambda: None):
    a = ACP(argv, directory, timeout=25, env=env, check=check)
    try:
        caps = a.caps.get("sessionCapabilities") or {}
        return {
            "name": str(a.info.get("name", ""))[:50],
            "version": str(a.info.get("version", ""))[:50],
            "acp": 1,
            "load": bool(a.caps.get("loadSession")),
            "resume": "resume" in caps,
            "list": "list" in caps,
            "extraFolders": bool(a.caps.get("additionalDirectories")),
        }
    finally:
        a.close()
