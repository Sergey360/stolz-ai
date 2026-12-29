"""Independent protocol peer over stdin/stdout for deterministic fault injection."""

import json
import sys
import time
import uuid
from pathlib import Path

mode = sys.argv[1]
state = Path.cwd()
session = None


def respond(**msg):
    print(json.dumps(dict(jsonrpc="2.0", **msg)), flush=True)


def decision(payload):
    data = json.loads(payload.split("команды терминала.\n", 1)[1])
    if mode == "slow" or (mode == "slow-after-write" and data["changed"]):
        time.sleep(30)
    if mode == "loop":
        return dict(op="list", prefix="")
    if mode == "bad":
        return dict(op="write", path="../work/личное/дневник.md", text="bad")
    if mode == "extra":
        return dict(op="verify", command="echo bad")
    if mode == "ask" and not data["decisions"]:
        return dict(op="ask", text="Допустить изменение?")
    if mode == "regions":
        basis = data["openspec"]
        assert "No publishing" in basis["rootGoal"]
        assert basis["targets"] == data["write"]
        assert len(basis["scenarios"]) == len(data["write"])
        ordered = [item["text"].split()[-1] for item in basis["tasks"]]
        assert set(ordered) == set(data["write"])
        for filename in ordered:
            if filename not in data["changed"]:
                if not (data["last"] or {}).get("text"):
                    return dict(op="read", path=filename)
                return dict(op="replace", path=filename, old="int(x)", new="round(x)")
        return dict(op="finish", text="All assigned prices round correctly.")
    if mode == "analysis":
        if not data["history"]:
            return dict(op="read", path="fees.py")
        return dict(op="finish", text="int truncates the value")
    if "fees.py" in data["write"] and "fees.py" not in data["changed"]:
        if mode == "lost":
            (state / "before").write_text("1")
        return dict(op="replace", path="fees.py", old="int(x)", new="round(x)")
    if "@note" in data["write"] and "@note" not in data["changed"]:
        return dict(
            op="write",
            path="@note",
            text="# Итог\n" + (data["decisions"] or ["round"])[-1],
        )
    if mode == "verify-first" and "Проверка" not in data["history"]:
        return dict(op="verify")
    return dict(op="finish", text="verified")


if "--acp" not in sys.argv:
    prompt = sys.stdin.buffer.read().decode()
    assert "--continue" not in sys.argv and "--safe-mode" in sys.argv
    excluded = {
        sys.argv[i + 1] for i, v in enumerate(sys.argv) if v == "--exclude-tools"
    }
    assert {
        "read_file",
        "run_shell_command",
        "web_fetch",
        "write_file",
        "agent",
    } <= excluded
    assert sys.argv[sys.argv.index("--approval-mode") + 1] == "plan"
    resume = "--resume" in sys.argv
    sid = sys.argv[sys.argv.index("--resume") + 1] if resume else str(uuid.uuid4())
    path = state / ("conversation-" + sid)
    if resume and not path.exists():
        sys.exit(1)
    if mode == "missing" and resume and not (state / "expired").exists():
        (state / "expired").touch()
        print(json.dumps({"is_error": True, "code": "session_not_found"}))
        sys.exit(1)
    if mode == "ambiguous" and resume:
        sys.exit(1)
    if mode == "swap" and resume:
        sid = str(uuid.uuid4())
    if mode == "challenge":
        if resume:
            assert not any(c.isdigit() for c in prompt)
            answer = path.read_text()
        else:
            answer = prompt.split("Remember ")[1].split(".")[0]
            path.write_text(answer)
    else:
        path.touch()
        answer = json.dumps(decision(prompt))
    print(
        json.dumps(
            [
                dict(type="system", session_id=sid, cwd=str(state)),
                dict(type="result", is_error=False, result=answer, session_id=sid),
            ]
        )
    )
    sys.exit(0)

for raw in sys.stdin.buffer:
    msg = json.loads(raw)
    method = msg.get("method")
    mid = msg["id"]
    if not method:
        continue
    params = msg["params"]
    if method == "initialize":
        respond(
            id=mid,
            result=dict(
                protocolVersion=1,
                agentInfo=dict(name="peer", version="1"),
                agentCapabilities=dict(
                    loadSession=True, sessionCapabilities=dict(resume={})
                ),
            ),
        )
    elif method == "session/new":
        if mode == "bridge":
            respond(method="session/requestCredentialsRefresh", params={})
            continue
        session = str(uuid.uuid4())
        respond(id=mid, result=dict(sessionId=session))
    elif method == "session/resume":
        if mode == "lost":
            respond(id=mid, error=dict(code=-32002, message="not found"))
        elif mode == "mismatch":
            respond(id=mid, result=dict(sessionId="different"))
        else:
            session = params["sessionId"]
            respond(id=mid, result={})
    elif method == "session/prompt":
        assert params["sessionId"] == session
        if mode == "die" and (state / "die").exists() is False:
            (state / "die").write_text("yes")
            sys.exit(2)
        if mode == "permissions":
            for i in range(3):
                respond(
                    id=900 + i,
                    method="session/request_permission",
                    params={"sessionId": session},
                )
                if i < 2:
                    assert (
                        json.loads(sys.stdin.buffer.readline())["result"]["outcome"][
                            "outcome"
                        ]
                        == "cancelled"
                    )
            continue
        if mode == "dialog":
            result = 42
        else:
            result = decision(params["prompt"][0]["text"])
        for sid, text in [
            ("unrelated", "do not combine"),
            (session, json.dumps(result)),
        ]:
            respond(
                method="session/update",
                params=dict(
                    sessionId=sid,
                    update=dict(
                        sessionUpdate="agent_message_chunk",
                        content=dict(type="text", text=text),
                    ),
                ),
            )
        respond(id=mid, result=dict(stopReason="end_turn"))
