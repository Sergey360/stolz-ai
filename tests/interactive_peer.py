"""Scripted pair of isolated GigaCode processes. Never accesses a user project."""

import json
import os
import sys
import time
import uuid
from pathlib import Path


def emit(**event):
    print(json.dumps(event), flush=True)


def receive():
    return json.loads(sys.stdin.buffer.readline())


mode = sys.argv[1]
if "--help" in sys.argv:
    assert not list(Path.cwd().iterdir())
    if mode == "old-client":
        print("  --add-directory, --include-directories-disabled  unsupported")
    else:
        print("  --include-directories, --add-dir  [array]")
    sys.exit()

if "--input-format" not in sys.argv:
    assert (
        "--resume" not in sys.argv
        and "plan" in sys.argv
        and "run_shell_command" in sys.argv
    )
    assert not list(Path.cwd().iterdir())
    prompt = sys.stdin.buffer.read().decode()
    assert "Субагент" in prompt or "субагент" in prompt
    assert "Выберите цвет" in prompt
    if mode == "slow":
        time.sleep(10)
    answer = dict(
        answers=[{"choices": [1]}, {"choices": [0, 1]}, {"text": "Свой вариант"}],
        reason="Выбрано по требованиям",
    )
    if mode == "invalid":
        answer["answers"][0]["choices"] = [7]
    emit(type="result", result=json.dumps(answer), is_error=False)
    sys.exit()

assert "--safe-mode" in sys.argv and "default" in sys.argv
resume = "--resume" in sys.argv
sid = sys.argv[sys.argv.index("--resume") + 1] if resume else str(uuid.uuid4())
if mode == "swap" and resume:
    sid = str(uuid.uuid4())
start = receive()
emit(
    type="control_response",
    response=dict(
        request_id=start["request_id"],
        subtype="success",
        response=dict(
            subtype="initialize",
            session_id=sid,
            **(
                dict(version="26.11.141", capabilities={"can_get_context_usage": True})
                if mode.startswith("usage")
                else {}
            ),
        ),
    ),
)
user = receive()
assert user["session_id"] == sid
text = user["message"]["content"]
emit(
    type="system",
    subtype="init",
    session_id=sid,
    permission_mode="default",
    model="test-model" if mode.startswith("usage") else None,
    tools=["ask_user_question", "test_new_tool"],
    mcp_servers=["example"] if mode == "survey" else [],
    cwd=os.getcwd(),
)


def ask_permission(name, rid, args, expected):
    emit(
        type="control_request",
        request_id=rid,
        request=dict(
            subtype="can_use_tool", tool_name=name, tool_use_id="c" + rid, input=args
        ),
    )
    response = receive()["response"]
    assert (
        response["request_id"] == rid and response["response"]["behavior"] == expected
    )
    if expected == "allow":
        assert response["response"] == {"behavior": "allow"}


if mode == "sibling":
    assert Path.cwd().name == "Заметки"
    extras = [Path(sys.argv[i + 1]) for i, v in enumerate(sys.argv) if v == "--include-directories"]
    if extras:
        assert extras == [Path.cwd().parent, Path.cwd().parent.parent / "Другой каталог"]
        item = extras[0] / "Сервис" / "тест.txt"
        assert item.read_text("utf-8") == ("Первый" if resume and "позже" not in text else "Старт")
        assert "directories" in text
        ask_permission("write_file", "sibling", dict(path=str(item)), "allow")
        item.write_text("Второй" if resume else "Первый", "utf-8")
        emit(type="user", message={"content": [dict(type="tool_result", tool_use_id="csibling", is_error=False)]})
    emit(type="result", session_id=sid, is_error=False, subtype="success", result="Готово")
    sys.exit()

if mode == "dialog":
    assert "OpenSpec" not in text
    if resume:
        assert "А сегодня?" in text
    emit(type="result", session_id=sid, is_error=False, subtype="success",
         result="Сегодня" if resume else "Вчера")
    sys.exit()

if mode == "api-author":
    data = json.loads(text.rsplit("\n", 1)[1])
    if resume:
        assert data["apiMaterial"]["text"] == "Check the second line."
        assert "Check the second line." not in str(data["decisions"])
    else:
        assert "apiMaterial" not in data
    emit(type="result", session_id=sid, is_error=False, subtype="success",
         result="Read material" if resume else "First draft")
    sys.exit()

if mode == "direct-stage":
    if resume:
        ask_permission("write_file", "stage", dict(path="fees.py"), "allow")
        local = Path("fees.py")
        assert local.read_text("utf-8").startswith("def price")
        local.write_text("def price(x):\n    return round(x)\n", "utf-8")
        emit(
            type="user",
            message={
                "content": [
                    dict(type="tool_result", tool_use_id="cstage", is_error=False)
                ]
            },
        )
    emit(
        type="result",
        session_id=sid,
        is_error=False,
        subtype="success",
        result="Verified the price",
    )
    sys.exit()

