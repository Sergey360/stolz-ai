import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from gigacode2api.api_formats import CHAT, RESPONSES
from workbench.giga import wire
from workbench.local_api import MAX_BODY, local_server
from workbench.runner import Block

MODELS = "/v1/models"
PEER = str(Path(__file__).with_name("api_peer.py").resolve())


@contextmanager
def serve(home, mode="normal"):
    with local_server(home, [sys.executable, "-I", PEER, mode], 0) as server:
        th = threading.Thread(target=server.serve_forever, args=(0.02,))
        th.start()
        try:
            yield server
        finally:
            server.shutdown()
            th.join(3)


def chat(value="привет", **options):
    return {"model": "fast", "messages": [dict(role="user", content=value)], **options}


class APITest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.marker = self.home / "api.json"
        self.policy = self.home / "policy.json"

    def start(self, mode="normal"):
        self.srv = self.enterContext(serve(self.home, mode))
        self.info = json.loads(self.marker.read_text("utf8"))
        self.key = self.info["api_key"]

    def connect(self, path=MODELS, obj=None, **headers):
        c = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=10)
        default = {
            "Authorization": "Bearer " + self.key,
            "Content-Type": "application/json",
        }
        data = (
            obj
            if isinstance(obj, bytes)
            else wire(obj).encode()
            if obj is not None
            else None
        )
        c.request("GET" if obj is None else "POST", path, data, {**default, **headers})
        self.addCleanup(c.close)
        return c, c.getresponse()

    def call(self, path=MODELS, obj=None, status=200, **headers):
        c, r = self.connect(path, obj, **headers)
        body = r.read().decode()
        c.close()
        self.assertNotIn("PRIVATE", body)
        self.assertNotIn(self.key, body)
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
        self.assertEqual(status, r.status, body[:180])
        if status >= 400:
            self.assertEqual(r.getheader("x-should-retry"), "false")
            return json.loads(body)["error"]
        if "text/event-stream" in r.getheader("Content-Type", ""):
            return [
                json.loads(v[6:]) if v != "data: [DONE]" else "[DONE]"
                for v in body.splitlines()
                if v.startswith("data: ")
            ]
        return json.loads(body)

    def test_owner_lifetime(self):
        with serve(self.home) as srv:
            data = json.loads(self.marker.read_text())
            self.assertEqual(data["base_url"], f"http://127.0.0.1:{srv.server_port}/v1")
            with self.assertRaises(Block):
                with local_server(self.home, port=0):
                    self.fail("duplicate owner")
            if os.name != "nt":
                self.assertEqual(self.marker.stat().st_mode & 0o077, 0)
        self.assertFalse(self.marker.exists())
        self.start()
        self.assertNotEqual(data["api_key"], self.key)

    @unittest.skipUnless(os.name == "nt", "Windows DACL")
    def test_windows_key_acl(self):
        self.start()
        script = """
$ErrorActionPreference = 'Stop'
$acl = [System.IO.File]::GetAccessControl($env:AW_TEST_MARKER)
if (-not $acl.AreAccessRulesProtected) { exit 1 }
$rules = $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])
foreach ($rule in $rules) {
    if ($rule.IsInherited -or $rule.IdentityReference.Value -notin @('S-1-3-4','S-1-5-18','S-1-5-32-544')) { exit 2 }
}
if ($rules.Count -ne 3) { exit 3 }
"""
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            env={**os.environ, "AW_TEST_MARKER": str(self.marker)},
            check=True,
            timeout=15,
        )

    @unittest.skipUnless(os.name == "nt", "Windows DACL")
    def test_windows_acl_failure_does_not_publish_key(self):
        with patch(
            "gigacode2api.api_key._windows_create", side_effect=PermissionError()
        ):
            with self.assertRaises(PermissionError):
                with local_server(self.home, port=0):
                    self.fail("key published without ACL")
        self.assertFalse(self.marker.exists())

    def test_http_boundaries_before_cli(self):
        self.start("wait")
        with patch("gigacode2api.local_api.invoke", side_effect=AssertionError) as run:
            self.call(status=401, Authorization="")
            self.call(status=403, Host="outside.invalid")
            self.call(status=403, Origin="https://outside.invalid")
            self.call("/v1/embeddings", {}, 404)
            self.call(CHAT, b"x" * (MAX_BODY + 1), 413)
            self.call(CHAT, b'{"a":1,"a":2}', 400)
            self.call(CHAT, b"\xff", 400)
            self.call(CHAT, chat(), 415, **{"Content-Type": "text/plain"})
            for field, value in (
                ("tools", []),
                ("stream", "yes"),
                ("temperature", 0),
                ("store", True),
                ("messages", [dict(role="user", content=[dict(type="image")])]),
            ):
                error = self.call(CHAT, chat(**{field: value}), 400)
                self.assertTrue(error["param"].startswith(field))
            self.call(
                RESPONSES,
                dict(model="fast", input="?", previous_response_id="resp_x"),
                400,
            )
            run.assert_not_called()

    def test_actual_capabilities(self):
        self.start()
        with patch.dict(
            os.environ, OPENAI_API_KEY="PRIVATE", OPENAI_BASE_URL="PRIVATE"
        ):
            data = self.call()
        self.assertEqual(data["object"], "list")
        self.assertEqual(
            [(m["id"], m["reasoning_efforts"]) for m in data["data"]],
            [("fast", ["low"]), ("pro", ["medium", "high"])],
        )
        self.assertEqual(self.call(CHAT, chat(model="gone"), 400)["param"], "model")
        self.assertEqual(
            self.call(CHAT, chat(reasoning_effort="high"), 400)["param"],
            "reasoning_effort",
        )
        error = self.call(
            RESPONSES, dict(model="pro", input="?", reasoning=dict(effort="max")), 400
        )
        self.assertEqual(error["param"], "reasoning.effort")

    def test_default_only(self):
        self.start("no-effort")
        self.assertTrue(all(not m["reasoning_efforts"] for m in self.call()["data"]))
        self.call(CHAT, chat(reasoning_effort="low"), 400)
        self.assertEqual(
            self.call(CHAT, chat())["choices"][0]["message"]["content"],
            "fast/None привет",
        )

    def test_legacy_and_task_isolation(self):
        self.start("legacy")
        self.assertTrue(all(not m["reasoning_efforts"] for m in self.call()["data"]))
        self.assertEqual(
            self.call(CHAT, chat())["choices"][0]["message"]["content"],
            "fast/None привет",
        )
        req = dict(model="fast", input="OK")
        self.assertEqual(
            self.call(RESPONSES, req)["output"][0]["content"][0]["text"], "fast/None OK"
        )
        self.call(RESPONSES, dict(**req, reasoning={"effort": "high"}), 400)
        self.srv.agent[-1] = "permission"
        self.assertEqual(self.call(RESPONSES, req, 502)["code"], "action_denied")

    def test_json_and_history(self):
        self.start()
        messages = [
            dict(role="system", content="пиши коротко"),
            dict(role="developer", content="помоги"),
            dict(role="user", content="тест"),
            dict(role="assistant", content="ок"),
            dict(role="user", content="history"),
        ]
        c = self.call(CHAT, chat(messages=messages, reasoning_effort="low"))
        self.assertEqual(
            json.loads(c["choices"][0]["message"]["content"].split(" ", 1)[1]), messages
        )
        self.assertEqual(c["usage"]["prompt_tokens"], 10)
        r = self.call(
            RESPONSES,
            dict(
                model="pro",
                instructions="пиши коротко",
                input=messages[1:],
                reasoning={"effort": "high"},
                store=False,
            ),
        )
        self.assertEqual(
            json.loads(r["output"][0]["content"][0]["text"].split(" ", 1)[1]), messages
        )
        self.assertEqual(r["status"], "completed")
        clean = self.call(CHAT, chat("только я"))["choices"][0]["message"]["content"]
        self.assertEqual(clean, "fast/None только я")

    def test_sse(self):
        self.start()
        events = self.call(
            CHAT,
            chat(
                [dict(type="text", text="да")],
                stream=True,
                stream_options=dict(include_usage=True),
            ),
        )
        self.assertEqual(events[-1], "[DONE]")
        self.assertEqual(events[-2]["usage"]["total_tokens"], 14)
        self.assertEqual(events[-3]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(
            "".join(e["choices"][0]["delta"].get("content", "") for e in events[:-2]),
            "fast/None да",
        )
        events = self.call(
            RESPONSES,
            dict(
                model="pro", input="ещё", stream=True, reasoning=dict(effort="medium")
            ),
        )
        self.assertEqual(events[0]["type"], "response.created")
        self.assertEqual(
            [e["sequence_number"] for e in events], list(range(len(events)))
        )
        self.assertEqual(events[-1]["type"], "response.completed")
        self.assertEqual(
            "".join(
                e["delta"] for e in events if e["type"] == "response.output_text.delta"
            ),
            "pro/medium ещё",
        )

    def test_final_only(self):
        self.start("final-only")
        self.assertEqual(
            self.call(CHAT, chat(stream=True))[-3]["choices"][0]["delta"]["content"],
            "fast/None привет",
        )

    def test_protocol_errors(self):
        self.start()
        for mode, expected in [
            ("login", 503),
            ("wrong-id", 502),
            ("wrong-model", 502),
            ("wrong-start", 502),
            ("wrong-assistant", 502),
            ("tools", 502),
            ("permission", 502),
            ("tool-call", 502),
            ("late", 502),
        ]:
            with self.subTest(mode=mode):
                self.srv.agent[-1] = mode
                e = self.call(CHAT, chat(), expected)
                if mode == "login":
                    self.assertEqual(e["code"], "login_required")

    def test_failed_stream(self):
        self.start("broken")
        events = self.call(CHAT, chat(stream=True))
        self.assertIn("error", events[-1])
        self.assertNotIn("[DONE]", events)
        self.srv.agent[-1] = "late"
        events = self.call(RESPONSES, dict(model="fast", input="test", stream=True))
        self.assertEqual(events[-1]["type"], "error")
        self.assertNotIn("response.completed", [e["type"] for e in events])

    def test_policy_revocation_and_busy(self):
        self.start()
        for p in (
            {"disabled": ["api"]},
            {"disabled": ["steps"]},
            {"disabled": ["analysis"]},
            {"strict": True},
            {"requireSpec": True},
        ):
            self.policy.write_text(wire(p))
            self.call(status=403)
        self.policy.write_text("{}")
        c, r = self.connect(CHAT, chat("hold", stream=True))
        self.assertEqual(r.status, 200)
        self.call(status=429)
        self.policy.write_text('{"disabled":["cli"]}')
        self.assertIn(b"policy_denied", r.read())
        c.close()

    def test_timeout_and_disconnect(self):
        self.start("wait")
        self.policy.write_text('{"turnSeconds":1}')
        self.call(CHAT, chat(), 504)
        self.srv.agent[-1] = "normal"
        self.policy.write_text("{}")
        c, r = self.connect(CHAT, chat("hold", stream=True))
        self.assertEqual(r.status, 200)
        r.close()
        c.close()
        self.assertTrue(self.srv.slot.acquire(timeout=4))
        self.srv.slot.release()
        self.call(CHAT, chat())
