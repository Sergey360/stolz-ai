"""Synthetic model picker. Enforces settings on every process, including --resume."""

import json
import os
import sys
import uuid

mode = sys.argv[1]
native = "default" in sys.argv
resume = "--resume" in sys.argv
sid = sys.argv[sys.argv.index("--resume") + 1] if resume else str(uuid.uuid4())
if not native:
    assert (
        "plan" in sys.argv
        and "read_file" in sys.argv
        and "ask_user_question" in sys.argv
    )
    assert "OPENAI_API_KEY" not in os.environ
model = effort = None


def emit(**obj):
    print(json.dumps(obj), flush=True)


def read():
    return json.loads(sys.stdin.buffer.readline())


while True:
    obj = read()
    if obj["type"] == "user":
        break
    body = obj["request"]
    op = body["subtype"]
    result = dict(subtype=op)
    if op == "initialize":
        caps = dict(can_get_available_models=True, can_set_model=True)
        if mode != "no-effort":
            caps["can_set_effort"] = True
        if mode == "no-catalog":
            caps = {}
        result.update(session_id=sid, capabilities=caps)
    elif op == "get_available_models":
        result.update(models=[dict(id="fast"), dict(id="pro")])
    elif op == "set_model":
        model = body["model"]
        result.update(model="wrong" if mode == "wrong" else model)
    elif op == "set_effort":
        assert mode != "no-effort"
        effort = body["effort"]
        result.update(
            effort=effort,
            applied=effort in (["low"] if model == "fast" else ["medium", "high"]),
        )
    else:
        sys.exit(4)
    emit(
        type="control_response",
        response=dict(request_id=obj["request_id"], subtype="success", response=result),
    )

assert obj["session_id"] == sid and obj["parent_tool_use_id"] is None
if mode == "readiness":
    assert not os.listdir() and not resume and not native
    assert obj["message"]["content"] == (
        'This is a connection test. Do not use any tools.\nReply with exactly {"status":"STOLZ_OK"}.'
    )
    prompt = {"recent": []}
else:
    prompt = json.loads(obj["message"]["content"].rsplit("\n", 1)[1])
is_delegate = "questions" in prompt
expected = ("pro", "high") if is_delegate and mode != "inherit" else ("fast", "low")
assert (model, effort) == (expected[0], None if mode == "no-effort" else expected[1])
if is_delegate:
    assert not resume and not native
emit(
    type="system",
    subtype="init",
    model=model,
    session_id=sid,
    cwd=os.getcwd(),
    tools=["ask_user_question"] if native else [],
    mcp_servers=[],
    permission_mode="default" if native else "plan",
)
if mode == "swap":
    emit(
        type="stream_event",
        event=dict(type="message_start", message={"model": "other"}),
    )
    emit(
        type="control_request",
        request_id="bad",
        request=dict(
            subtype="can_use_tool", tool_name="shell", tool_use_id="c", input={}
        ),
    )
    sys.exit(0)
if is_delegate:
    result = json.dumps(dict(answers=[1], reason="fixture", sources=["goal"]))
    if mode == "browser":
        if not prompt["materials"]:
            result = json.dumps(
                {"research": [{"op": "read", "source": "lib1", "path": "palette.md"}]}
            )
        else:
            assert "Blue" in prompt["materials"]["R1"]["result"]["text"]
            result = json.dumps(
                dict(
                    answers=[1],
                    reason="В палитре согласован синий цвет.",
                    sources=["R1", "projectPolicy"],
                )
            )
elif native and not resume:
    emit(
        type="control_request",
        request_id="q",
        request=dict(
            subtype="can_use_tool",
            tool_name="ask_user_question",
            tool_use_id="cq",
            input=dict(
                questions=[
                    dict(question="Какой цвет выбрать?", options=["Red", "Blue"])
                ]
            ),
        ),
    )
    assert read()["response"]["response"]["behavior"] == "deny"
    result = "question"
elif native:
    assert prompt["decisions"] and "B" in prompt["decisions"][0]
    result = "ok"
elif "fees.py" not in str(prompt["recent"]):
    result = json.dumps(dict(op="read", path="fees.py"))
else:
    result = json.dumps(dict(op="finish", text="ok"))
emit(
    type="result",
    session_id=sid,
    subtype="success",
    model=model,
    is_error=False,
    result=result,
    permission_denials=[],
    num_turns=1,
)
