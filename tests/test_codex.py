"""Common managed-client acceptance tests plus Codex App Server cases."""

import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.api_endpoint import endpoint
from tests.managed_peer import Peer
from tests.project import fixture, structured_gate, verify_gate
from workbench import conversation, planning, preferences, providers
from workbench.engine import Engine
from workbench.paths import Block
from workbench.server import details


class Outage(BaseException):
    pass


class AgentContract:
    peer_type = Peer

    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home, self.root = base / "profile", base / "project"
        self.home.mkdir()
        self.policy = self.home / "policy.json"
        self.policy.write_text('{"rotateAfter": 1}', "utf-8")
        self.change = fixture(self.root, 2)
        self.peer = self.peer_type()
        self.name = self.peer.key
        for mock in (self.peer.installed(), structured_gate(), verify_gate(),
                     patch("workbench.resources.DIRECTORY", base / "claims"),
                     patch.dict(os.environ, {"OPENAI_API_KEY": "example", "QWEN_API_KEY": "other"})):
            self.enterContext(mock)
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())
        self.job = dict(root=str(self.root), change="add-prices", mode="analysis", route="cli",
                        goal="Check the prices", split="manual")
        self.assertFalse(self.peer.calls)

    def restart(self):
        self.app.close()
        self.app = Engine(self.home)

    def connected(self):
        return self.app.providers.adapters[self.name]

    def setup_profile(self, **kw):
        report = self.connected().catalog()
        self.assertEqual([x["id"] for x in report["models"]], ["writer", "helper"])
        source = preferences.get(self.app.store)
        values = dict(connectionId=self.name, agentProfile=report["profile"],
                      models=dict(primary=dict(id="writer", effort="high"), delegate="inherit"))
        values.update(kw)
        return preferences.update(self.app.store, dict(revision=source["revision"], values=values))

    def submit(self, **kw):
        saved = preferences.get(self.app.store)
        lookup = preferences.describe(self.home, self.root)
        form = dict(self.job, connectionId=self.name, projectKey=lookup["key"],
                    settingsRevision=saved["revision"], policyVersion=lookup["policy"])
        self.task = self.app.submit({**form, **kw})
        return self.task

    def drive(self):
        self.app.drive(self.task)
        return self.get()

    def get(self):
        return self.app.store.get(self.task)

    def level(self):
        return self.app.store.db.execute("PRAGMA user_version").fetchone()[0]

    def test_explicit_profile_no_background_or_legacy_transfer(self):
        old = self.app.submit(self.job)
        self.assertFalse(self.peer.calls)
        self.setup_profile()
        self.assertFalse(self.peer.sent)
        self.assertEqual(self.level(), self.peer.level)
        self.assertEqual(self.app.store.get(old)["connection"]["id"], "gigacode")
        self.assertEqual(self.app.store.get(self.app.submit(self.job))["connection"]["id"], "gigacode")
        with self.assertRaises(Block):
            self.app.submit(dict(self.job, connectionId=self.name))
        for change in (dict(connectionId=None), dict(projectKey="other"), dict(route="auto"),
                       dict(agentProfile={}), dict(route="acp"), dict(settingsRevision=0)):
            with self.subTest(change=change), self.assertRaises(Block):
                self.submit(**change)
        self.restart()
        self.submit()
        preferences.update(self.app.store, dict(revision=1, values=dict(
            connectionId="gigacode", agentProfile=None, models=dict(primary={}, delegate="inherit")
        )))
        t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["connection"]["id"], self.name)
        self.assertEqual(t["appliedModels"]["primary"]["id"], "writer")
        self.assertEqual(self.level(), self.peer.level)
        view = json.dumps(details(self.app, self.task))
        for excluded in ("private thought", "never export this", "test-user", "discard this"):
            self.assertNotIn(excluded, view)
        self.assertTrue(all(c.closed.is_set() for c in self.peer.pipes))

    def test_one_task_override_and_old_form(self):
        one = self.connected().catalog()
        self.submit(agentProfile=one["profile"], models=dict(primary={}), reviewer=dict(enabled=False))
        self.assertEqual(preferences.get(self.app.store)["connectionId"], "gigacode")
        self.assertEqual(self.level(), self.peer.level)
        self.assertEqual(self.drive()["state"], "review")
        self.setup_profile()
        info = preferences.describe(self.home, self.root)
        with self.assertRaises(Block):
            self.app.submit(dict(self.job, settingsRevision=1, projectKey=info["key"],
                                 policyVersion=info["policy"]))

    def test_policy_and_client_replacement(self):
        self.setup_profile()
        for rule in (dict(strict=True), dict(disabled=[self.name]), dict(disabled=["steps"]),
                     dict(agentAllowed={}), dict(allowedRoots=[str(self.root)])):
            self.policy.write_text(json.dumps(rule), "utf-8")
            with self.assertRaises(Block):
                self.submit()
        self.policy.write_text(json.dumps(dict(agentAllowed={str(self.root): [self.name]})), "utf-8")
        self.submit()
        with patch.object(providers, "executable", return_value=str(self.root / "fees.py")):
            self.assertEqual(self.drive()["state"], "blocked")
        self.assertFalse(self.peer.sent)

    def test_missing_login_only_queues_this_connection(self):
        self.setup_profile()
        self.submit()
        self.peer.mode = "login"
        task = self.drive()
        self.assertEqual(task["state"], "queued", task["reason"])
        self.assertTrue(self.connected().auth.pending)
        self.assertFalse(self.app.login)
        self.assertFalse(self.peer.sent)
        self.restart()
        self.assertTrue(self.app.providers.waiting(self.get()))
        self.peer.mode = ""
        self.app.signed_in(self.name)
        self.assertEqual(self.drive()["state"], "review")

    def test_reject_before_prompt(self):
        self.setup_profile()
        for failure in ("unsafe", "account", "endpoint", "model", "effort", "network", "mcp"):
            with self.subTest(failure=failure):
                self.peer.mode = failure
                self.submit()
                t = self.drive()
                self.assertEqual(t["state"], "blocked", t["reason"])
                self.assertFalse(self.peer.sent)
        self.peer.mode = ""
        self.submit(models=dict(primary=dict(id="unknown-model")))
        self.assertEqual(self.drive()["state"], "blocked")
        self.submit(models=dict(primary=dict(id="writer", effort="minimal")))
        self.assertEqual(self.drive()["state"], "blocked")
        self.assertFalse(self.peer.sent)

    def test_unknown_turn_never_replayed_or_applied(self):
        self.setup_profile()
        for failure in ("tool", "request", "wrongThread", "wrongTurn", "duplicate", "failed", "lost"):
            with self.subTest(failure=failure):
                self.peer.mode = failure
                # Unknown effects deliberately retain the affected project's lease.
                self.root = self.home.parent / failure
                fixture(self.root)
                self.job.update(root=str(self.root))
                self.submit()
                before = len(self.peer.sent)
                t = self.drive()
                self.assertEqual(t["state"], "blocked", t["reason"])
                self.assertTrue(t.get("turnUnknown"), t["reason"])
                self.assertEqual(len(self.peer.sent), before + 1)
                self.assertFalse(t["result"] or t["modified"] or t["proofs"])
                self.assertTrue(self.peer.pipes[-1].closed.is_set())

    def ask(self):
        self.peer.actions = [dict(op="ask", text="What amount?")]
        self.submit()
        t = self.drive()
        self.assertTrue(t["question"], t["reason"])
        self.restart()
        self.app.control(self.task, "answer", [{"text": "Two"}], t["revision"], t["question"]["id"])
        return t["session"]

    def test_question_same_id_and_collision(self):
        self.setup_profile()
        sid = self.ask()
        final = self.drive()
        self.assertEqual(final["session"], sid)
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(self.peer.sent[-1][0], sid)
        self.assertIn("Two", self.peer.sent[-1][1])
        before = len(self.peer.sent)
        self.peer.forced = sid
        self.submit()
        self.assertEqual(self.drive()["state"], "blocked")
        self.assertEqual(len(self.peer.sent), before)

    def test_resume_changed_recipient_or_wrong_id(self):
        self.setup_profile()
        for failure in ("different", "account", "endpoint"):
            self.peer.mode = ""
            self.ask()
            before = len(self.peer.sent)
            self.peer.mode = failure
            self.assertEqual(self.drive()["state"], "blocked")
            self.assertEqual(len(self.peer.sent), before)

    def test_crash_after_second_send(self):
        self.setup_profile()
        sid = self.ask()

        def crash(_):
            if len(self.peer.sent) == 2:
                raise Outage()

        self.peer.on_read = crash
        with self.assertRaises(Outage):
            self.drive()
        self.restart()
        task = self.get()
        self.assertEqual(task["state"], "blocked")
        self.assertTrue(task.get("turnUnknown"))
        self.assertEqual([key for key, _ in self.peer.sent], [sid, sid])

    def test_cancellation_rejects_late_answer(self):
        self.setup_profile()
        self.submit()

        def cancel(_):
            if self.peer.sent:
                self.peer.on_read = None
                self.app.control(self.task, "cancel")

        self.peer.on_read = cancel
        t = self.drive()
        self.assertEqual(t["state"], "cancelled")
        self.assertFalse(t["proofs"])
        self.assertFalse(t["result"])
        self.assertEqual(len(self.peer.sent), 1)
        self.assertTrue(self.peer.pipes[-1].closed.is_set())

    def test_review_isolated_same_slot(self):
        self.setup_profile(reviewer=dict(enabled=True, model=dict(id="helper")))
        self.peer.actions = [dict(op="replace", path="fees.py", old="int(x)", new="round(x)"),
                             dict(op="finish", text="private author note"),
                             dict(decision="accept", findings=[])]
        self.submit(mode="code", write=["fees.py"])
        ready = self.drive()
        self.assertEqual(ready["state"], "queued", ready["reason"])
        result = self.drive()
        self.assertEqual(result["state"], "review", result["reason"])
        self.assertEqual(result["reviewStep"]["state"], "accepted")
        self.assertEqual(result["appliedModels"]["reviewer"]["id"], "helper")
        self.assertEqual(self.app.limits()[0], 1)
        self.assertNotEqual(result["session"], self.peer.sent[-1][0])
        self.assertNotIn("private author note", self.peer.sent[-1][1])
        self.assertIn("round(x)", self.peer.sent[-1][1])

    def test_delegate_and_return_to_author(self):
        self.setup_profile(answerBy="agent", models=dict(primary={}, delegate=dict(id="helper")))
        self.peer.actions = [dict(op="ask", text="What amount?"),
                             dict(answers=[{"text": "Two"}], reason="The example rounds up.")]
        self.submit()
        question = self.drive()
        self.assertEqual(question["state"], "queued", question["reason"])
        t = self.drive()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["appliedModels"]["delegate"]["id"], "helper")
        self.assertIn("Two", t["decisions"][-1])
        self.assertNotEqual(self.peer.sent[1][0], question["session"])
        self.assertEqual(self.peer.sent[2][0], question["session"])

    def test_occupied_delegate_id_preserves_question(self):
        self.setup_profile(answerBy="agent")
        self.peer.actions = [dict(op="ask", text="What amount?")]
        self.submit()
        t = self.drive()
        self.peer.forced = t["session"]
        blocked = self.drive()
        self.assertEqual(blocked["state"], "blocked")
        self.assertTrue(blocked["question"])
        self.assertEqual(len(self.peer.sent), 1)

    def test_child_session_and_api_return(self):
        self.setup_profile()
        self.submit(split="auto")
        initial = self.drive()
        self.assertTrue(initial.get("focus"), initial["reason"])
        first = self.drive()
        self.assertEqual(first["state"], "review", first["reason"])
        self.assertEqual(planning.current(first)["packageAttempts"][0]["phase"], "delivered")
        api = self.app.api_steps.handle
        with endpoint() as server:
            row = api("api-save", dict(name="Reader", model="writer", base=server.base,
                                      protocol="chat", roots=[str(self.root)], auth="none"))
            preview = api("api-preview", dict(
                id=self.task, profile=row["id"], profileRevision=row["revision"],
                revision=first["revision"], generation=first["generation"], node=first["focus"],
                instruction="Read a price", fragment="A small test",
            ))
            payload = dict(step=preview["step"], confirmed=True)
            self.assertTrue(api("api-send", payload)["returnable"])
            api("api-return", payload)
            again = self.drive()
            self.assertEqual(again["state"], "review", again["reason"])
            self.assertEqual((again["focus"], again["session"]), (first["focus"], first["session"]))
            self.assertEqual(api("api-return", payload)["delivery"], "delivered")
            self.assertIn("apiMaterial", self.peer.sent[-1][1])
        self.assertEqual(self.level(), self.peer.level)


class CodexTask(AgentContract, unittest.TestCase):
    def test_repeated_cursor_rejected(self):
        self.peer.mode = "loop"
        with self.assertRaises(Block):
            self.connected().catalog()
        self.assertFalse(self.peer.sent)

    def test_usage_estimate_and_no_replay_as_result(self):
        self.setup_profile()
        self.submit()
        first = self.drive()
        conversation.enqueue(self.app, dict(
            id=self.task, revision=first["revision"], token=uuid.uuid4().hex, text="Confirm"
        ))
        self.peer.actions = [dict(op="finish", text="Second answer")]
        again = self.drive()
        self.assertEqual(again["session"], first["session"])
        self.assertEqual(again["window"]["status"], "estimated")
        self.assertEqual(again["result"], "Second answer")
        self.assertFalse(again["capabilities"]["primary"]["compress"])
