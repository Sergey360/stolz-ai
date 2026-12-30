"""QW01–QW06 with an in-process ACP peer. No installed CLI or network account required."""

import json
import sys
import threading
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch

from tests.managed_peer import Peer, Pipe
from tests.project import fixture
from tests.test_codex import AgentContract
from workbench import conversation
from workbench.paths import Block
from workbench.qwen import EXCLUDED, FLAGS


def option(key, value, *choices):
    return dict(id=key, type="select", currentValue=value, options=[dict(value=x) for x in choices])


class QwenPeer(Peer):
    key = "qwen"
    version = "0.27.0"
    level = 7

    def __init__(self):
        super().__init__()
        self.label = "Qwen Code CLI"

    @contextmanager
    def installed(self):
        def probe(argv, cwd, check, env, timeout):
            check()
            assert argv[1:] == ["--help"]
            assert env["QWEN_CODE_UNATTENDED_RETRY"] == "1"
            flags = [x.replace("--no-", "--") for x in FLAGS]
            if self.mode == "unsafe":
                flags.remove("--safe-mode")
            return 0, " ".join(flags).encode()

        with super().installed(), patch("workbench.qwen.run", probe):
            yield

    def config(self, pipe):
        all_models = ["writer", "helper", "foreign", "unbound"]
        if self.mode == "paren":
            all_models.append("sample(openai)")
        rows = [option("mode", "plan", "plan", "default"),
                option("workflow_mode", "off", "off", "on"),
                option("model", pipe.model, *all_models)]
        if pipe.model == "writer":
            rows.append(option("reasoning_effort", pipe.effort, "high", "medium"))
        elif pipe.model == "helper":
            rows.append(option("reasoning_effort", "low", "low"))
        return rows

    def snapshot(self, pipe):
        address = "https://example.test/v1"
        if self.mode == "network":
            address = "https://example.test/v1?unsupported=1"
        if self.mode == "endpoint":
            address = "https://example.test/other"
        models = [dict(modelId=x, _meta=dict(
            authType="openai", baseUrl=address if x != "foreign" else "https://other.test/v1",
            envKey="NEW_KEY" if self.mode == "account" else "TEST_KEY",
        )) for x in (opt["value"] for opt in self.config(pipe)[2]["options"])]
        models[3]["_meta"].pop("baseUrl")
        if self.mode == "ambiguous":
            models.append(models[0])
        return dict(
            models=dict(currentModelId=pipe.model, availableModels=models),
            modes=dict(currentModeId="default" if self.mode == "mode" else "plan"),
            configOptions=self.config(pipe),
        )

    def dispatch(self, pipe, method, p, rid):
        mode = self.mode

        def update(kind, **fields):
            pipe.event("session/update", sessionId=pipe.sid, update=dict(sessionUpdate=kind, **fields))

        if method == "initialize":
            assert p["protocolVersion"] == 1
            assert p["clientCapabilities"] == dict(
                fs=dict(readTextFile=False, writeTextFile=False), terminal=False,
            )
            assert pipe.argv[1:] == [*FLAGS, *EXCLUDED]
            assert {"read_file", "agent", "write_file", "run_shell_command", "skill"} <= set(EXCLUDED)
            pipe.result(rid, protocolVersion=1, agentInfo=dict(
                name="qwen-code", version="0.28.0" if mode == "version" else self.version,
            ), agentCapabilities=dict(loadSession=mode != "no-load"))
        elif method in ("session/new", "session/load"):
            assert p["cwd"] == pipe.cwd and p["mcpServers"] == []
            if mode == "login":
                pipe.pending.append(dict(id=rid, error=dict(
                    code=-32000, message="never export this", data=dict(authMethods=[{}]),
                )))
                return
            pipe.model = "helper" if mode == "model" else "writer"
            pipe.effort = "medium" if mode == "effort" else "high"
            if mode == "mcp":
                pipe.pending.append(dict(id=99, method="fs/read_text_file", params={}))
            if method == "session/new":
                pipe.sid = self.forced or str(uuid.uuid4())
                pipe.result(rid, sessionId=pipe.sid, **self.snapshot(pipe))
            else:
                pipe.sid = p["sessionId"]
                if mode == "different":
                    pipe.sid = str(uuid.uuid4())
                if mode == "missing":
                    pipe.pending.append(dict(id=rid, error=dict(code=-32002)))
                    return
                update("user_message_chunk", content=dict(type="text", text="old"))
                update("agent_message_chunk", content=dict(
                    type="text", text=json.dumps(dict(op="finish", text="discard this")),
                ), _meta={"qwenTranscript": True})
                update("usage_update", used=99999, size=100000)
                pipe.result(rid, **self.snapshot(pipe))
        elif method == "session/set_config_option":
            assert p["sessionId"] == pipe.sid and "_meta" not in p
            if p["configId"] == "model":
                assert p["value"] not in ("foreign", "unbound")
                if mode != "model":
                    pipe.model = p["value"]
                pipe.event("qwen/notify/session/model-update", sessionId=pipe.sid,
                           currentModelId=pipe.model)
            else:
                assert p["configId"] == "reasoning_effort"
                if mode != "effort":
                    pipe.effort = p["value"]
            pipe.result(rid, configOptions=self.config(pipe))
        elif method == "session/prompt":
            assert p["sessionId"] == pipe.sid
            answer = self.next(pipe.sid, p["prompt"][0]["text"])
            if mode == "quota":
                pipe.pending.append(dict(id=rid, error=dict(
                    code=-32000, message="denied", data=dict(code="quota_exceeded"))))
                return
            if mode == "lost":
                return
            if mode == "request":
                pipe.pending.append(dict(id=99, method="session/request_permission", params={}))
            if mode == "tool":
                update("tool_call", status="pending", title="write_file")
            if mode == "wrongThread":
                pipe.sid = str(uuid.uuid4())
            if mode == "otherTitle":
                pipe.event("session/update", sessionId=str(uuid.uuid4()),
                           update=dict(sessionUpdate="session_info_update", title="other"))
            if mode == "title":
                update("session_info_update", title="private title")
                pipe.event("qwen/notify/session/title-update", sessionId=pipe.sid, v=1, title="private title")
            if mode == "otherTitleExtension":
                pipe.event("qwen/notify/session/title-update", sessionId=str(uuid.uuid4()), v=1, title="other")
            if mode == "wrongTurn":
                update("agent_message_chunk", content={"type": "text", "text": "old"},
                       _meta={"qwenTranscript": True})
            if mode == "route":
                pipe.event("qwen/notify/session/model-update", sessionId=pipe.sid,
                           currentModelId="foreign")
            update("agent_thought_chunk", content=dict(type="text", text="private thought"))
            for part in (answer[:4], answer[4:]):
                update("agent_message_chunk", content=dict(type="text", text=part))
            if mode != "no-usage":
                update("usage_update", used=81000, size=100000)
            if mode == "duplicate":
                pipe.pending.append(dict(id=rid, result=dict(stopReason="end_turn"), error={}))
            pipe.result(rid, stopReason="max_tokens" if mode == "failed" else "end_turn")
        elif method == "session/cancel":
            assert rid is None and p["sessionId"]
        else:
            raise AssertionError("Unexpected RPC " + method)


