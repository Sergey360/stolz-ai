"""One GigaCode stream-json process per authenticated local API request."""

import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from .policy import DENY_API, pinned_command, policy
from .protocol import EXCLUDED, FLAGS, MAX_REPLY, wire
from .runner import Block, Child, Retry, executable

EFFORTS = ("low", "medium", "high", "xhigh", "max")


class Failure(Exception):
    """Only public, fixed diagnostics may cross the HTTP boundary."""

    def __init__(self, status, code, message, param=None):
        self.status = status
        kind = {
            401: "authentication_error",
            403: "permission_error",
            429: "rate_limit_error",
        }.get(status, "server_error" if status >= 500 else "invalid_request_error")
        self.error = dict(type=kind, code=code, message=message, param=param)
        super().__init__(code)


def protocol():
    return Failure(502, "cli_protocol_error", "Нарушен протокол GigaCode CLI.")


def unsupported():
    return Failure(
        503,
        "cli_incompatible",
        "Проверьте поддержку stream-json и управления моделями в GigaCode CLI.",
    )


def check_login(message):
    # Never relay backend messages, local paths, or request details.
    if re.search(
        r"auth(?:entication)?[_ ]required|login[_ ]required|not authenticated|unauthorized|нужна авторизация|требуется авторизация",
        str(message),
        re.I,
    ):
        raise Failure(
            503,
            "login_required",
            "Войдите в GigaCode CLI и повторите запрос.",
        )


def refused(message):
    check_login(message)
    raise Failure(
        502, "cli_error", "GigaCode не завершил запрос. Проверьте состояние CLI."
    )


def denied():
    return Failure(
        403,
        "policy_denied",
        "Локальная политика не разрешает этот вызов API или изменилась.",
    )


def configured(home, agent, load_policy=policy):
    try:
        p, version = load_policy(home)
        if (
            DENY_API.intersection(p["disabled"])
            or p.get("allowedRoots") is not None
            or any(p.get(k) for k in ("requiredSkills", "requireSpec", "requiredCheck"))
        ):
            raise denied()
        argv = pinned_command(p.get("isolatedAgent")) if p["strict"] else agent
    except (Block, TypeError, OSError):
        raise denied() from None
    return p, version, argv


def ensure_model(item):
    if not isinstance(item, dict):
        raise protocol()
    model = item.get("id")
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 512
        or not model.isprintable()
    ):
        raise protocol()
    return model


