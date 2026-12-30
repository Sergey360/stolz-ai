"""Fault injection at transport, write, verification and restart boundaries."""

import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

from tests import test_candidate_review as reviewed
from tests.fixture import Workspace
from tests.test_runtime import agent
from workbench import conversation, giga, operations, providers, turns
from workbench.engine import Engine
from workbench.paths import Block, digest
from workbench.runner import LostReply
from workbench.server import details


class Outage(BaseException):
    """Simulate abrupt loss without running the ordinary failure handler."""


class Author(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("normal"))
        self.addCleanup(lambda: self.app.close())
        self.request.update(route="cli", note="")

    def create(self, **kw):
        self.key = self.app.submit({**self.request, **kw})
        return self.key

    def get(self):
        return self.app.store.get(self.key)

    def restart(self):
        self.app.close()
        self.app = Engine(self.home, agent("normal"))

    def drive(self):
        self.app.drive(self.key)
        return self.get()

    def test_slow_first_call_never_guesses_an_id(self):
        (self.home / "policy.json").write_text(json.dumps(dict(turnSeconds=2)))
        self.app.argv = agent("slow")
        self.create()
        self.assertIsNone(details(self.app, self.key)["turn"])
        t = self.drive()
        self.assertEqual((t["state"], t["restarts"], t["steps"]), ("blocked", 0, 1))
        self.assertEqual(t["turn"]["phase"], "unknown")
        self.assertIsNone(t["session"])
        events = self.app.store.history(self.key)
        self.assertEqual(sum(r["kind"] == "waiting" for r in events), 1)
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 4)
        self.restart()
        self.assertTrue(details(self.app, self.key)["uncertain"])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.app.control(self.key, "reconcile", "No effects",
                         revision=t["revision"], expected=t["generation"])
        self.assertTrue(self.get()["needsDirection"])

    def test_confirmed_shutdown_during_cli_never_replays_turn(self):
        from tests.test_service_control import stop

        self.app.argv = agent("slow")
        self.create()
        self.app.start()
        until = time.monotonic() + 10
        while (self.get().get("turn") or {}).get("phase") != "sending":
            self.assertLess(time.monotonic(), until, self.get()["state"])
            time.sleep(0.03)
        self.assertEqual(stop(self.app)["counts"]["running"], 1)
        self.restart()
        saved = self.get()
        self.assertEqual(saved["state"], "blocked")
        self.assertTrue(details(self.app, self.key)["uncertain"])
        self.assertEqual(saved["restarts"], 0)
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")

    def test_deadline_is_monotonic_and_reported_once(self):
        self.create()
        t = self.get()
        t.update(state="running")
        turns.start(t, dict(turnSeconds=8))
        self.app.store.save(t)
        check = turns.monitor(self.app, t, lambda: None)
        with patch.object(time, "monotonic", side_effect=[100, 105, 106]):
            check()
            check()
            self.assertFalse(t["turn"]["slow"])
            check()
            check()
        public = details(self.app, self.key)["turn"]
        self.assertTrue(public["slow"])
        self.assertFalse({"binding", "generation", "session", "goal"} & public.keys())
        self.assertEqual(public["limit"], 8)
        self.assertEqual(sum(r["kind"] == "waiting"
                             for r in self.app.store.history(self.key)), 1)

    def test_ambiguous_exit_does_not_replace_the_session(self):
        self.app.argv = agent("ambiguous")
        self.create()
        t = self.drive()
        self.assertEqual((t["state"], t["restarts"]), ("blocked", 0))
        self.assertEqual(t["used_sessions"], [digest(t["session"])])

    def test_preflight_retry_has_no_continuation_payload(self):
        self.create()
        ask = providers.Dialog.ask
        requests = []

        def intercept(dialog, prompt, send):
            requests.append(prompt)
            if len(requests) == 1:
                raise LostReply("handshake expired")
            return ask(dialog, prompt, send)

        with patch.object(providers.Dialog, "ask", intercept):
            t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["restarts"], 1)
        self.assertFalse(any('"continuation"' in s for s in requests))
        self.assertEqual(len(t["used_sessions"]), 1)

    def test_durable_final_reply_only_verifies_after_restart(self):
        self.create()
        with patch.object(turns, "start_check", side_effect=Outage), self.assertRaises(Outage):
            self.drive()
        saved = self.get()
        self.assertEqual(saved["pendingCheck"]["op"], "finish")
        self.assertTrue(details(self.app, self.key)["turn"]["checkOnly"])
        self.assertNotIn("pendingCheck", details(self.app, self.key))
        self.restart()
        with patch.object(giga, "cli_turn", side_effect=AssertionError):
            t = self.drive()
        self.assertEqual((t["state"], t["steps"]), ("review", saved["steps"]))
        self.assertEqual(t["turn"]["last"]["kind"], "check")
        self.assertNotIn("pendingCheck", t)
        self.assertEqual(t["result"], "verified")

    def test_delivery_and_pending_check_commit_together(self):
        self.create()
        old = self.drive()
        row = conversation.enqueue(self.app, dict(
            id=self.key, revision=old["revision"], token="received-1234567", text="Confirm"))
        with patch.object(self.app, "action", side_effect=Outage), self.assertRaises(Outage):
            self.drive()
        self.assertEqual(conversation.find(self.app.store, row["token"])["state"], "delivered")
        self.assertEqual(self.get()["pendingCheck"]["text"], "verified")
        self.restart()
        with patch.object(giga, "cli_turn", side_effect=AssertionError):
            t = self.drive()
        self.assertEqual((t["state"], t["session"]), ("review", old["session"]))

    def test_pause_between_receipt_and_check_does_not_repeat_the_request(self):
        self.create()

        def pause(app, task):
            app.control(self.key, "pause")
            app.guard(task)

        with patch.object(turns, "start_check", pause):
            ready = self.drive()
        self.assertEqual(ready["state"], "paused")
        self.restart()
        self.app.control(self.key, "resume")
        with patch.object(giga, "cli_turn", side_effect=AssertionError):
            t = self.drive()
        self.assertEqual((t["session"], t["steps"]), (ready["session"], ready["steps"]))
        self.assertEqual(t["state"], "review", t["reason"])

    def test_decision_withdrawn_before_check_retires_reply(self):
        self.create()
        old = self.drive()
        conversation.enqueue(self.app, dict(
            id=self.key, revision=old["revision"], token="retired-1234567", text="Confirm"))
        def pause(*args):
            self.app.control(self.key, "pause")
            self.app.guard(args[0])

        with patch.object(self.app, "action", pause):
            t = self.drive()
        self.assertTrue(t["pendingCheck"])
        conversation.withdraw_decision(self.app, dict(
            id=self.key, revision=t["revision"], generation=t["generation"],
            index=0, decision="Confirm", reason="Reconsider"))
        self.assertNotIn("pendingCheck", self.get())
        self.assertGreater(self.get()["revision"], t["revision"])

    def test_saved_verification_rejects_an_external_edit(self):
        self.create()
        with patch.object(turns, "start_check", side_effect=Outage), self.assertRaises(Outage):
            self.drive()
        (self.root / "fees.py").write_text("other = 1")
        self.restart()
        with patch.object(giga, "cli_turn", side_effect=AssertionError):
            t = self.drive()
        self.assertEqual(t["state"], "blocked")
        self.assertFalse(t["proofs"])

    def test_external_check_interruption_requires_reconciliation(self):
        rule = dict(argv=[sys.executable, "-IB", "-c", "pass"],
                    sha256=digest(Path(sys.executable).read_bytes()))
        (self.home / "policy.json").write_text(json.dumps(dict(checks=dict(proof=rule))))
        self.create(check="proof")
        with patch.object(operations, "run", side_effect=Outage), self.assertRaises(Outage):
            self.drive()
        self.restart()
        t = self.get()
        self.assertTrue(t["checkRunning"])
        self.assertEqual(t["state"], "blocked")
        self.assertTrue(details(self.app, self.key)["uncertain"])
        for action in ("resume", "accept", "refresh"):
            with self.assertRaises(Block):
                self.app.control(self.key, action)
        self.assertFalse(t["proofs"])

    def test_crash_after_write_observes_single_receipt(self):
        self.create()
        with patch("workbench.engine.recover", side_effect=Outage), self.assertRaises(Outage):
            self.drive()
        self.assertTrue(self.get()["inflight"])
        self.restart()
        with patch.object(operations.Mutation, "apply", side_effect=AssertionError):
            t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertFalse(t["inflight"])
        self.assertEqual(t["steps"], 2)

    def test_newer_generation_vetoes_late_reply(self):
        self.create()
        original = giga.cli_turn

        def late(*args, **kw):
            result = original(*args, **kw)
            self.app.control(self.key, "pause")
            return result

        with patch.object(giga, "cli_turn", late):
            self.assertEqual(self.drive()["state"], "paused")
        self.restart()
        self.assertEqual(self.get()["state"], "paused")
        self.assertFalse(self.get()["modified"])
        self.app.control(self.key, "cancel")
        self.restart()
        self.assertEqual(self.get()["state"], "cancelled")

    def test_message_preempts_recovery_after_write(self):
        self.create()
        original = giga.cli_turn

        def late(*args, **kw):
            if args[5]:
                conversation.enqueue(self.app, dict(id=self.key, revision=self.get()["revision"],
                                                     token="msg-123456789", text="New direction"))
                raise LostReply("late")
            return original(*args, **kw)

        with patch.object(giga, "cli_turn", late):
            t = self.drive()
        self.assertEqual((t["state"], t["restarts"]), ("queued", 0))
        self.assertNotIn("resumeTurn", t)
        t = self.drive()
        self.assertIn("New direction", t["decisions"])

    def test_no_retry_after_permission_change(self):
        self.create()
        original = giga.cli_turn

        def revoked(*args, **kw):
            if args[5]:
                (self.home / "policy.json").write_text(json.dumps(dict(maxSteps=4)))
                raise LostReply("late")
            return original(*args, **kw)

        with patch.object(giga, "cli_turn", revoked):
            t = self.drive()
        self.assertEqual((t["state"], t["restarts"]), ("blocked", 0))


