import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench import conversation, scope, window
from workbench.engine import Engine
from workbench.runner import Block


class Project(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        registry = patch("workbench.resources.DIRECTORY", self.root / "test-claims")
        registry.start()
        self.addCleanup(registry.stop)
        self.project = self.root / "example"
        self.project.mkdir()
        self.app = Engine(self.root / "state", agent("analysis"))
        self.addCleanup(lambda: self.app.close())
        self.base = dict(
            mode="analysis", route="cli", root=str(self.project), goal="Review"
        )

    def start_project(self):
        fixture(self.project)
        key = self.app.submit(dict(self.base, change="add-prices"))
        self.app.drive(key)
        t = self.app.store.get(key)
        self.assertEqual(t["state"], "review", t["reason"])
        return t

    def send(self, t, text="Why?", token="first-message"):
        return conversation.enqueue(
            self.app, dict(id=t["id"], text=text, revision=t["revision"], token=token)
        )

    def test_planning_when_policy_requires_openspec(self):
        (self.app.home / "policy.json").write_text('{"requireSpec":true}', encoding="utf-8")
        for route in ("auto", "manual", "cli", "steps", "acp"):
            key = self.app.submit(
                dict(
                    self.base,
                    route=route,
                    mode="agent" if route == "auto" else "analysis",
                )
            )
            self.assertEqual(self.app.store.get(key)["state"], "planning")
            with self.assertRaises(Block):
                self.app.drive(key, {"op": "list"} if route == "manual" else None)
        t = self.app.store.get(key)
        fixture(self.project)
        scope.bind(self.app, dict(t, change="add-prices"))
        self.assertEqual(self.app.store.get(key)["state"], "paused")
        self.assertEqual(self.app.store.get(key)["steps"], 0)

    @unittest.skipUnless(shutil.which("openspec"), "requires a local OpenSpec CLI")
    def test_real_openspec_project(self):
        self.assertTrue(self.start_project()["scopeChoice"]["links"])

    def test_no_invented_mapping(self):
        fixture(self.project, 2, explicit=False)
        key = self.app.submit(dict(self.base, change="add-prices"))
        with structured_gate():
            self.app.drive(key)
        task = self.app.store.get(key)
        self.assertEqual(task["state"], "blocked")
        self.assertEqual(task["steps"], 0)
        self.assertIn("сценариями", task["reason"])

    def test_explicit_recovery_only_before_acp_session(self):
        fixture(self.project)
        self.app.argv = agent("bridge")
        key = self.app.submit(dict(self.base, change="add-prices", route="acp"))
        with structured_gate(), verify_gate():
            self.app.drive(key)
            t = self.app.store.get(key)
            self.assertTrue(t.get("acpUnavailable"), t["reason"])
            self.assertEqual(t["route"], "acp")
            self.assertFalse(t["session"])
            for rev, gen in [(1, None), (1, t["generation"] - 1), (0, t["generation"])]:
                with self.assertRaises(Block):
                    self.app.control(key, "useCli", revision=rev, expected=gen)
            self.app.control(
                key, "useCli", revision=t["revision"], expected=t["generation"]
            )
            self.app.argv = agent("analysis")
            self.app.drive(key)
            t = self.app.store.get(key)
            self.assertEqual(t["state"], "review", t["reason"])
            self.assertEqual(t["route"], "cli")
            self.assertTrue(t["session"])
            with self.assertRaises(Block):
                self.app.control(
                    key, "useCli", revision=t["revision"], expected=t["generation"]
                )

    def test_one_dialog_and_idempotent_queue(self):
        with structured_gate(), verify_gate():
            t = self.start_project()
            first = self.send(t)
            self.assertEqual(self.send(t), first)
            with self.assertRaises(Block):
                self.send(t, text="collision")
            self.send(t, text="Only local checks", token="second-message")
            gone = self.send(t, text="Not this", token="third-message")
            conversation.withdraw(self.app, gone)
            self.app.drive(t["id"])
            current = self.app.store.get(t["id"])
            self.assertEqual(current["state"], "review", current["reason"])
            self.assertEqual(current["session"], t["session"])
            self.assertEqual(current["decisions"], ["Why?", "Only local checks"])
            self.assertEqual(self.send(t)["state"], "delivered")
            self.assertEqual(current["revision"], 2)
            self.assertEqual(
                self.app.store.result_page(t["id"])["items"][0]["text"], t["result"]
            )
            self.assertNotEqual(
                t["proofs"][0]["snapshot"], current["proofs"][0]["snapshot"]
            )
            with self.assertRaises(Block):
                self.send(t, token="late-previous-dialog")

    def test_no_replay_after_unknown_delivery(self):
        with structured_gate(), verify_gate():
            t = self.start_project()
            self.send(t)
            with patch("workbench.giga.cli_turn", side_effect=OSError("lost")) as turn:
                self.app.drive(t["id"])
                self.assertEqual(turn.call_count, 1)
            self.assertEqual(self.send(t)["state"], "uncertain")
            self.app.close()
            self.app = Engine(self.root / "state", agent("analysis"))
            with self.assertRaises(Block):
                self.app.control(t["id"], "resume")
            row = self.app.store.get(t["id"])
            self.app.control(
                t["id"], "reconcile", "Checked", row["revision"], row["generation"]
            )
            self.assertEqual(self.send(t)["state"], "unconfirmed")
            with self.assertRaises(Block):
                self.app.control(t["id"], "resume")

    def test_native_message_before_or_after_grant(self):
        from tests.test_interaction import peer
        from workbench import native

        fixture(self.project)
        for scenario, allowed in (("barrier", 0), ("granted", 1)):
            self.app.argv = peer(scenario)
            key = self.app.submit(
                dict(self.base, change="add-prices", mode="agent", route="auto")
            )
            real = native.packet

            def inject(*args):
                event = real(*args)
                if event.get("request_id") == "veto":
                    self.send(
                        self.app.store.get(key),
                        "no changes",
                        "owner-message-" + scenario,
                    )
                return event

            with (
                structured_gate(),
                verify_gate(),
                patch.object(native, "packet", inject),
            ):
                self.app.drive(key)
                t = self.app.store.get(key)
                self.assertEqual(t["state"], "queued", t["reason"])
                self.assertIsNone(t["nativePending"])
                self.assertEqual(
                    sum(r["kind"] == "allow" for r in self.app.store.history(key)),
                    allowed,
                )
                self.app.drive(key)
                final = self.app.store.get(key)
                self.assertEqual(final["state"], "review", final["reason"])
                self.assertEqual(final["session"], t["session"])
                self.assertEqual(final["revision"], 2)

    def test_last_native_transition_serializes_new_message(self):
        import threading
        from tests.test_interaction import peer

        self.app.argv = peer("normal")
        fixture(self.project)
        key = self.app.submit(
            dict(self.base, change="add-prices", mode="agent", route="auto")
        )
        observed = []
        worker = []
        real = self.app.save

        def before_commit(t, kind, message):
            if t["state"] == "review" and kind == "question":
                attempted = threading.Event()

                def send():
                    free = self.app.store.mutex.acquire(blocking=False)
                    if free:
                        self.app.store.mutex.release()
                    observed.append(free)
                    attempted.set()
                    self.send(t, "Check the final result", "after-the-final-boundary")

                worker.append(threading.Thread(target=send))
                worker[0].start()
                if not attempted.wait(2):
                    raise AssertionError("Sender did not reach the barrier")
            return real(t, kind, message)

        with (
            structured_gate(),
            verify_gate(),
            patch.object(self.app, "save", side_effect=before_commit),
        ):
            self.app.drive(key)
        self.assertTrue(worker, self.app.store.get(key)["reason"])
        worker[0].join(3)
        self.assertFalse(worker[0].is_alive())
        self.assertEqual(observed, [False])
        t = self.app.store.get(key)
        self.assertEqual(t["state"], "queued", t["reason"])
        self.assertEqual(t["previousState"], "review")
        self.assertEqual(len(conversation.pending(self.app.store, t)), 1)

    def test_no_default_rotation(self):
        with structured_gate(), verify_gate():
            t = self.start_project()
            t.update(session_turns=12, state="queued")
            self.app.store.save(t)
            self.app.drive(t["id"])
            self.assertEqual(t["session"], self.app.store.get(t["id"])["session"])

    def test_window_estimated_hysteresis_and_missing_data(self):
        task = dict(
            id="a",
            route="auto",
            session="abc",
            policy="",
            revision=1,
            windowPolicy=dict(mode="auto", suggest=70, auto=80),
        )

        def measure(used, **extra):
            sample = dict(
                subtype="get_context_usage",
                modelName="v",
                totalTokens=used,
                contextWindowSize=1000,
                isEstimated=True,
            )
            return window.measure(
                task, dict(sample, **extra), sid="abc", model="v", at=100, now=100
            )

        self.assertTrue(measure(699))
        self.assertNotIn("notice", window.view(task, 100))
        self.assertTrue(measure(700))
        self.assertTrue(window.view(task, 100)["notice"])
        task["window"].pop("notice")
        for value in (699, 710, 900):
            measure(value)
            self.assertNotIn("notice", window.view(task, 100))
        measure(650)
        measure(900)
        self.assertTrue(window.view(task, 100)["notice"])
        self.assertEqual(window.view(task, 100)["status"], "estimated")
        self.assertEqual(window.view(task, 500)["status"], "stale")
        self.assertFalse(
            measure(900, breakdown=dict(freeSpace=100, autocompactBuffer=10))
        )
        self.assertNotIn("percent", window.view(task, 100))
        self.assertFalse(measure(-1))
        self.assertFalse(measure(2, modelName="delegate"))
        self.assertFalse(
            window.capabilities(
                task, dict(capabilities={"can_get_context_usage": True}), "stream-json"
            )["usage"]
        )
        self.assertFalse(
            window.capabilities(
                task,
                dict(capabilities={"can_get_context_usage": True}),
                "json",
                version="1.2.3",
            )["usage"]
        )
