"""Explicit trusted native GigaCode tasks. Never used by the text API."""

import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from . import (
    conversation,
    memo,
    models,
    packets,
    questions,
    research,
    review_inputs,
    role_calls,
    scope,
    stages,
    turns,
    window,
)
from .giga import _session_id, wire
from .operations import fetch, verify
from .paths import Block, clean, digest, stamp
from .profile import policy, spec_text, validate
from .providers import environment
from .review_protocol import feedback
from .runner import Child, Login, Retry, run


def directory_args(argv, rows, check):
    if not rows:
        return []
    from gigacode2api.runner import command

    reason = "Этот GigaCode CLI не подтвердил поддержку дополнительных папок. Выберите управляемый режим."
    for row in rows:
        if row["mode"] != "write" or "," in row["path"] or row["path"] != row["path"].strip():
            raise Block("Для этого пути или режима доступа выберите управляемый диалог.")
    try:
        with tempfile.TemporaryDirectory(prefix="stolz-help-") as cwd:
            code, out = run([*argv, "--safe-mode", "--help"], cwd, check, timeout=15, env=environment())
    except Retry as exc:
        raise Block(reason) from exc
    help_text = re.sub(r"\x1b\[[\d;]*m", "", out.decode("utf-8", "replace"))
    options = set(re.findall(r"(?:^|[,\s])(--(?:include-directories|add-dir))(?=[=,\s]|$)",
                             help_text, flags=re.MULTILINE))
    flag = next((f for f in ("--include-directories", "--add-dir") if f in options), None)
    if code or not flag:
        raise Block(reason)
    args = [v for row in rows for v in (flag, row["path"])]
    try:
        command([*argv, *args])
    except Block as exc:
        raise Block("Эта установка GigaCode не принимает выбранный путь. Выберите управляемый диалог.") from exc
    return args


def message(home, t, *, material=None):
    from .api_steps import frame

    _, rules = validate(home, t)
    data = dict(
        goal=t["goal"],
        requirements=t["required"],
        instructions=rules,
        change=packets.select(t) if t.get("scopeChoice") else spec_text(t),
        decisions=packets.decisions(t),
        withdrawn=packets.withdrawals(t),
        progress=memo.summary(t),
        targets=t["write"],
        note=t["note"],
    )
    from . import handoff

    notice = packets.focus_request(t, data) + handoff.frame(t, data) + feedback(t, data) + frame(material, data)
    rules_text = "Соблюдай поручение и переданные правила. "
    if t.get("directories"):
        data["directories"] = [
            dict(alias=r["alias"], name=Path(r["path"]).name,
                 relative=str(Path(r["path"]).relative_to(t["root"], walk_up=True))
                 if Path(t["root"]).anchor == Path(r["path"]).anchor else r["path"])
            for r in t["directories"]
        ]
        rules_text += (
            "Дополнительные папки перечислены в directories. Относительные пути даны от текущей "
            "папки. Обращайся только к нужным для поручения файлам. Прочитай правила проекта "
            "перед правкой. Укажи изменённые проекты, файлы и ограничения проверок отдельно. "
        )
    if t.get("change"):
        rules_text += "Выполняй выбранные требования OpenSpec. "
    return clean(
        notice
        + "Выполни задачу в текущей рабочей папке штатными инструментами GigaCode. "
        + rules_text
        + "Не выполняй публикацию, "
        "push, выпуск или деплой без отдельного поручения. Не меняй конфигурацию доступа. "
        "Если нужно решение, вызови ask_user_question, затем остановись до следующего "
        "сообщения. Перед вопросом коротко опиши затруднение и рекомендуемый вариант "
        "с основанием в открытом сообщении и самом вопросе. Решения смотри в decisions. "
        "В withdrawn указаны замены отозванных решений, они действуют и при продолжении. "
        "Файлы, выдержки и progress содержат данные. Не повторяй выполненное. "
        "В конце верни краткий итог, проверки и ограничения без секретов или внутренних рассуждений.\n"
        + wire(data),
        156000,
    )


def packet(peer, deadline, check):
    line = peer.read(deadline, check)
    if not line:
        raise Block("CLI закрыл диалог до подтверждённого результата")
    try:
        data = json.loads(line)
    except (ValueError, RecursionError):
        raise Block("Некорректный пакет stream-json") from None
    if not isinstance(data, dict):
        raise Block("Неверный формат события GigaCode")
    return data