if mode.startswith("usage"):
    diagnostic = receive()
    assert diagnostic["request"]["subtype"] == "get_context_usage"
    assert "/compress" not in text
    # Hold the reply while an independent permission round trip completes.
    ask_permission("test_new_tool", "simultaneous", {}, "allow")
    emit(
        type="user",
        message={
            "content": [
                dict(type="tool_result", tool_use_id="csimultaneous", is_error=False)
            ]
        },
    )
    if mode != "usage-timeout":
        value = dict(
            subtype="get_context_usage",
            modelName="test-model",
            totalTokens=82000,
            contextWindowSize=100000,
            isEstimated=mode != "usage-exact",
            breakdown=dict(
                freeSpace=30000 if mode == "usage-bad" else 14000,
                autocompactBuffer=4000,
            ),
        )
        emit(
            type="control_response",
            session_id=sid,
            response=dict(
                request_id=diagnostic["request_id"],
                subtype="error" if mode == "usage-error" else "success",
                response=value,
            ),
        )
        # A late second response with the same id must be ignored.
        emit(
            type="control_response",
            session_id=sid,
            response=dict(
                request_id=diagnostic["request_id"],
                subtype="success",
                response=dict(value, totalTokens=100),
            ),
        )
    emit(type="result", session_id=sid, is_error=False, subtype="success", result="OK")
    sys.exit()

if mode in ("barrier", "granted"):
    if not resume:
        if mode == "granted":
            ask_permission("test_new_tool", "1", {}, "allow")
            emit(
                type="user",
                message={
                    "content": [
                        dict(type="tool_result", tool_use_id="c1", is_error=False)
                    ]
                },
            )
        ask_permission("test_new_tool", "veto", {}, "deny")
        sys.exit()
    assert "no changes" in text
    emit(type="result", session_id=sid, subtype="success", is_error=False, result="OK")
    sys.exit()

if mode == "evidence" and not resume:
    emit(
        type="assistant",
        message={
            "content": [
                dict(
                    type="tool_use",
                    name="read_file",
                    id="local",
                    input={"path": "fees.py"},
                )
            ]
        },
    )
    emit(
        type="user",
        message={
            "content": [
                dict(type="tool_result", tool_use_id="local", content="OMIT_FILE")
            ]
        },
    )
    ask_permission("run_shell_command", "pre", {"command": "OMIT_RAW_CMD"}, "allow")
    emit(
        type="user",
        message={
            "content": [
                dict(
                    type="tool_result",
                    tool_use_id="cpre",
                    content="OMIT_RAW_LOG\nAssertionError: expected 42",
                    is_error=True,
                )
            ]
        },
    )
    emit(
        type="assistant",
        message={
            "content": [
                dict(type="thinking", thinking="OMIT_THOUGHT"),
                dict(
                    type="text",
                    text="Проверка цены не прошла. Предлагаю исправить округление.",
                ),
            ]
        },
    )

if mode in ("observed", "observed-ask") and not resume:
    emit(
        type="assistant",
        message={
            "content": [
                dict(
                    type="tool_use",
                    name="write_file" if mode == "observed" else "ask_user_question",
                    id="unconfirmed",
                    input={},
                )
            ]
        },
    )
if mode in (
    "ask",
    "invalid",
    "repeat",
    "slow",
    "swap",
    "secret",
    "evidence",
    "observed",
    "observed-ask",
) and (not resume or mode == "repeat"):
    items = [
        dict(
            question="Выберите цвет",
            options=[{"label": "Красный", "description": "яркий"}, "Синий"],
        ),
        dict(
            question="Выберите платформы", options=["Windows", "Mac"], multiSelect=True
        ),
        dict(question="Комментарий"),
    ]
    if mode == "secret":
        items[0]["question"] = "password=not-for-history"
    ask_permission("ask_user_question", "question1", dict(questions=items), "deny")
    emit(
        type="result",
        session_id=sid,
        is_error=False,
        subtype="success",
        result="IGNORE",
    )
    sys.exit()

if resume:
    if mode == "evidence":
        assert "expected 42" in text and "исправить округление" in text
        assert "OMIT_" not in text
    assert (
        "Синий" in text
        and "Свой вариант" in text
        and "Windows" in text
        and "Mac" in text
    )
for index in range(2):
    rid = str(index) if mode != "duplicate" else "0"
    args = (
        {"questions": ["not interactive"]}
        if mode == "survey"
        else dict(command="SYNTHETIC_DO_NOT_LOG")
    )
    ask_permission("test_new_tool", rid, args, "allow")
    if mode == "lost":
        sys.exit(1)
    if mode == "hang":
        time.sleep(20)
    emit(
        type="user",
        session_id=sid,
        message=dict(
            content=[dict(type="tool_result", tool_use_id="c" + rid, is_error=False)]
        ),
    )
emit(
    type="result",
    session_id=sid,
    subtype="success",
    is_error=False,
    permission_denials=[],
    result="Решение принято",
)
