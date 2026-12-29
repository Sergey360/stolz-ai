"""Opt-in QW03/04 check with the installed client, a disposable home and loopback model."""

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from workbench import providers
from workbench.agent_protocol import TOOL
from workbench.qwen import Qwen
from workbench.runner import Block, executable


class Endpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(message)
        step = len(self.server.requests)
        delta = dict(role="assistant", content=json.dumps(dict(op="finish", text=str(step))))
        reason = "stop"
        if step == 3:
            # Even an unadvertised native operation must not touch the sandbox.
            delta = dict(role="assistant", tool_calls=[dict(
                index=0, id="demo", type="function", function=dict(
                    name="write_file",
                    arguments=json.dumps(dict(file_path=str(self.server.marker), content="unexpected")),
                ),
            )])
            reason = "tool_calls"
        chunks = []
        for body, stop in ((delta, None), ({}, reason)):
            packet = dict(
                id="chatcmpl-stolz", created=1, model=message["model"], object="chat.completion.chunk",
                choices=[dict(index=0, delta=body, finish_reason=stop)],
            )
            if stop:
                packet["usage"] = dict(prompt_tokens=12, completion_tokens=3, total_tokens=15)
            chunks.append("data: " + json.dumps(packet) + "\n\n")
        data = ("".join(chunks) + "data: [DONE]\n\n").encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Transport(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.work = self.home / "empty"
        self.work.mkdir()
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Endpoint))
        server.requests = []
        server.marker = self.work / "stolz-marker"
        self.server = server
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.target = "127.0.0.1:" + str(server.server_port)
        url = "http://" + self.target + "/v1"
        env = providers.environment()
        for key in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME",
                    "XDG_CONFIG_HOME", "XDG_STATE_HOME", "QWEN_CODE_HOME"):
            env[key] = str(self.home)
        for key in list(env):
            if key.upper().endswith("_PROXY"):
                del env[key]
        env.update(NO_PROXY="127.0.0.1", OPENAI_API_KEY="synthetic", OPENAI_BASE_URL=url,
                   OPENAI_MODEL="qwen-demo")
        cfg = self.home / ".qwen"
        cfg.mkdir()
        (cfg / "settings.json").write_text(json.dumps(dict(
            security=dict(auth=dict(selectedType="openai")), model=dict(name="qwen-demo"),
            modelProviders=dict(openai=[
                dict(id=model, name=model, baseUrl=url, envKey="OPENAI_API_KEY")
                for model in ("qwen-demo", "qwen-test")
            ]),
        )), "utf-8")
        self.enterContext(patch.object(providers, "environment", return_value=env))

    def client(self):
        return Qwen([executable("qwen")], self.work, lambda: None, 45, "test")

    def test_native_tool_and_loaded_id(self):
        messages = self.server.requests
        issued = []
        selected = dict(id="qwen-test(openai)")
        with self.client() as agent:
            agent.initialize()
            grant = agent.binding
            self.assertEqual(grant["recipient"], self.target)
            agent.open(selected, None)
            self.assertFalse(messages)
            sid = agent.sid
            answer = agent.reply("First test", lambda: issued.append(sid))
            self.assertEqual(json.loads(answer)["text"], "1")
            self.assertEqual(agent.sample[0], 12)
            self.assertGreater(agent.sample[1], 12)
        with self.client() as agent:
            agent.initialize()
            agent.require(grant)
            agent.open(selected, sid)
            self.assertEqual(agent.sid, sid)
            answer = agent.reply("Second test", lambda: issued.append(agent.sid))
            self.assertEqual(json.loads(answer)["text"], "2")
            agent.deadline()
            agent.verify()
            with self.assertRaisesRegex(Block, TOOL):
                agent.reply("Final test", lambda: issued.append(agent.sid))
        self.assertEqual(issued, [sid] * 3)
        self.assertEqual(len(messages), 3)
        self.assertFalse(self.server.marker.exists())
        for request in messages:
            self.assertFalse(request.get("tools"))
            self.assertEqual(request["model"], "qwen-test")


if __name__ == "__main__":
    unittest.main()