class QwenTask(AgentContract, unittest.TestCase):
    peer_type = QwenPeer

    def test_two_live_connections_keep_their_own_tasks(self):
        codex = Peer()

        def dispatch(argv, cwd, env):
            return Pipe(codex if "app-server" in argv else self.peer, argv, cwd, env)

        gate = threading.Barrier(2, timeout=15)

        def meet(pipe):
            if pipe.peer.sent:
                pipe.peer.on_read = None
                gate.wait()

        self.app.configure(2)
        with patch("workbench.providers.executable", return_value=sys.executable), patch(
            "workbench.agent_protocol.Child", dispatch
        ):
            self.setup_profile()
            left = self.submit(goal="QWEN_TASK_ONLY")
            self.root = self.home.parent / "other-project"
            fixture(self.root)
            self.job.update(root=str(self.root))
            report = self.app.providers.adapters["codex"].catalog()
            right = self.submit(connectionId="codex", agentProfile=report["profile"],
                                models=dict(primary={}), reviewer=dict(enabled=False),
                                goal="CODEX_TASK_ONLY")
            self.peer.on_read = codex.on_read = meet
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(self.app.drive, [left, right]))
            first, second = (self.app.store.get(k) for k in (left, right))
            self.assertEqual(
                (first["state"], second["state"]), ("review", "review"),
                (first["reason"], second["reason"]),
            )
            self.assertNotEqual(first["session"], second["session"])
            for agent, item, other in ((self.peer, first, second), (codex, second, first)):
                self.assertTrue(agent.sent)
                self.assertIn(item["goal"], agent.sent[0][1])
                for sid, prompt in agent.sent:
                    self.assertEqual(sid, item["session"])
                    self.assertNotIn(other["goal"], prompt)
            self.connected().auth.set_pending(True)
            self.assertTrue(self.app.providers.waiting(first))
            self.assertFalse(self.app.providers.waiting(second))
            self.assertFalse(self.app.login)
            self.assertEqual(self.level(), 7)

    def test_scoped_catalog(self):
        self.peer.mode = "paren"
        report = self.connected().catalog()
        self.assertEqual(report["models"], [
            dict(id="writer", efforts=["high", "medium"]),
            dict(id="helper", efforts=["low"]),
            dict(id="sample(openai)", efforts=[]),
        ])
        self.assertFalse(self.peer.sent)
        self.assertEqual(report["profile"]["recipient"], "example.test")
        self.assertNotIn("TEST_KEY", json.dumps(report))
        self.submit(agentProfile=report["profile"], models=dict(primary=dict(id="sample(openai)")))
        t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["appliedModels"]["primary"], {"id": "sample(openai)"})

    def test_unavailable_and_ambiguous_capabilities(self):
        for mode in ("version", "no-load", "ambiguous", "mode", "unsafe"):
            self.peer.mode = mode
            with self.subTest(mode=mode), self.assertRaises(Block):
                self.connected().catalog()
        self.assertFalse(self.peer.sent)

    def test_foreign_model_and_incompatible_effort(self):
        self.setup_profile()
        for choice in (dict(id="foreign"), dict(id="helper", effort="high"), dict(id="unbound")):
            self.submit(models=dict(primary=choice))
            self.assertEqual(self.drive()["state"], "blocked")
        self.assertFalse(self.peer.sent)

    def test_loaded_history_and_estimate(self):
        self.setup_profile()
        self.submit(models=dict(primary=dict(id="writer", effort="medium")))
        first = self.drive()
        self.assertEqual(first["window"]["status"], "estimated")
        self.assertEqual(first["appliedModels"]["primary"]["effort"], "medium")
        conversation.enqueue(self.app, dict(
            id=self.task, revision=first["revision"], token=uuid.uuid4().hex, text="Confirm"
        ))
        self.peer.actions = [dict(op="finish", text="Second answer")]
        again = self.drive()
        self.assertEqual(again["session"], first["session"])
        self.assertEqual(again["result"], "Second answer")
        self.assertFalse(again["capabilities"]["primary"]["compress"])
        self.assertTrue(any(x["method"] == "session/load" for x in self.peer.calls))

    def test_title_is_only_metadata_for_this_session(self):
        self.setup_profile()
        self.peer.mode = "title"
        self.submit()
        t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertNotIn("private title", json.dumps(t))

    def test_title_of_a_different_session_aborts(self):
        self.setup_profile()
        self.peer.mode = "otherTitle"
        self.submit()
        self.assertEqual(self.drive()["state"], "blocked")

    def test_title_extension_of_a_different_session_aborts(self):
        self.setup_profile()
        self.peer.mode = "otherTitleExtension"
        self.submit()
        self.assertEqual(self.drive()["state"], "blocked")

    def test_optional_usage_not_required(self):
        self.setup_profile()
        self.peer.mode = "no-usage"
        self.submit()
        t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertFalse(t["capabilities"]["primary"]["usage"])
        self.assertNotIn("used", t.get("window", {}))

    def test_silent_fallback_aborts_and_cancels(self):
        self.setup_profile()
        self.peer.mode = "route"
        self.submit()
        t = self.drive()
        self.assertEqual(t["state"], "blocked", t["reason"])
        self.assertTrue(t["turnUnknown"])
        self.assertEqual(self.peer.calls[-1]["method"], "session/cancel")
        self.assertFalse(t["result"])

    def test_missing_session_never_sends_new_input(self):
        self.setup_profile()
        previous = self.ask()
        self.peer.mode = "missing"
        t = self.drive()
        self.assertEqual(t["session"], previous)
        self.assertEqual(t["state"], "blocked")
        self.assertEqual(len(self.peer.sent), 1)
        self.assertFalse(self.app.providers.waiting(t))
