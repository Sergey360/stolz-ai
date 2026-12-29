"""Synthetic stream-json process. Only for integration tests on isolated directories."""

import json
import os
import sys
import time
import uuid
from pathlib import Path

mode = sys.argv[1]
sid = str(uuid.uuid4())
model = effort = None
assert "--safe-mode" in sys.argv and "plan" in sys.argv
assert "run_shell_command" in sys.argv and "read_file" in sys.argv
assert "OPENAI_API_KEY" not in os.environ and "OPENAI_BASE_URL" not in os.environ
assert not list(Path.cwd().iterdir())


def write(**obj):
    print(json.dumps(obj), flush=True)


def event(kind, **fields):
    write(type="stream_event", session_id=sid, event=dict(type=kind, index=0, **fields))


for line in sys.stdin.buffer:
    obj = json.loads(line)
    if obj["type"] == "user":
        break
    body = obj["request"]
    op = body["subtype"]
    result = dict(subtype=op)
    if mode == "login":
        write(
            type="control_response",
            response=dict(
                request_id=obj["request_id"],
                subtype="error",
                error="login required PRIVATE",
            ),
        )
        sys.exit()
    if op == "initialize":
        caps = dict(
            can_get_available_models=True,
            can_set_model=True,
            can_set_effort=mode != "no-effort",
        )
        result.update(session_id=sid, capabilities=caps)
        if mode == "legacy":
            caps.pop("can_set_effort")
    elif op == "get_available_models":
        result.update(models=[dict(id="fast"), dict(id="pro")])
    elif op == "set_model":
        model = body["model"]
        result.update(model="other" if mode == "wrong-model" else model)
    elif op == "set_effort":
        assert mode not in ("legacy", "no-effort")
        effort = body["effort"]
        result.update(
            effort=effort,
            applied=effort in (["low"] if model == "fast" else ["medium", "high"]),
        )
    else:
        sys.exit(4)
    write(
        type="control_response",
        response=dict(
            request_id=obj["request_id"] if mode != "wrong-id" else "wrong",
            subtype="success",
            response=result,
        ),
    )

assert obj["session_id"] == sid and obj["parent_tool_use_id"] is None
messages = json.loads(obj["message"]["content"].split("\n", 1)[1])
question = messages[-1]["content"]
if mode == "wait":
    time.sleep(20)
write(
    type="system",
    subtype="init",
    session_id=sid,
    model=model,
    tools=["shell"] if mode == "tools" else [],
    mcp_servers=[],
    permission_mode="plan",
    cwd=os.getcwd(),
)
if mode == "permission":
    write(type="control_request", session_id=sid, request=dict(subtype="can_use_tool"))
    time.sleep(20)
if mode == "tool-call":
    write(
        type="assistant", session_id=sid, message=dict(content=[dict(type="tool_use")])
    )
if question == "history":
    question = json.dumps(messages, ensure_ascii=False)
pieces = [f"{model}/{effort} ", question]
if mode != "final-only":
    event(
        "message_start", message=dict(model="other" if mode == "wrong-start" else model)
    )
    event("content_block_start", content_block=dict(type="thinking"))
    event("content_block_delta", delta=dict(type="thinking_delta", thinking="PRIVATE"))
    event("content_block_stop")
    write(
        type="assistant",
        session_id=sid,
        message=dict(
            model="other" if mode == "wrong-assistant" else model,
            content=[dict(type="thinking", thinking="PRIVATE")],
        ),
    )
    event("content_block_start", content_block=dict(type="text"))
    for part in pieces:
        event("content_block_delta", delta=dict(type="text_delta", text=part))
        if mode == "broken":
            sys.exit(1)
        if question == "hold":
            time.sleep(20)
    event("content_block_stop")
    write(
        type="assistant",
        session_id=sid,
        message=dict(content=[dict(type="text", text="".join(pieces))]),
    )
write(
    type="result",
    subtype="success",
    session_id="wrong" if mode == "late" else sid,
    is_error=False,
    result="".join(pieces),
    permission_denials=[],
    num_turns=1,
    usage=dict(input_tokens=10, output_tokens=4, total_tokens=14),
)
