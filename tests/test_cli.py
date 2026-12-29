import json
import uuid
from unittest.mock import patch

from tests.fixture import Workspace
from tests.test_runtime import agent
from workbench.engine import Engine
from workbench.giga import cli_turn
from workbench.runner import Block
from workbench.server import Server, api


class CLIDialog(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("normal"))
        self.addCleanup(lambda: self.app.close())
        self.request.update(route="cli", mode="document", write=[])

    def launch(self, mode, **changes):
        self.app.argv = agent(mode)
        k = self.app.submit({**self.request, **changes})
        self.app.drive(k)
        return self.app.store.get(k)

    def test_exact_dialog(self):
        t = self.launch("normal")
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertEqual(t["steps"], 2)
        self.assertEqual(len(t["used_sessions"]), 1)
        self.assertEqual(t["restarts"], 0)
        self.assertEqual(t["session_turns"], 2)

    def test_change_session_rejected(self):
        t = self.launch("swap")
        self.assertEqual(t["state"], "blocked")
        self.assertIn("другого сеанса", t["reason"])
        self.assertEqual(t["restarts"], 0)

    def test_session_after_workbench_restart(self):
        t = self.launch("ask")
        self.assertEqual(t["state"], "blocked")
        self.app.close()
        self.app = Engine(self.home, agent("normal"))
        self.app.control(
            t["id"],
            "answer",
            [{"text": "Продолжай"}],
            t["revision"],
            t["question"]["id"],
        )
        self.app.drive(t["id"])
        final = self.app.store.get(t["id"])
        self.assertEqual(final["state"], "done", final["reason"])
        self.assertEqual(final["session"], t["session"])
        self.assertEqual(final["restarts"], 0)

    def test_missing_session_rebuilds_from_journal_once(self):
        t = self.launch("missing")
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertEqual(len(t["used_sessions"]), 2)
        self.assertEqual(t["restarts"], 1)
        history = self.app.store.history(t["id"])
        self.assertEqual(sum(event["kind"] == "write" for event in history), 1)
        self.assertTrue(any(event["kind"] == "restore" for event in history))

    def test_rotate(self):
        (self.home / "policy.json").write_text('{"rotateAfter": 1}')
        t = self.launch("normal")
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertEqual(len(t["used_sessions"]), 2)
        self.assertEqual(t["restarts"], 0)

    def test_rotate_after_a_question(self):
        (self.home / "policy.json").write_text('{"rotateAfter": 1}')
        t = self.launch("ask")
        self.assertEqual(t["state"], "blocked")
        self.app.argv = agent("normal")
        self.app.control(
            t["id"],
            "answer",
            [{"text": "Продолжай"}],
            t["revision"],
            t["question"]["id"],
        )
        self.app.drive(t["id"])
        final = self.app.store.get(t["id"])
        self.assertEqual(final["state"], "done")
        self.assertNotEqual(t["session"], final["session"])
        self.assertEqual(len(final["used_sessions"]), 3)

    def test_rotate_after_unstructured_reply(self):
        (self.home / "policy.json").write_text('{"rotateAfter": 1}')
        with patch("workbench.giga.cli_turn") as turn:
            turn.side_effect = [
                (str(uuid.uuid4()), "invalid"),
                (str(uuid.uuid4()), '{"op":"ask","text":"stop"}'),
            ]
            t = self.launch("normal")
            self.assertEqual(t["reason"], "stop")
            self.assertIsNone(turn.call_args.args[-1])

    def test_no_mixed_session_ids_in_independent_mode(self):
        events = [
            dict(type="system", session_id=str(uuid.uuid4())),
            dict(
                type="result", is_error=False, result="ok", session_id=str(uuid.uuid4())
            ),
        ]
        with patch("workbench.giga.run", return_value=(0, json.dumps(events).encode())):
            with self.assertRaisesRegex(Block, "смешаны"):
                cli_turn(
                    ["test"], self.home, "prompt", lambda: None, 10, independent=True
                )

    def test_acp_bridge_stops_immediately_without_retry(self):
        t = self.launch("bridge", route="acp")
        self.assertEqual(t["state"], "blocked")
        self.assertIn("учётные данные", t["reason"])
        self.assertEqual(t["restarts"], 0)
        self.assertEqual(t["steps"], 1)
        self.assertIsNone(t["session"])

    def test_cli_diag(self):
        self.app.argv = agent("challenge")
        with Server(self.app) as srv:
            data = {"route": "cli", "sendSynthetic": True}
            with self.assertRaises(Block):
                api(srv, "dialog", {"route": "cli"})
            self.assertTrue(api(srv, "dialog", data)["resumed"])
            self.assertIsNone(self.app.busy)
            for forbidden in ("steps", "cli"):
                (self.home / "policy.json").write_text(
                    json.dumps({"disabled": [forbidden]})
                )
                with self.assertRaises(Block):
                    self.app.submit(self.request)
                with self.assertRaises(Block):
                    api(srv, "dialog", data)

    def test_check_new_policy_before_second_prompt(self):
        self.app.argv = agent("challenge")
        with Server(self.app) as srv, patch("workbench.giga.run") as run:

            def change_policy(*args, **kwargs):
                (self.home / "policy.json").write_text('{"disabled":["cli"]}')
                return 0, b"{}"

            run.side_effect = change_policy
            with self.assertRaisesRegex(Block, "Полномочия"):
                api(srv, "dialog", {"route": "cli", "sendSynthetic": True})
            self.assertEqual(run.call_count, 1)
            self.assertIsNone(self.app.busy)

    def test_inconsistent_cli_events(self):
        sid = str(uuid.uuid4())
        last = dict(type="result", result="ok", is_error=False, session_id=sid)
        for events in (
            [{**last, "session_id": None}],
            [{**last, "session_id": "--continue"}],
            [{"type": "system", "cwd": str(self.base)}, last],
            [{"type": "system", "tools": ["unexpected"]}, last],
            [{"type": "assistant", "session_id": str(uuid.uuid4())}, last],
            [
                {"type": "assistant", "message": {"content": [{"type": "tool_use"}]}},
                last,
            ],
            [{**last, "permission_denials": [{}]}],
        ):
            with self.subTest(events=events), patch(
                "workbench.giga.run", return_value=(0, json.dumps(events).encode())
            ):
                with self.assertRaises(Block):
                    cli_turn(["test"], self.home, "prompt", lambda: None, 10)

    def test_unsafe_ids_never_sent(self):
        with patch("workbench.giga.run") as run:
            for value in ("", "last", "--continue", "foo/bar", "id & echo", "a" * 100):
                with self.assertRaises(Block):
                    cli_turn(["test"], self.home, "prompt", lambda: None, 10, value)
            run.assert_not_called()