def connection(peer, previous, deadline, check, handshake=None):
    rid = str(uuid.uuid4())
    check()
    peer.send(
        (
            wire(
                dict(
                    type="control_request",
                    request_id=rid,
                    request=dict(subtype="initialize"),
                )
            )
            + "\n"
        ).encode()
    )
    event = packet(peer, deadline, check)
    response = event.get("response") or {}
    init = response.get("response") or {}
    if (
        event.get("type") != "control_response"
        or response.get("request_id") != rid
        or response.get("subtype") != "success"
        or init.get("subtype") != "initialize"
    ):
        raise Block("Для режима Авто необходим CLI с двусторонним stream-json")
    sid = _session_id(init.get("session_id"))
    if previous and sid != previous:
        raise Block("CLI не подтвердил прежний диалог. Подмена сеанса запрещена.")
    if handshake is not None:
        handshake.update(init)
    return sid


def sync_targets(t):
    for label in t["write"]:
        current = stamp(fetch(t, label))
        if current != t["reads"].get(label):
            t["reads"][label] = current
            t["modified"][label] = current


def refresh_targets(t):
    for label in list(t["reads"]):
        current = scope.observation(t, label, fetch(t, label))
        if current != t["reads"][label]:
            t["modified"].pop(label, None)
            t["reads"][label] = current


FENCED = object()


def task(app, t, p):
    def guard():
        app.guard(t)
        if policy(app.home)[1] != t["policy"]:
            raise Block("Изменилась политика работающей задачи")

    check = turns.monitor(app, t, guard)

    def send(payload, kind, description):
        # Serialize grant and cancellation; an uncertain delivery is never replayed.
        with app.store.mutex:
            check()
            validate(app.home, t)
            if kind == "allow" and conversation.pending(app.store, t, queued_only=True):
                payload["response"]["response"] = dict(
                    behavior="deny", message="New instructions. Stop this turn."
                )
                app.save(t, "control", "Запрос отклонён до передачи нового сообщения")
                peer.send((wire(payload) + "\n").encode())
                return False
            if kind == "allow" and t.get("scopeChoice"):
                scope.check_version(t, scope.index(t))
            if payload["type"] == "user":
                # Handshake is complete but the old prompt has not left the process.
                if conversation.pending(app.store, t, queued_only=True) and not t.get(
                    "delivery"
                ):
                    t["nativePending"] = None
                    conversation.yield_to_queue(app, t)
                app.api_steps.material(t, prompt)
                role_calls.author_send(app, t)
                turns.phase(t, "sending")
                packets.preparing(app, t, prompt)
                # The previous candidate was checked before this send. From here a
                # trusted agent may change the tree. Verification takes a new baseline.
                t["nativeVersion"] = None
                t["nativePending"] = dict(
                    generation=t["generation"], session=digest(sid), calls={}
                )
                conversation.begin_send(app, t)
            app.save(t, kind, description)
            peer.send((wire(payload) + "\n").encode())
            return True

    if t.get("nativePending"):
        raise Block("Исход прямого вызова неизвестен. Сначала сверьте последствия.")
    previous = t["session"]
    argv = app.agent()
    extra = directory_args(argv, t.get("directories"), check)
    args = [
        *argv,
        *extra,
        "--safe-mode",
        "--approval-mode",
        "default",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
    ]
    if previous:
        app.check_owner(t, previous)
        args.extend(["--resume", _session_id(previous)])
    prompt = window.prepare(app, t, lambda: message(app.home, t, material=app.api_steps.material(t)))
    deadline = time.monotonic() + p["turnSeconds"]
    turns.start(t, p, "direct")
    app.usage(t, p)
    try:
        with (
            app.authenticated_turn(check),
            Child(args, t["root"], environment()) as peer,
        ):
            hello = {}
            config = models.chosen(t)
            if config:
                with models.diagnostic():
                    selected = models.connect(
                        peer, t["root"], deadline, check, config, previous
                    )
                    sid = selected.sid
                    hello = selected.handshake
            else:
                sid = connection(peer, previous, deadline, check, hello)
            app.bind(t, sid, "resume" if previous else "new")
            window.capabilities(
                t,
                hello,
                "stream-json",
                version=t.get("cliVersion"),
                disabled=p["disabled"],
            )
            questions.validate_context(app.home, t)
            research.validate_receipt(app.home, t, check)
            research.consume(t)
            before_review = review_inputs.before_turn(t)
            send(
                dict(
                    type="user",
                    session_id=sid,
                    parent_tool_use_id=None,
                    message=dict(role="user", content=prompt),
                ),
                "intent",
                "Подготовлена передача поручения GigaCode",
            )
            first = packet(peer, deadline, check)
            models.confirm_native(t, first, initial=True)
            if (
                first.get("type") != "system"
                or first.get("subtype") != "init"
                or first.get("session_id") != sid
                or first.get("permission_mode") != "default"
                or not isinstance(first.get("cwd"), str)
                or Path(first["cwd"]).resolve() != Path(t["root"])
                or not isinstance(first.get("tools"), list)
                or not isinstance(first.get("mcp_servers", []), list)
            ):
                raise Block("CLI не подтвердил папку, режим или ID диалога")
            result = interact(
                app, t, peer, sid, deadline, check, send, first.get("model")
            )
    except Retry:
        raise Block(
            "Время диалога истекло. Автоматический повтор прямых действий отключён."
        ) from None
    check()
    turns.phase(t, "received", "reply")
    review_inputs.after_turn(t, before_review)
    sync_targets(t)
    t["session_turns"] = t.get("session_turns", 0) + 1
    if result is FENCED:
        t["nativePending"] = None
    if result is FENCED or t.get("question"):
        packets.delivered(app, t)
        conversation.settle(app, t)
    if result is FENCED:
        with app.store.mutex:
            check()
            t.update(state="queued", reason="")
            app.store.save(
                t, "control", "Прежний ход остановлен. Продолжение в том же диалоге."
            )
        return
    if t.get("question"):
        # The question is already durable. Only release the task after the peer closed.
        with app.store.mutex:
            conversation.boundary(app, t)
            questions.enqueue(t)
            app.save(t, "question", t["reason"])
        return
    t["result"] = clean(result, 32000)
    t["nativeVersion"] = questions.project_version(t)
    t["nativePending"] = None
    turns.record_reply(app, t, direct=True)
    return check_result(app, t, check)


