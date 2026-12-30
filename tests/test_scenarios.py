"""PLN01–PLN06. Synthetic instructions, local peers and durable checkpoints."""

import json
import time
import uuid
from unittest.mock import patch

from tests.api_endpoint import completion
from tests.managed_peer import Peer
from tests.test_api_steps import Case
from tests.test_candidate_review import ReviewCase
from tests.test_runtime import agent
from workbench import giga, scenarios
from workbench.paths import Block


def step(ident, mode, *needs, **changes):
    return dict(id=ident, name=ident, mode=mode, needs=list(needs),
                instruction="Count the rows") | changes


class AuthorReadiness(ReviewCase):
    def test_analysis_cannot_loop_before_reading_or_use_unaccepted_answer(self):
        self.app.argv = agent("normal")
        self.key = self.app.submit(dict(self.job, mode="analysis", write=[]))
        self.app.drive(self.key)
        task = self.get()
        self.assertEqual(task["state"], "blocked", task["reason"])
        self.assertEqual(task["steps"], 3)
        self.assertFalse(task["result"])
        self.assertFalse(task["proofs"])

    def test_analysis_missing_required_excerpt_also_stops(self):
        self.app.argv = agent("analysis")
        self.key = self.app.submit(dict(self.job, mode="analysis", write=[], required=["other"]))
        self.app.drive(self.key)
        task = self.get()
        self.assertEqual(task["state"], "blocked", task["reason"])
        self.assertEqual(task["steps"], 4)
        self.assertFalse(task["proofs"])


class Flow(Case):
    def setUp(self):
        super().setUp()
        row = self.save(standalone=True, auth="none", credential="")
        self.member = dict(connection="api", profile=row["id"], profileRevision=1,
                           model=dict(id="example-model"))

    def call(self, method, **data):
        return scenarios.handle(self.app, "studio-" + method, data)

    def form(self, *steps, attach=False, **changes):
        t = self.task()
        return dict(plan=dict(format=1, name="Test", inputs=[dict(id="p", name="Brief")], steps=list(steps)),
                    values={"p": "Selected sample"}, limit=6,
                    bindings=dict(name="Team", members={r["id"]: self.member for r in steps if r["mode"] == "api"}),
                    target=dict(id=self.id, node="", generation=t["generation"], revision=t["revision"]) if attach else None
                    ) | changes

    def begin(self, data):
        out = self.call("preview", **data)
        self.assertFalse(out["issues"], out["issues"])
        self.req = dict(data, request=uuid.uuid4().hex, confirmed=True, seal=out["seal"])
        self.rid = self.req["request"]
        return self.call("start", **self.req)

    def run_view(self, state=None):
        value = self.call("run", id=self.rid)
        if state is not None:
            self.assertEqual(value["state"], state, value["reason"])
        return value

    def action(self, name, **data):
        return self.call("control", **(dict(id=self.rid, rev=self.run_view()["rev"], action=name) | data))

    def tick(self, expected=None, *, wait=True):
        threads = []
        with self.app.store.mutex:
            scenarios.dispatch(self.app, threads)
        if wait:
            for t in threads:
                t.join(8)
                self.assertFalse(t.is_alive())
        return self.run_view(expected)

    def value(self, name):
        return self.call("value", id=self.rid, ref=self.run_view()["selected"][name])["text"]


