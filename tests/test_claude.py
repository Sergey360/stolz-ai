"""SP03. Real policy, sessions, cancellation and queue with a simulated trusted boundary."""

import json
import os
import threading
import time
from unittest.mock import patch

from tests.test_scenarios import Flow, step
from workbench import claude, probes, providers, teams
from workbench.paths import Block, digest


class Claude(Flow):
    def setUp(self):
        super().setUp()
        self.command = self.base / ("boundary.exe" if os.name == "nt" else "boundary")
        self.command.write_bytes(b"synthetic boundary")
        self.cfg = dict(argv=[str(self.command)], sha256=digest(b"synthetic boundary"),
                        account=digest(b"guest"), recipient="test.example", clientSha256=digest(b"cli"),
                        model="text-model", version="2.1.358", isolation=claude.MODE)
        self.calls, self.sessions = [], []
        self.failure = None
        self.enterContext(patch("workbench.clients.directories", return_value=[]))
        self.enterContext(patch("workbench.claude.runner.run", side_effect=self.run_peer))

    def configure(self):
        (self.home / "policy.json").write_text(json.dumps({"isolatedClaude": self.cfg}), encoding="utf-8")

    def run_peer(self, argv, cwd, check, *, data, env, timeout):
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("PATH", env)
        self.assertEqual(list(cwd.iterdir()), [])
        self.assertEqual(str(cwd), env["HOME"])
        self.assertNotIn(str(self.root), str(env))
        self.assertGreater(timeout, 0)
        check()
        if argv[-1] == "--stolz-isolation":
            report = {k: self.cfg[k] for k in ("account", "recipient", "version", "isolation", "clientSha256")}
            report["controls"] = sorted(claude.CONTROLS)
            if self.failure == "hooks":
                report["controls"].remove("noHooks")
            return 0, json.dumps(report).encode()
        self.assertEqual(argv[1:5], ["--stolz-claude", self.cfg["clientSha256"], self.cfg["account"], "test.example"])
        if argv[-1] == "--version":
            if self.failure == "version":
                return 0, b"0.9.9 (Claude Code)"
            if self.failure == "login":
                return 77, b""
            return 0, b"2.1.358 (Claude Code)"
        if argv[-1] == "--help":
            flags = [*claude.FLAGS, "--model", "--session-id"]
            if self.failure == "unsafe":
                flags.remove("--restricted")
            return 0, " ".join(flags).encode()
        self.assertEqual(argv[5:5+len(claude.FLAGS)], claude.FLAGS)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertNotIn("--resume", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertEqual(argv[-2:], ["--model", "text-model"])
        self.assertNotIn(data.decode(), str(argv))
        self.calls.append(data.decode())
        sid = argv[argv.index("--session-id") + 1]
        self.assertNotIn(sid, self.sessions)
        self.sessions.append(sid)
        if self.failure == "wait":
            self.entered.set()
            while True:
                time.sleep(.02)
                check()
        reply = dict(type="result", subtype="success", is_error=False, permission_denials=[], num_turns=1,
                     session_id=sid, modelUsage={"text-model": {}}, result='{"status":"STOLZ_OK"}'
                     if data.decode() == probes.TEST else "Brief response")
        if isinstance(self.failure, dict):
            reply.update(self.failure)
        return 0, json.dumps(reply).encode()

    def rd(self, action, **data):
        return self.app.readiness.handle("readiness-" + action, data)

    def entry(self):
        return next(v for v in self.rd("list")["entries"] if v["key"] == "claude")

    def target(self):
        return dict(key="claude", generation=self.entry()["generation"])

    def finish(self, item):
        with self.app.store.mutex:
            job = self.app.readiness.jobs.get("claude")
        if job:
            job.thread.join(4)
            self.assertFalse(job.thread.is_alive())
        return self.entry()[item]["code"]

    def inspect(self):
        self.rd("check", **self.target())
        return self.finish("catalog")

    def confirm(self, role="documentation"):
        preview = self.rd("preview", **self.target(), role=role, model="text-model")
        self.assertEqual(preview["recipient"], "test.example")
        self.rd("run", ticket=preview["ticket"], confirmed=True)
        return self.finish("probe")

    def selection(self):
        saved = self.api("profiles")["claude"]
        return dict(agentProfile=saved["profile"], model=saved["model"], connection="claude", budget=2)

    def test_discovery_cannot_run_a_host_cli_or_grant_author(self):
        with patch("workbench.claude.execute") as run:
            self.assertTrue(self.entry()["isolationRequired"])
            with self.assertRaises(Block):
                self.rd("check", **self.target())
            self.configure()
            self.assertTrue(self.entry()["canCheck"])
            self.assertEqual(self.entry()["roles"], ["reviewer", "documentation"])
            run.assert_not_called()
        self.assertNotIn("claude", [c["id"] for c in self.app.providers.info()])
        with self.assertRaises(Block):
            providers.connection(dict(route="cli", connectionId="claude"))
        self.assertEqual(self.inspect(), "catalog")
        with self.assertRaises(Block):
            self.rd("use", **self.target())
        with self.assertRaises(Block):
            self.confirm("primary")
        self.assertIsNone(self.api("profiles")["claude"])

    def test_cli_fragment_rechecks_role_account_and_session(self):
        self.cfg.update(billing=dict(group="demo", daily=4))
        self.configure()
        self.assertEqual(self.inspect(), "catalog")
        self.assertEqual(self.confirm(), "answered")
        self.assertEqual(self.calls, [probes.TEST])
        selected = self.selection()
        for role in ("primary", "reviewer", "delegate"):
            with self.assertRaises(Block):
                teams.resolve(self.app, selected, role, {})
        data = self.form(step("see", "agent", "p"))
        data["bindings"]["members"]["see"] = selected
        self.begin(data)
        self.tick("done")
        self.assertEqual(self.value("see"), "Brief response")
        self.assertIn("Selected sample", self.calls[-1])
        self.assertNotIn(self.task()["goal"], self.calls[-1])
        self.assertNotIn(str(self.root), self.calls[-1])
        self.assertEqual(len(set(self.sessions)), 2)
        self.assertEqual(self.app.store.db.execute(
            "SELECT count(*) FROM external_usage WHERE state='spent'").fetchone()[0], 2)
        self.assertEqual(self.confirm("reviewer"), "answered")
        self.assertEqual(teams.resolve(self.app, selected, "reviewer", {})["verifiedRole"], "reviewer")
        self.cfg["account"] = digest(b"another")
        self.configure()
        self.assertTrue(self.call("preview", **data)["issues"])
        self.assertFalse(self.srv.calls)

    def test_unsafe_cli_or_missing_login_never_gets_a_prompt(self):
        self.configure()
        for self.failure, code in (("unsafe", "version"), ("version", "version"), ("hooks", "version"),
                                   ("login", "signin")):
            self.assertEqual(self.inspect(), code)
        self.command.write_bytes(b"replacement")
        with self.assertRaises(Block):
            self.inspect()
        self.assertFalse(self.calls)

    def test_only_complete_one_turn_results_of_selected_session_are_eligible(self):
        self.configure()
        for self.failure in ({"num_turns": 2}, {"permission_denials": ["tool"]}, {"session_id": "other"},
                             {"modelUsage": {"other": {}}}, {"is_error": True}):
            self.assertEqual(self.inspect(), "catalog")
            self.assertNotEqual(self.confirm(), "answered")
            self.assertIsNone(self.api("profiles")["claude"])

    def test_stop_after_send_does_not_replay_or_authorize(self):
        self.configure()
        self.entered = threading.Event()
        self.failure = "wait"
        self.assertEqual(self.inspect(), "catalog")
        preview = self.rd("preview", **self.target(), role="documentation", model="text-model")
        task = self.rd("run", ticket=preview["ticket"], confirmed=True)
        self.assertTrue(self.entered.wait(3))
        self.rd("stop", id=task["id"])
        self.assertEqual(self.finish("probe"), "unknown")
        self.assertIsNone(self.api("profiles")["claude"])
        self.assertEqual(self.calls, [probes.TEST])