class Repair(reviewed.RunCase):
    def prepare(self):
        self.start()
        return self.step("returned")["session"]

    def test_one_new_request_after_feedback_in_original_session(self):
        author = self.prepare()
        original = giga.cli_turn
        attempts = []

        def interrupt(*args, **kw):
            data = json.loads(args[2].rsplit("\n", 1)[1])
            attempts.append((args[5], data))
            if len(attempts) == 1:
                raise LostReply("timed out")
            return original(*args, **kw)

        with patch.object(giga, "cli_turn", interrupt):
            self.step("ready")
        self.assertEqual({sid for sid, _ in attempts}, {author})
        self.assertEqual(sum("continuation" in v for _, v in attempts), 1)
        self.assertTrue(all(v["reviewFeedback"] for _, v in attempts))
        self.assertEqual(attempts[1][1]["continuation"]["confirmedChanges"], ["fees.py"])
        t = self.step("accepted")
        self.assertEqual((t["state"], t["restarts"]), ("review", 1))
        self.assertEqual(sum(r["role"] == "review" for r in self.calls()), 2)
        self.assertIn("round(x)", operations.fetch(t, "fees.py"))

    def test_second_timeout_even_with_new_wording_is_terminal(self):
        author = self.prepare()
        with patch.object(giga, "cli_turn", side_effect=[LostReply("A"), LostReply("B")]) as call:
            t = self.step("returned")
        self.assertEqual(call.call_count, 2)
        self.assertTrue(t["turnUnknown"])
        self.assertEqual((t["session"], t["state"], t["restarts"]), (author, "blocked", 1))

    def test_restart_after_handoff_cannot_renew_the_followup(self):
        self.prepare()
        with patch.object(giga, "cli_turn", side_effect=[LostReply("first"), Outage]), self.assertRaises(Outage):
            self.app.drive(self.key)
        self.restart()
        t = self.get()
        self.assertEqual((t["state"], t["restarts"]), ("blocked", 1))
        self.assertTrue(t["turnUnknown"])
        self.assertTrue(t["turn"]["followup"])

    def test_previous_receipt_cannot_be_used_as_new_progress(self):
        sid = self.prepare()
        outcomes = [LostReply("first"), (sid, '{"op":"list","prefix":""}'), LostReply("second")]
        with patch.object(giga, "cli_turn", side_effect=outcomes) as call:
            t = self.step("returned")
        self.assertEqual(call.call_count, 3)
        self.assertEqual((t["state"], t["restarts"]), ("blocked", 1))
        self.assertTrue(t["turnUnknown"])

    def test_restart_before_continuation_keeps_the_charge(self):
        author = self.prepare()
        original = providers.Dialog.ask

        def interrupt(dialog, message, send):
            if dialog.t.get("resumeTurn"):
                raise Outage()
            return original(dialog, message, send)

        with patch.object(giga, "cli_turn", side_effect=LostReply("first")), \
                patch.object(providers.Dialog, "ask", interrupt), self.assertRaises(Outage):
            self.app.drive(self.key)
        self.restart()
        t = self.step("ready")
        self.assertEqual((t["session"], t["restarts"]), (author, 1))

    def test_restart_from_first_timeout_charges_once(self):
        author = self.prepare()
        with patch.object(giga, "cli_turn", side_effect=Outage), self.assertRaises(Outage):
            self.app.drive(self.key)
        self.restart()
        t = self.step("ready")
        self.assertEqual((t["session"], t["restarts"]), (author, 1))

    def test_pause_does_not_replay_a_transmitted_continuation(self):
        author = self.prepare()
        def pending(*args, **kw):
            if '"continuation"' not in args[2]:
                raise LostReply("first")
            self.app.control(self.key, "pause")
            args[3]()

        with patch.object(giga, "cli_turn", pending):
            t = self.step("returned")
        self.restart()
        self.assertEqual((t["session"], t["restarts"], t["state"]), (author, 1, "paused"))
        self.assertTrue(details(self.app, self.key)["uncertain"])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")

    def test_retry_check_crash_does_not_start_author(self):
        rule = dict(argv=[sys.executable, "-I", "-c", "print('OK')"],
                    sha256=digest(Path(sys.executable).read_bytes()))
        (self.home / "policy.json").write_text(json.dumps(dict(checks=dict(proof=rule))))
        self.start("accept", check="proof")
        self.step("accepted")
        self.edit("retryCheck")
        with patch.object(operations, "run", side_effect=Outage), self.assertRaises(Outage):
            self.app.drive(self.key)
        self.restart()
        t = self.get()
        self.assertEqual(t["state"], "blocked")
        self.assertTrue(t["checkRunning"])
        self.assertEqual(t["pendingCheck"]["op"], "retry")
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")

    def test_foreign_token_cannot_resume(self):
        self.prepare()
        with patch.object(giga, "cli_turn", side_effect=Outage), self.assertRaises(Outage):
            self.app.drive(self.key)
        self.restart()
        queued = self.get()
        queued["session"] = "alien-identity"
        self.app.store.save(queued)
        with patch.object(giga, "cli_turn", side_effect=AssertionError) as call:
            t = self.step("returned")
        self.assertEqual(t["state"], "blocked")
        self.assertFalse(call.called)
