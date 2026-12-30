"""A synthetic, stateful stdio peer. No real CLI, credentials, or network."""

import json
import sys
import threading
import uuid
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from workbench.codex import DISABLED


class Pipe:
    def __init__(self, peer, argv, cwd, env):
        self.peer, self.argv, self.cwd = peer, argv, str(cwd)
        assert not {"OPENAI_API_KEY", "QWEN_API_KEY", "GITHUB_TOKEN"}.intersection(env)
        self.closed = threading.Event()
        self.pending = deque()
        self.peer.pipes.append(self)

    def send(self, data):
        for line in data.splitlines():
            msg = json.loads(line.decode())
            self.peer.calls.append(msg)
            self.peer.dispatch(self, msg["method"], msg.get("params", {}), msg.get("id"))

    def read(self, deadline, check):
        if self.peer.on_read:
            self.peer.on_read(self)
        check()
        if not self.pending:
            return b""
        return (json.dumps(self.pending.popleft()) + "\n").encode()

    def close(self):
        self.closed.set()

    def result(self, number, **value):
        self.pending.append(dict(id=number, result=value))

    def event(self, method, **value):
        self.pending.append(dict(method=method, params=value))


class Peer:
    key = "codex"
    version = "0.162.1"
    level = 6

    def __init__(self):
        self.calls, self.pipes, self.sent = [], [], []
        self.actions = []
        self.observed = set()
        self.mode = ""
        self.on_read = None
        self.forced = None
        self.label = "Codex CLI"

    @contextmanager
    def installed(self):
        def start(argv, cwd, env):
            return Pipe(self, argv, cwd, env)

        def executable(name):
            if name != self.key:
                raise AssertionError("Unexpected client " + name)
            return str(Path(sys.executable).resolve())

        with patch("workbench.providers.executable", executable), patch(
            "workbench.agent_protocol.Child", start
        ), patch("workbench.engine.Engine.agent", side_effect=AssertionError("GigaCode invoked")):
            yield

    def next(self, sid, prompt):
        self.sent.append((sid, prompt))
        if self.actions:
            value = self.actions.pop(0)
        elif sid not in self.observed:
            self.observed.add(sid)
            value = dict(op="read", path="fees.py", offset=0)
        else:
            value = dict(op="finish", text="Prices reviewed")
        return json.dumps(value, ensure_ascii=False)

    def dispatch(self, pipe, method, p, rid):
        mode = self.mode
        if method == "initialize":
            assert "app-server" in pipe.argv and all(flag in pipe.argv for flag in DISABLED)
            pipe.result(rid, userAgent="stolz_ai/" + self.version + " (local)")
            pipe.event("remoteControl/status/changed", status="disabled")
        elif method == "initialized":
            pass
        elif method == "account/read":
            pipe.result(rid, account=None if mode == "login" else dict(
                type="chatgpt", email="changed" if mode == "account" else "test-user"
            ), requiresOpenaiAuth=True)
        elif method == "config/read":
            pipe.result(rid, config=dict(
                features={name: (name == "shell_tool" and mode == "unsafe") for name in DISABLED},
                model_provider="other" if mode == "endpoint" else "openai",
                mcp_servers={"example": {"env": {"TOKEN": "never export this"}}},
                plugins={"sample": {"enabled": True}},
            ))
        elif method == "model/list":
            second = "cursor" in p
            pipe.result(rid, data=[dict(
                model="helper" if second else "writer", hidden=False,
                supportedReasoningEfforts=[{"reasoningEffort": "high"}],
            )], nextCursor=None if second and mode != "loop" else "page2")
        elif method in ("thread/start", "thread/resume"):
            cfg = p["config"]
            assert p["approvalPolicy"] == "never" and p["sandbox"] == "read-only"
            assert cfg["mcp_servers"]["example"] == {"enabled": False}
            assert cfg["plugins"]["sample"] == {"enabled": False}
            assert cfg["web_search"] == "disabled"
            assert "never export this" not in json.dumps(p)
            sid = self.forced or p.get("threadId") or str(uuid.uuid4())
            if method == "thread/resume":
                assert p["excludeTurns"] and "previous" not in p
                if mode == "different":
                    sid = str(uuid.uuid4())
            model = "other" if mode == "model" else p.get("model", "writer")
            effort = "low" if mode == "effort" else cfg.get("model_reasoning_effort", "high")
            pipe.state = dict(
                id=sid, model=model, reasoningEffort=effort, cliVersion=self.version,
                modelProvider="openai", cwd=pipe.cwd, status=dict(type="idle"),
            )
            pipe.result(rid, thread=pipe.state, model=model, modelProvider="openai",
                        reasoningEffort=effort, approvalPolicy="never", cwd=pipe.cwd,
                        sandbox=dict(type="readOnly", networkAccess=mode == "network"))
            if mode == "mcp":
                pipe.event("mcpServer/startupStatus/updated", status="ready")
            if method == "thread/resume":
                pipe.event("thread/tokenUsage/updated", threadId=sid, turnId="old")
        elif method == "thread/read":
            pipe.result(rid, thread=pipe.state)
        elif method == "turn/start":
            sid = p["threadId"]
            assert sid == pipe.state["id"]
            answer = self.next(sid, p["input"][0]["text"])
            if mode in ("quota", "ambiguous", "after-event"):
                if mode == "after-event":
                    pipe.event("thread/tokenUsage/updated", threadId=sid, turnId="other")
                info = dict(code="insufficient_quota") if mode != "ambiguous" else {}
                pipe.pending.append(dict(id=rid, error=dict(
                    code=-32000, message="quota_exceeded", data=info)))
                return
            turn = str(uuid.uuid4())
            pipe.result(rid, turn=dict(id=turn, status="inProgress"))
            pipe.event("turn/started", threadId=sid, turn=dict(id=turn, status="inProgress"))
            if mode == "lost":
                return
            address = dict(threadId=sid, turnId=turn)
            if mode == "request":
                pipe.pending.append(dict(method="item/tool/requestUserInput", id=21, params={}))
            if mode == "tool":
                pipe.event("item/started", **address, item=dict(type="commandExecution"))
            pipe.event("item/completed", **address, item=dict(type="reasoning", text="private thought"))
            pipe.event("item/completed", **address, item=dict(
                type="agentMessage", phase="commentary", text="discard this",
            ))
            pipe.event("item/completed", **address, item=dict(
                type="agentMessage", phase="partial_answer", text='{"op":"write","path":"ignored"}',
            ))
            if mode == "wrongTurn":
                address["turnId"] = str(uuid.uuid4())
            if mode == "wrongThread":
                address["threadId"] = str(uuid.uuid4())
            for _ in range(2 if mode == "duplicate" else 1):
                pipe.event("item/completed", **address, item=dict(
                    type="agentMessage", phase="final_answer", text=answer,
                ))
            pipe.event("thread/tokenUsage/updated", **address,
                       tokenUsage=dict(last=dict(totalTokens=81000), modelContextWindow=100000))
            pipe.event("turn/completed", threadId=sid,
                       turn=dict(id=turn, status="failed" if mode == "failed" else "completed"))
        elif method != "turn/interrupt":
            raise AssertionError("Unexpected RPC " + method)
