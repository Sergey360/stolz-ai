"""Synthetic GigaCode author + evaluator. Only writes to test-owned temporary roots."""

import json
import os
import sys
import uuid
from pathlib import Path


def emit(**event):
    print(json.dumps(event), flush=True)


def line():
    return json.loads(sys.stdin.buffer.readline())


mode, trace = sys.argv[1:3]
log = Path(trace)
native = (
    "--approval-mode" in sys.argv
    and sys.argv[sys.argv.index("--approval-mode") + 1] == "default"
)
stream = "--input-format" in sys.argv
resume = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else None
sid = resume or str(uuid.uuid4())
model = "builtin"
effort = None
if stream and not native and mode == "collision":
    sid = json.loads(log.read_text("utf-8").splitlines()[0])["id"]
if not native:
    assert "plan" in sys.argv and "--safe-mode" in sys.argv
    assert "read_file" in sys.argv and "ask_user_question" in sys.argv
    assert "OPENAI_API_KEY" not in os.environ
if stream:
    while True:
        obj = line()
        if obj["type"] == "user":
            break
        body = obj["request"]
        op = body["subtype"]
        reply = dict(subtype=op)
        if op == "initialize":
            caps = dict(can_get_available_models=True, can_set_model=True)
            if mode != "no-effort":
                caps["can_set_effort"] = True
            reply.update(session_id=sid, capabilities={} if mode == "legacy" else caps)
        elif op == "get_available_models":
            assert mode != "legacy"
            reply.update(models=[dict(id="fast"), dict(id="pro")])
        elif op == "set_model":
            model = body["model"]
            reply["model"] = model
        elif op == "set_effort":
            effort = body["effort"]
            reply.update(effort=effort, applied=effort == "high")
        else:
            raise ValueError(op)
        emit(
            type="control_response",
            response=dict(
                request_id=obj["request_id"], subtype="success", response=reply
            ),
        )
    assert obj["session_id"] == sid
    prompt = obj["message"]["content"]
else:
    prompt = sys.stdin.buffer.read().decode("utf-8")

data = json.loads(prompt.rsplit("\n", 1)[1])
review = "conditions" in data
feedback = data.get("reviewFeedback")
with log.open("a", encoding="utf-8") as file:
    print(
        json.dumps(
            dict(
                role="review" if review else "author",
                id=sid,
                resume=bool(resume),
                feedback=bool(feedback),
                model=model,
                hint=bool((data.get("last") or {}).get("error"))
                if isinstance(data.get("last"), dict)
                else False,
                effort=effort,
                paths=[row["path"] for row in data["files"]] if review else [],
            )
        ),
        file=file,
    )
if stream:
    emit(
        type="system",
        subtype="init",
        session_id=sid,
        cwd=os.getcwd(),
        model="other" if mode == "swap" else model,
        permission_mode="default" if native else "plan",
        tools=["write_file"] if native or mode == "unsafe" else [],
        mcp_servers=[],
    )
if mode in ("quota", "quota-next", "quota-partial", "quota-text", "quota-no-session") and (
    mode != "quota-next" or data.get("decisions") or data.get("initialGoal")
):
    error = dict(type="result", is_error=True, code="quota_exceeded", session_id=sid)
    if mode == "quota-text":
        error.update(result="quota_exceeded", code="error")
    if mode == "quota-partial":
        error.update(result="some text")
    if mode == "quota-no-session":
        error.pop("session_id")
    emit(**error)
    sys.exit(1)
if review:
    assert not native and not resume and stream
    assert Path.cwd().name.startswith("stolz-review-")
    assert set(data) == {"scenarios", "conditions", "checks", "files"}
    assert "PRIVATE" not in prompt
    if mode == "optional":
        assert data["scenarios"] == [] and len(data["conditions"]) == 1
        assert data["conditions"][0]["observed"] is False
    if mode == "tool":
        emit(
            type="control_request",
            session_id=sid,
            request_id="x",
            request=dict(subtype="can_use_tool", tool_name="shell", input={}),
        )
        sys.exit(0)
    if mode == "disconnect":
        sys.exit(0)
    file = data["files"][0]
    if "round(x)" in file["text"] or mode == "accept":
        result = json.dumps(dict(decision="accept", findings=[]))
    else:
        row = dict(
            condition=data["conditions"][0]["id"],
            path=file["path"],
            line=2,
            problem="1.6 gives 1 <b>bad</b>",
            expected="The value should be 2",
        )
        if mode == "foreign":
            row["condition"] = "unrelated"
        result = json.dumps(dict(decision="revise", findings=[row]))
    if mode == "ambiguous":
        result = '{"decision":"revise","decision":"accept","findings":[]}'
else:
    if feedback:
        assert resume and "1.6 gives 1" in str(feedback)
        if mode == "optional":
            assert feedback[0]["requirement"] == "Корректность кода в переданных файлах"
            assert feedback[0]["scenario"] == "Техническая проверка правок"
        else:
            assert feedback[0]["requirement"] == "Price for region 1"
            assert feedback[0]["scenario"] == "Example 1"
        if mode == "lost":
            sys.exit(3)
    expression = "round(x)" if feedback and mode != "unchanged" else "int(float(x))"
    desired = "def price(x):\n    return " + expression + "\n"
    report = "PRIVATE " + ("after review" if feedback else "draft")
    if mode == "optional" and data.get("initialGoal") and not feedback:
        if data["goal"] == "Проверь ещё раз.":
            assert data["decisions"] == ["А сегодня?"]
        else:
            assert data["goal"] == "А сегодня?" and not data["decisions"]
        result = "Reply only" if native else json.dumps(dict(op="finish", text="Reply only"))
    elif native:
        Path("fees.py").write_text(desired, encoding="utf-8")
        if not resume:
            Path("second.py").write_text("# second\n", encoding="utf-8")
        result = report
    else:
        target = data["write"][0]
        if mode in ("empty-finish", "recover-finish", "legacy-finish") and resume:
            missing = (data.get("last") or {}).get("missingChange")
            if mode == "legacy-finish":
                assert not missing and "Сообщение finish только" not in prompt
            elif mode == "empty-finish" or not data["changed"]:
                assert missing and "Сообщение finish только" in prompt
        if mode == "reset-finish" and not data["history"] and data["decisions"]:
            assert not data["last"] and "Сообщение finish только" not in prompt
        if (
            mode == "reset-finish"
            and len(data["history"]) == 2
            and not data["decisions"]
        ):
            result = json.dumps(dict(op="read", path=target, offset=0))
        elif mode in ("empty-finish", "reset-finish") or (
            mode in ("recover-finish", "legacy-finish") and not resume
        ):
            result = json.dumps(dict(op="finish", text="Draft " + str(uuid.uuid4())))
        elif mode == "extra" and not resume:
            result = json.dumps(
                dict(op="write", path=target, text=desired, comment="not allowed")
            )
        elif mode == "unknown":
            result = json.dumps(dict(op="unavailable"))
        elif mode == "denied":
            result = json.dumps(dict(op="status", extra=True))
        elif (mode == "missing" and not resume) or mode == "always-missing":
            result = json.dumps(dict(op="write", path=target))
        elif data["current"].get(target) != desired:
            result = json.dumps(dict(op="write", path=target, text=desired))
        else:
            result = json.dumps(dict(op="finish", text=report))
emit(
    type="result",
    subtype="success",
    is_error=False,
    session_id=sid,
    permission_denials=[],
    num_turns=1,
    result=result,
)