class Session:
    def __init__(self, child, cwd, deadline, check, *, client_default=False):
        self.child = child
        self.cwd = Path(cwd).resolve()
        self.deadline = deadline
        self.check = check
        self.sid = None
        self.remaining = 16_000_000
        init = self.control("initialize")
        self.sid = init.get("session_id")
        self.client_default = client_default
        if not isinstance(self.sid, str) or not self.sid:
            raise unsupported()
        if client_default:
            # An internal read-only turn may use the CLI default. No model controls.
            self.effort_supported, self.models = False, []
            return
        caps = init.get("capabilities")
        if not isinstance(caps, dict):
            raise unsupported()
        if not all(
            caps.get("can_" + k) is True for k in ("get_available_models", "set_model")
        ):
            raise unsupported()
        self.effort_supported = caps.get("can_set_effort") is True
        items = self.control("get_available_models").get("models")
        if not isinstance(items, list) or len(items) > 256:
            raise protocol()
        self.models = [ensure_model(m) for m in items]
        if len(set(self.models)) != len(self.models):
            raise protocol()

    def send(self, payload):
        self.check()
        self.child.send((wire(payload) + "\n").encode("utf-8"))

    def read(self):
        line = self.child.read(self.deadline, self.check)
        self.check()
        if not line:
            raise Failure(
                503,
                "cli_unavailable",
                "GigaCode закрыл канал. Проверьте версию CLI и вход.",
            )
        self.remaining -= len(line)
        if self.remaining < 0:
            raise protocol()
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            raise protocol() from None
        if not isinstance(event, dict) or event.get("parent_tool_use_id") is not None:
            raise protocol()
        if self.sid and event.get("session_id", self.sid) != self.sid:
            raise protocol()
        if event.get("type") == "control_request":
            raise Failure(
                502, "action_denied", "Запрос действия со стороны CLI отклонён."
            )
        if event.get("type") == "error" or event.get("is_error"):
            refused(event)
        return event

    def control(self, kind, **params):
        rid = str(uuid.uuid4())
        self.send(
            dict(
                type="control_request",
                request_id=rid,
                request=dict(subtype=kind, **params),
            )
        )
        event = self.read()
        res = event.get("response")
        if (
            event.get("type") != "control_response"
            or not isinstance(res, dict)
            or res.get("request_id") != rid
        ):
            raise protocol()
        if res.get("subtype") != "success":
            check_login(res)
            if kind == "set_effort" and res.get("subtype") == "error":
                return {}
            if kind in ("initialize", "get_available_models"):
                raise unsupported()
            refused(res)
        inner = res.get("response")
        if not isinstance(inner, dict) or inner.get("subtype") != kind:
            raise unsupported()
        if self.sid and inner.get("session_id", self.sid) != self.sid:
            raise protocol()
        return inner

    def select(self, model):
        if model not in self.models:
            raise Failure(
                400,
                "model_not_found",
                "Выберите доступную модель из GET /v1/models.",
                "model",
            )
        if self.control("set_model", model=model).get("model") != model:
            raise protocol()

    def set_effort(self, level):
        if not self.effort_supported or level not in EFFORTS:
            return False
        res = self.control("set_effort", effort=level)
        return res.get("applied") is True and res.get("effort") == level

    def catalog(self):
        data = []
        for model in self.models:
            self.select(model)
            levels = [v for v in EFFORTS if self.set_effort(v)]
            data.append(
                dict(
                    id=model,
                    object="model",
                    created=0,
                    owned_by="gigacode",
                    reasoning_efforts=levels,
                )
            )
        return dict(object="list", data=data)

    def complete(self, request, emit):
        model = request.model
        self.select(model)
        if request.effort is not None and not self.set_effort(request.effort):
            raise Failure(
                400,
                "unsupported_effort",
                "GigaCode не применил выбранный уровень. Проверьте GET /v1/models.",
                request.effort_param,
            )
        prompt = (
            "Answer the last user message in the following JSON conversation. "
            "Preserve the roles, language and instructions. Do not use any tools. "
            "Return only the assistant's answer.\n" + wire(request.messages)
        )
        return self.respond(model, prompt, emit)

    def respond(self, model, prompt, emit):
        """One strictly text-only turn after selecting a model on this session."""

        def verify_envelope(data):
            if (
                not isinstance(data, dict)
                or data.get("model", model) != model
                or data.get("session_id", self.sid) != self.sid
            ):
                raise protocol()

        self.send(
            dict(
                type="user",
                session_id=self.sid,
                parent_tool_use_id=None,
                message=dict(role="user", content=prompt),
            )
        )
        first = self.read()
        if self.client_default and model is None:
            model = ensure_model({"id": first.get("model")})
        if (
            first.get("type") != "system"
            or first.get("subtype") != "init"
            or first.get("session_id") != self.sid
            or first.get("model") != model
            or first.get("permission_mode") != "plan"
            or first.get("tools") != []
            or first.get("mcp_servers") != []
            or not isinstance(first.get("cwd"), str)
            or Path(first["cwd"]).resolve() != self.cwd
        ):
            raise protocol()

        self.reported_model = model
        parts, size, blocks = [], 0, {}
        while True:
            msg = self.read()
            if msg.get("session_id") != self.sid or msg.get("model", model) != model:
                raise protocol()
            kind = msg.get("type")
            if kind == "result":
                if msg.get("subtype") != "success" or msg.get("is_error") is not False:
                    refused(msg)
                if (
                    msg.get("permission_denials") != []
                    or msg.get("num_turns") != 1
                    or blocks
                ):
                    raise protocol()
                final = msg.get("result")
                if (
                    not isinstance(final, str)
                    or not final.strip()
                    or len(final) > MAX_REPLY
                ):
                    raise protocol()
                if not parts:
                    emit(final)
                elif "".join(parts).strip() != final.strip():
                    raise protocol()
                return "".join(parts) if parts else final, msg.get("usage")
            if kind == "assistant":
                message = msg.get("message")
                verify_envelope(message)
                content = message.get("content")
                if not isinstance(content, list) or any(
                    not isinstance(c, dict) or c.get("type") not in ("text", "thinking")
                    for c in content
                ):
                    raise protocol()
                continue
            ev = msg.get("event")
            if kind != "stream_event" or not isinstance(ev, dict):
                raise protocol()
            verify_envelope(ev)
            if "message" in ev:
                verify_envelope(ev["message"])
            op, index = ev.get("type"), ev.get("index")
            if op in ("message_start", "message_stop", "goal_state", "message_delta"):
                continue
            if type(index) is not int:
                raise protocol()
            if op == "content_block_start":
                block = ev.get("content_block")
                if (
                    not isinstance(block, dict)
                    or block.get("type") not in ("text", "thinking")
                    or index in blocks
                ):
                    raise protocol()
                blocks[index] = block["type"]
            elif op == "content_block_stop" and index in blocks:
                del blocks[index]
            elif op == "content_block_delta" and index in blocks:
                delta = ev.get("delta")
                if not isinstance(delta, dict):
                    raise protocol()
                if blocks[index] == "thinking":
                    continue
                text = delta.get("text")
                if delta.get("type") != "text_delta" or not isinstance(text, str):
                    raise protocol()
                if text:
                    size += len(text)
                    if size > MAX_REPLY:
                        raise protocol()
                    parts.append(text)
                    emit(text)
            else:
                raise protocol()


def invoke(home, agent, request, emit, connected, load_policy=policy):
    p, version, argv = configured(home, agent, load_policy)
    deadline = time.monotonic() + p["turnSeconds"]

    def check():
        connected()
        if time.monotonic() >= deadline:
            raise Retry()
        try:
            if load_policy(home)[1] != version:
                raise denied()
        except Block:
            raise denied() from None

    try:
        args = [
            *(argv or [executable("gigacode")]),
            *FLAGS,
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
        ]
        for tool in EXCLUDED:
            args.extend(["--exclude-tools", tool])
        env = os.environ.copy()
        for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "AW_API_KEY"):
            env.pop(key, None)
        with tempfile.TemporaryDirectory(prefix="giga2api-") as cwd:
            check()
            with Child(args, cwd, env) as child:
                session = Session(child, cwd, deadline, check)
                result = (
                    session.catalog()
                    if request is None
                    else session.complete(request, emit)
                )
                check()
                return result
    except Retry:
        raise Failure(504, "cli_timeout", "Истекло время вызова GigaCode.") from None
    except Block:
        raise Failure(
            503, "cli_unavailable", "Проверьте наличие и доступность GigaCode CLI."
        ) from None