class Scenarios(Flow):
    def test_api_then_author_same_session_one_selected_input_no_child(self):
        original = self.task()
        self.begin(self.form(step("a", "api", "p"), step("b", "author", "a"), attach=True))
        self.srv.response = completion("Sample result")
        self.tick("ready")
        self.assertNotIn(str(self.root), str(self.srv.calls))
        self.assertNotIn(original["goal"], str(self.srv.calls))
        self.assertNotIn(original["session"], str(self.srv.calls))
        self.assertIn("Selected sample", str(self.srv.calls))
        self.tick("author")
        self.restart()
        seen = []
        original_turn = giga.cli_turn

        def handle(*args, **kw):
            seen.append(str(args) + str(kw))
            return original_turn(*args, **kw)

        with patch.object(giga, "cli_turn", handle):
            self.app.drive(self.id)
        self.assertIn("Sample result", str(seen))
        self.assertNotIn("Selected sample", str(seen))
        self.assertEqual(self.task()["session"], original["session"])
        self.assertEqual(self.task()["decisions"], original["decisions"])
        self.assertEqual(self.task().get("plan"), original.get("plan"))
        result = self.tick("approval")
        self.assertEqual(result["calls"], 2)
        self.assertEqual(self.action("approve")["state"], "done")
        self.assertEqual(len(self.srv.calls), 1)

    def test_independent_return_keeps_unapproved_author_result_private(self):
        data = self.form(step("a", "manual", "p"), step("b", "author", "p"),
                         step("c", "api", "b"), attach=True)
        self.begin(data)
        self.action("provide", value="earlier")
        self.tick("author")
        self.app.drive(self.id)
        first = self.tick("approval")
        self.assertEqual(first["pendingApproval"], {"b": first["selected"]["b"]})
        self.action("return", step="a", note="update only the first one")
        self.restart()
        self.action("resume")
        self.action("provide", value="revised")
        self.assertEqual(self.tick("approval")["step"], "b")
        self.assertFalse(self.srv.calls)
        self.action("approve")
        self.tick("done")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertNotIn("revised", str(self.srv.calls))

    def test_user_change_can_invalidate_prepared_author_call(self):
        self.begin(self.form(step("a", "api", "p"), step("b", "author", "a"), attach=True))
        self.tick("ready")
        self.tick("author")
        self.api("drop", profile=self.profile["id"], revision=1)
        with patch.object(giga, "cli_turn", side_effect=AssertionError) as call:
            self.app.drive(self.id)
        call.assert_not_called()
        self.assertNotEqual(self.task()["state"], "done")
        self.assertFalse(self.run_view()["selected"].get("b"))

    def test_history_has_no_inputs_keys_or_private_identifiers(self):
        data = self.form(step("model", "api", "p", name="private", instruction="private request"),
                         step("join", "tool", "model", "p", tool="outline"), attach=True)
        self.begin(data)
        self.tick("ready")
        self.tick("done")
        draft = self.call("history", **data["target"])
        body = json.dumps(draft)
        for private in (self.task()["session"], self.task()["goal"], self.credential,
                        "Selected sample", "Check the second line.", self.id, self.profile["id"]):
            self.assertNotIn(private, body)
        self.assertNotIn("private", body)
        self.assertEqual([x["mode"] for x in draft["steps"]], ["api", "tool"])
        self.assertEqual(draft["steps"][1]["needs"], ["s1", "p1"])
        self.assertEqual(draft["steps"][1]["tool"], "outline")
        with self.assertRaises(Block):
            self.call("save", kind="plan", value=dict(draft, values=data["values"]))
        with self.assertRaises(Block):
            self.call("save", kind="plan", value=dict(draft, name="Bearer " + self.credential))

    def test_no_idle_shutdown_between_detached_steps(self):
        self.app.control(self.id, "cancel")
        self.app.idle()
        self.begin(self.form(step("a", "manual", "p"), step("b", "tool", "p", "a")))
        for state in ("waiting", "ready"):
            self.run_view(state)
            self.assertFalse(self.app.active)
            with self.assertRaises(Block):
                self.app.shutdown_idle()
            self.assertFalse(self.app.closing)
            if state == "waiting":
                self.action("provide", value="Input line")
        self.tick("done")
        self.app.idle()

    def test_detached_manual_and_tool_preserve_pause_versions_and_retry(self):
        data = self.form(step("a", "manual", "p"), step("b", "tool", "p", "a", next="ask"))
        self.begin(data)
        self.run_view("waiting")
        self.action("provide", value="Input line")
        self.action("pause")
        self.restart()
        self.tick("paused")
        self.action("resume")
        result = self.tick("approval")
        self.assertEqual(result["calls"], 0)
        self.assertEqual(self.value("b"), "Selected sample\n\nInput line")
        self.action("return", step="a", note="Change the line")
        self.action("resume")
        self.action("provide", value="New input")
        self.tick("approval")
        done = self.action("approve")
        self.assertEqual(self.value("b"), "Selected sample\n\nNew input")
        self.assertEqual(done["materials"][done["selected"]["a"]]["version"], 2)
        with self.assertRaises(Block):
            self.action("return", step="a", note="Change the line")
        self.assertFalse(self.srv.calls)

    def test_library_preserves_unfinished_draft_but_refuses_broken_links(self):
        data = self.form(step("a", "api", "b"), step("b", "api", "a", "missing"),
                         step("c", "manual", enabled=False), step("d", "manual", "c"))
        first = self.call("save", kind="plan", value=data["plan"])
        self.restart()
        self.assertEqual(self.call("open", **first), first)
        result = self.call("preview", **data)
        self.assertEqual({x["code"] for x in result["issues"]}, {"order", "missing", "disabled"})
        self.assertFalse(self.srv.calls)
        edited = dict(first, value=dict(first["value"], name="Repaired"))
        self.assertEqual(self.call("save", **edited)["revision"], 2)
        with self.assertRaises(Block):
            self.call("save", **edited)

    def test_run_pins_library_and_binding_revisions_and_rejects_replayed_mutation(self):
        data = self.form(step("a", "api", "p"))
        for k in ("plan", "bindings"):
            record = self.call("save", kind=k, value=data[k])
            data[k + "Ref"] = dict(id=record["id"], revision=record["revision"])
        original = self.begin(data)
        self.assertEqual(self.call("start", **self.req), original)
        with self.assertRaises(Block):
            self.call("start", **dict(self.req, values=dict(p="different")))
        self.call("save", kind="plan", value=dict(data["plan"], name="Else"), **data["planRef"])
        self.call("save", kind="bindings", value=dict(name="Other", members={}), **data["bindingsRef"])
        self.assertEqual(self.tick("done")["plan"]["name"], "Test")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertEqual(self.run_view()["bindings"]["name"], "Team")
        with self.assertRaises(Block):
            self.action("pause", rev=original["rev"])

    def test_preflight_invalid_model_effort_or_recipient_grant(self):
        data = self.form(step("a", "api", "p"))
        self.member["model"]["effort"] = "missing"
        self.assertTrue(self.call("preview", **data)["issues"])
        self.member["model"].pop("effort")
        self.member["model"]["id"] = "example-model"
        data = self.form(step("a", "api", "p"), step("b", "api", "a"), limit=1)
        self.assertEqual(self.call("preview", **data)["issues"][0]["code"], "budget")
        old = self.form(step("a", "api", "p"))
        plan = self.call("preview", **old)
        self.api("drop", profile=self.profile["id"], revision=1)
        with self.assertRaises(Block):
            self.call("start", **old, seal=plan["seal"], request=uuid.uuid4().hex, confirmed=True)
        self.assertFalse(self.srv.calls)

    def test_reassign_for_instance_only_and_disable_after_preflight(self):
        data = self.form(step("a", "api", "p"))
        self.begin(data)
        profile = self.save(self.profile, standalone=False, auth="none")
        self.tick("blocked")
        self.assertFalse(self.srv.calls)
        with self.assertRaises(Block):
            self.action("choice", member=dict(self.member, profileRevision=2))
        self.save(profile, standalone=True, auth="none")
        new = dict(self.member, profileRevision=3)
        choice = self.action("choice", member=new)
        self.action("reassign", member=new, confirmed=True, seal=choice["seal"])
        self.action("resume")
        self.assertEqual(self.tick("done")["bindings"]["members"]["a"]["profileRevision"], 3)
        self.assertEqual(data["bindings"]["members"]["a"]["profileRevision"], 1)

    def test_after_disconnect_no_implicit_repeat_and_resume_before_send(self):
        self.srv.disappear = True
        self.begin(self.form(step("a", "api", "p")))
        unknown = self.tick("unknown")
        self.restart()
        self.tick("unknown")
        self.assertEqual(self.call("start", **self.req), unknown)
        self.assertEqual(len(self.srv.calls), 1)
        with self.assertRaises(Block):
            self.action("resume")
        self.action("resolve", confirmed=True, note="Checked remote status", value="Recovered output")
        self.assertEqual(self.value("a"), "Recovered output")
        self.assertEqual(self.action("approve")["state"], "done")
        self.srv.disappear = False
        self.begin(self.form(step("b", "api", "p")))
        with patch("workbench.scenarios.execute", return_value=None):
            self.tick("intent")
        self.restart()
        self.tick("done")
        self.assertEqual(len(self.srv.calls), 2)

    def test_same_root_remains_serial_across_windows_and_free_slots(self):
        self.app.configure(2)
        self.srv.delay = True
        data = self.form(step("a", "api", "p"), step("b", "api", "p"), attach=True)
        self.begin(data)
        self.tick(wait=False)
        self.assertTrue(self.srv.entered.wait(3))
        self.tick("sending")
        self.assertEqual(len(self.srv.calls), 1)
        with self.assertRaises(Block):
            self.call("preview", **data)
        self.action("pause")
        self.srv.release.set()
        for _ in range(100):
            if not self.app.active:
                break
            time.sleep(.02)
        self.tick("paused")
        self.assertEqual(len(self.srv.calls), 1)
        self.action("resume")
        self.assertEqual(self.tick("done")["calls"], 2)

    def test_unscoped_author_and_local_policy_bypass_are_rejected(self):
        self.assertTrue(self.call("preview", **self.form(step("a", "author", "p")))["issues"])
        data = self.form(step("a", "api", "p"), attach=True)
        self.begin(data)
        (self.home / "policy.json").write_text(json.dumps({"requireSpec": True}), "utf-8")
        self.tick("blocked")
        self.assertFalse(self.srv.calls)
        self.assertEqual(len(self.app.store.all()), 1)

    def test_real_dispatcher_and_isolated_cli_subagent(self):
        peer = Peer()
        self.enterContext(peer.installed())
        report = self.app.providers.adapters["codex"].catalog()
        peer.actions = [dict(result="reasoned")]
        data = self.form(step("a", "agent", "p"), step("b", "manual", "a"))
        data["bindings"]["members"]["a"] = dict(connection="codex", model=dict(id="helper"),
                                                 agentProfile=report["profile"])
        self.begin(data)
        self.app.start()
        for _ in range(200):
            if self.run_view()["state"] in ("waiting", "blocked", "unknown"):
                break
            time.sleep(.025)
        result = self.run_view("waiting")
        self.assertEqual(result["calls"], 1)
        self.assertEqual(len(peer.sent), 1)
        self.assertNotIn(self.task()["session"], str(peer.sent))
        self.assertNotIn("fees.py", str(peer.sent))
        self.assertFalse(self.app.active)
        self.assertFalse(self.app.fault)