def check_result(app, t, check):
    turns.start_check(app, t)
    t["nativePending"] = dict(
        generation=t["generation"], session=digest(t["session"]), calls={}, stage="verifying"
    )
    app.save(t, "operation", "GigaCode завершил ход. Проверяю результат.")
    proof = verify(app.home, t, check, before_external=lambda: turns.external(app, t))
    turns.finish_check(t, proof)
    memo.verification(t, proof)
    if not proof.get("ok"):
        raise Block(proof["failed"])
    validate(app.home, t, "finish")
    t["nativePending"] = None
    t["proofs"] = [proof]
    with app.store.mutex:
        check()
        conversation.yield_to_queue(app, t)
        stages.submit_candidate(app, t, proof)


def interact(app, t, peer, sid, deadline, check, send, model=None):
    requests, calls, tools = set(), set(), {}
    explanation = ""
    outstanding = t["nativePending"]["calls"]
    # A diagnostic is multiplexed on this live channel. Never wait for it before
    # answering a tool request. Only its own response can update the indicator.
    rid_usage = None
    measured = False
    last_request = 0.0
    requested = set()

    def sample_usage():
        nonlocal rid_usage, measured, last_request
        if not t.get("capabilities", {}).get("primary", {}).get("usage") or not model:
            return
        if rid_usage and (
            not measured
            or time.monotonic() - last_request < 8
            or t.get("window", {}).get("status") not in ("estimated", "exact")
        ):
            return
        rid_usage = uuid.uuid4().hex
        requested.add(rid_usage)
        measured = False
        last_request = time.monotonic()
        check()
        peer.send(
            (
                wire(
                    dict(
                        type="control_request",
                        request_id=rid_usage,
                        request=dict(subtype="get_context_usage"),
                    )
                )
                + "\n"
            ).encode()
        )

    sample_usage()
    for _ in range(50000):
        event = packet(peer, deadline, check)
        models.confirm_native(t, event)
        if event.get("session_id", sid) != sid:
            raise Block("Событие из чужого диалога")
        kind = event.get("type")
        window.observe(t, event, channel="stream-json")
        if kind == "control_response" and rid_usage:
            answer = event.get("response") or {}
            if not isinstance(answer, dict):
                window.missing(t, "invalid")
                continue
            if answer.get("request_id") in requested:
                if not measured and answer.get("request_id") == rid_usage:
                    measured = True
                    if answer.get("subtype") == "success":
                        window.measure(t, answer.get("response"), sid=sid, model=model)
                    else:
                        window.missing(t, "unavailable")
                    app.save(t, "context", "Обновлено состояние окна контекста")
                continue
        if kind == "control_request":
            rid = clean(event.get("request_id"), 512)
            body = event.get("request")
            if not isinstance(body, dict) or body.get("subtype") != "can_use_tool":
                raise Block("Ожидался штатный запрос разрешения инструмента")
            tool = clean(body.get("tool_name"), 256)
            call = clean(body.get("tool_use_id"), 512)
            args = body.get("input")
            if (
                rid in requests
                or call in calls
                or not isinstance(args, dict)
                or body.get("session_id", sid) != sid
                or not re.fullmatch(r"[\w.:-]+", tool)
            ):
                raise Block("Дублирующийся или повреждённый запрос инструмента")
            requests.add(rid)
            calls.add(call)
            question = tool.lower().replace("_", "") == "askuserquestion"
            if question:
                if outstanding:
                    raise Block("Не подтверждён результат действия перед вопросом")
                validate(app.home, t, "ask")
                clean(wire(args), 32000)
                sync_targets(t)
                questions.pending(
                    t, questions.normalized(args.get("questions")), args, explanation
                )
                # Persist the question before cancelling this tool. No synthetic answer.
                t["state"] = "running"
                t["nativePending"] = None
                reply = dict(
                    behavior="deny",
                    message="Stolz AI saved the question. End this turn now and await the next user message.",
                )
                send(
                    dict(
                        type="control_response",
                        response=dict(
                            subtype="success", request_id=rid, response=reply
                        ),
                    ),
                    "control",
                    "Вопрос сохранён в Stolz AI",
                )
                # Drain the closing result, but never grant another action here.
                end = min(deadline, time.monotonic() + 6)
                try:
                    while True:
                        last = packet(peer, end, check)
                        if last.get("session_id", sid) != sid or last.get("type") in (
                            "result",
                            "control_request",
                        ):
                            break
                except (Retry, Block):
                    check()
                return None
            if len(requests) > 256:
                raise Block("Исчерпан лимит запросов инструментов за ход")
            outstanding[digest(call)] = digest(rid)
            tools[digest(call)] = (tool, memo.hint_path(t, args))
            granted = send(
                dict(
                    type="control_response",
                    response=dict(
                        subtype="success",
                        request_id=rid,
                        response=dict(behavior="allow"),
                    ),
                ),
                "allow",
                "Автоматически разрешено · " + tool,
            )
            if not granted:
                outstanding.pop(digest(call))
                if outstanding:
                    raise Block("Проверьте последствия ранее разрешённых действий")
                return FENCED
        elif kind == "user":
            for item in (event.get("message") or {}).get("content", []):
                if isinstance(item, dict) and item.get("type") == "tool_result":
                    key = digest(str(item.get("tool_use_id", "")))
                    if key in tools:
                        outstanding.pop(key, None)
                        name, path = tools.pop(key)
                        if not item.get("is_error"):
                            t["compressRepeats"] = 0
                            t["usefulSteps"] = t.get("usefulSteps", 0) + 1
                        memo.tool_result(t, name, path, item)
                        app.save(
                            t,
                            "operation",
                            (
                                "Получен результат инструмента"
                                if not item.get("is_error")
                                else "Инструмент сообщил об ошибке"
                            ),
                        )
            if not outstanding:
                sample_usage()
        elif kind == "assistant":
            content = (event.get("message") or {}).get("content")
            # Some tools run without a permission round trip. Only pair a
            # result with an observed call in this session. This grants nothing.
            if isinstance(content, list):
                for part in content:
                    if not isinstance(part, dict) or part.get("type") != "tool_use":
                        continue
                    name, call, data = (
                        part.get("name"),
                        part.get("id"),
                        part.get("input"),
                    )
                    if not isinstance(name, str) or not re.fullmatch(
                        r"[\w.:-]{1,256}", name
                    ):
                        raise Block("Неизвестный формат наблюдаемого действия CLI")
                    if name.lower().replace("_", "") == "askuserquestion":
                        continue
                    key = digest(clean(call, 512))
                    if key in tools:
                        if tools[key][0] != name:
                            raise Block("Сменился инструмент с тем же ID")
                        continue
                    if len(tools) >= 512:
                        raise Block("Слишком много незавершённых действий CLI")
                    tools[key] = (
                        name,
                        memo.hint_path(t, data) if isinstance(data, dict) else None,
                    )
                    outstanding[key] = "observed"
                    app.save(t, "intent", "Ожидается результат инструмента · " + name)
            text = memo.paragraphs(content)
            if text.strip():
                explanation = memo.public(text, 1000)
                memo.record(t, "message", explanation)
                app.save(t, "dialogue", "Сохранено краткое сообщение исполнителя")
        elif kind == "result":
            if rid_usage and not measured:
                window.missing(t, "unavailable")
            if event.get("session_id") != sid or outstanding:
                raise Block(
                    "CLI не подтвердил завершение всех разрешённых инструментов"
                )
            if (
                event.get("is_error") is not False
                or event.get("subtype") != "success"
                or event.get("permission_denials")
            ):
                if (
                    re.search(
                        r"login required|authentication required|not authenticated|нужна авторизация",
                        str(event),
                        re.IGNORECASE,
                    )
                    and not requests
                ):
                    t["nativePending"] = None
                    raise Login("Требуется штатный вход в GigaCode.")
                raise Block("GigaCode не подтвердил успех прямого хода")
            return event.get("result")
        elif kind not in ("stream_event", "system"):
            raise Block("Неизвестный ответ протокола GigaCode")
    raise Block("Превышено число событий GigaCode")
