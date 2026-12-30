"""Switch a disposable task across synthetic clients, without a model or outside access."""

import json
import uuid
from unittest.mock import patch

from tests.managed_peer import Peer
from tests.test_candidate_review import ReviewCase
from workbench import conversation, handoff, native, operations, packets, preferences, resources, routing, store
from workbench.paths import Block, digest
from workbench.server import details


class HandoffCase(ReviewCase):
    def setUp(self):
        super().setUp()
        self.peer()
        self.project = preferences.describe(self.home, self.src)
        self.request = dict(self.job, connectionId="gigacode", projectKey=self.project["key"],
                            settingsRevision=0, policyVersion=self.project["policy"])

    def cli(self):
        p = self.codex = Peer()
        self.enterContext(p.installed())
        catalog = self.app.providers.adapters[p.key].catalog()
        self.agent = dict(connection=p.key, model=dict(id="writer", effort="high"),
                          agentProfile=catalog["profile"])
        return self.agent

    def start(self, expected="review", **kw):
        self.key = self.app.submit(self.request | kw)
        return self.drive(expected)

    def drive(self, expected="review"):
        self.app.drive(self.key)
        task = self.get()
        self.assertEqual(task["state"], expected, task["reason"])
        return task

    def message(self, text):
        return conversation.enqueue(self.app, dict(id=self.key, revision=self.get()["revision"],
                                                   recipientStamp=routing.recipient_stamp(self.get()),
                                                   text=text, token=uuid.uuid4().hex))

    def preview(self, **choice):
        task = self.get()
        data = dict(id=self.key, generation=task["generation"], revision=task["revision"], choice=choice)
        view = handoff.handle(self.app, "handoff-preview", data)
        return view, dict(data, request=uuid.uuid4().hex, seal=view["seal"])

    def apply(self, change):
        return handoff.handle(self.app, "handoff-apply", change)


class Reserve(HandoffCase):
    def fallback(self, mode="quota", **kw):
        self.peer(mode)
        self.cli()
        self.codex.actions = [dict(op="finish", text="Result")]
        data = dict(mode="analysis", write=[], change="", routing=dict(fallback=self.agent), confirmRouting=True)
        self.key = self.app.submit(self.request | data | kw)

    def test_quota_only_switch_once_before_new_call(self):
        self.fallback()
        first = self.drive("queued")
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(first["steps"], 1)
        self.assertFalse(self.codex.sent)
        self.assertIsNone(first["routing"]["fallback"])
        self.assertEqual(first["routingHistory"][0]["reason"], "quota")
        self.restart()
        self.codex.mode = "quota"
        last = self.drive("blocked")
        self.assertEqual(len(self.codex.sent), 1)
        self.assertEqual(last["steps"], 2)
        self.assertIn("Резервный", last["reason"])
        self.assertEqual(len(last["routingHistory"]), 1)

    def test_qwen_quota_to_managed_gigacode(self):
        from tests.test_qwen import QwenPeer

        p = QwenPeer()
        with p.installed():
            cfg = self.app.providers.adapters[p.key].catalog()["profile"]
            p.mode = "quota"
            self.key = self.app.submit(dict(self.request, agentProfile=cfg, connectionId=p.key,
                models=dict(primary=dict(id="writer")), confirmRouting=True,
                routing=dict(fallback=dict(connection="gigacode"))))
            self.drive("queued")
            self.assertEqual(len(p.sent), 1)
        result = self.drive()
        self.assertEqual(result["connection"]["id"], "gigacode")
        self.assertNotEqual(p.sent[0][0], result["session"])

    def test_explicit_giga_model_uses_the_same_refusal_boundary(self):
        self.fallback(models=dict(primary=dict(id="fast", effort="high")))
        self.app.agent = lambda: self.app.argv
        self.drive("queued")
        self.drive("done")
        self.assertEqual(len(self.codex.sent), 1)
        self.assertEqual(self.calls()[0]["model"], "fast")

    def test_durable_user_message_retained_for_reserve(self):
        self.peer("quota-next")
        self.cli()
        self.codex.actions = [dict(op="finish", text="Result")]
        self.key = self.app.submit(dict(self.request, routing=dict(fallback=self.agent), confirmRouting=True))
        self.drive()
        row = self.message("Check the sum again")
        self.drive("queued")
        self.assertEqual(conversation.find(self.app.store, row["token"])["state"], "prepared")
        self.restart()
        self.drive("review")
        self.assertEqual(len(self.codex.sent), 1)
        self.assertIn("Check the sum again", self.codex.sent[0][1])
        self.assertEqual(conversation.find(self.app.store, row["token"])["state"], "delivered")

    def test_no_prompt_after_budget(self):
        (self.home / "policy.json").write_text(json.dumps(dict(maxSteps=1)), "utf-8")
        self.project = preferences.describe(self.home, self.src)
        self.request.update(policyVersion=self.project["policy"])
        self.fallback()
        t = self.drive("blocked")
        self.assertIn("лимит шагов", t["reason"])
        self.assertFalse(self.codex.sent)

    def test_preapproved_launcher_is_checked_again(self):
        self.fallback()
        with patch("workbench.providers.program", return_value="1" * 64):
            self.drive("blocked")
        self.assertFalse(self.codex.sent)

    def test_reject_repeated_provider_or_missing_consent(self):
        a = dict(self.request, routing=dict(fallback=dict(connection="gigacode")))
        with self.assertRaisesRegex(Block, "Подтвердите"):
            self.app.submit(a)
        with self.assertRaisesRegex(Block, "другое подключение"):
            self.app.submit(dict(a, confirmRouting=True))

    def test_partial_text_generic_login_and_uncertain_are_never_replayed(self):
        self.cli()
        for mode in ("quota-partial", "quota-text"):
            with self.subTest(mode=mode):
                self.peer(mode)
                self.key = self.app.submit(dict(self.request, routing=dict(fallback=self.agent),
                                                confirmRouting=True))
                self.drive("blocked")
                self.assertFalse(self.codex.sent)

    def interrupted(self, mode):
        self.cli()
        self.codex.mode = mode
        self.key = self.app.submit(dict(
            self.request, agentProfile=self.agent["agentProfile"], connectionId="codex",
            models=dict(primary=self.agent["model"]),
            routing=dict(fallback=dict(connection="gigacode")), confirmRouting=True,
        ))
        t = self.drive("queued" if mode == "login" else "blocked")
        self.assertNotIn("routingHistory", t)
        self.assertTrue(t["routing"]["fallback"])

    def test_generic_refusal(self):
        self.interrupted("ambiguous")

    def test_late_quota_code(self):
        self.interrupted("after-event")

    def test_no_reply(self):
        self.interrupted("lost")

    def test_login(self):
        self.interrupted("login")


class Handoff(HandoffCase):
    def test_move_reviewed_candidate_once_reopen_continue(self):
        original = self.start()
        self.assertTrue(original["session"])
        before = store.schema_level(self.app.store.db)
        self.assertLess(before, 16)
        choice = self.cli()
        view, change = self.preview(author=choice)
        self.assertNotIn("PRIVATE", json.dumps(view))
        self.assertEqual(view["context"]["confirmed"], ["fees.py"])
        self.assertEqual(self.get()["session"], original["session"])
        self.assertEqual(store.schema_level(self.app.store.db), before)
        second = dict(change, request=uuid.uuid4().hex)
        self.assertTrue(self.apply(change)["ok"])
        self.assertEqual(store.schema_level(self.app.store.db), 16)
        self.restart()
        self.assertTrue(self.apply(change)["ok"])
        with self.assertRaises(Block):
            self.apply(second)
        with self.assertRaises(Block):
            self.apply(dict(change, choice=dict(author=choice, includeResult=True)))
        task = self.get()
        self.assertIsNone(task["session"])
        self.assertIn(digest(original["session"]), task["used_sessions"])
        self.assertEqual(task["steps"], original["steps"])
        self.assertEqual(task["modified"], original["modified"])
        self.assertFalse(self.codex.sent)
        self.assertEqual(len(details(self.app, self.key)["routing"]["changes"]), 1)
        self.message("Inspect the new rounding")
        self.codex.actions = [dict(op="finish", text="All checked")]
        last = self.drive()
        self.assertNotEqual(original["session"], last["session"])
        self.assertNotEqual(original["workspace"], last["workspace"])
        self.assertEqual(last["models"]["primary"], choice["model"])
        self.assertEqual(last["appliedModels"]["primary"]["id"], "writer")
        prompt = self.codex.sent[0][1]
        for word in ("handoff", "Correct the rounding", "Inspect the new rounding", "fees.py"):
            self.assertIn(word, prompt)
        for word in ("PRIVATE", original["session"], str(self.home)):
            self.assertNotIn(word, prompt)

    def transfer_for_test(self, first="Update the value once"):
        self.start()
        _, change = self.preview(author=self.cli())
        self.apply(change)
        self.message(first)

    def test_already_saved_notice_and_new_request_does_not_inherit_the_guard(self):
        self.transfer_for_test()
        initial = self.get()
        self.codex.actions = [
            dict(op="write", path="fees.py", text="value = 12\n"),
            dict(op="write", path="fees.py", text="value = 19\n"),
            dict(op="finish", text="Done"),
        ]
        first = self.drive()
        self.assertEqual(len(first["diffs"]), len(initial["diffs"]) + 1)
        self.assertEqual(first["modified"]["fees.py"], digest("value = 12\n"))
        prompts = [json.loads(p.rsplit("\n", 1)[1]) for _, p in self.codex.sent]
        self.assertNotIn("savedThisRequest", prompts[0]["progress"])
        self.assertEqual(prompts[1]["progress"]["savedThisRequest"][0]["path"], "fees.py")
        self.assertEqual(prompts[2]["last"]["alreadySaved"], "fees.py")
        self.message("Now update the number again")
        self.codex.actions = [dict(op="write", path="fees.py", text="value = 19\n"),
                              dict(op="finish", text="Updated")]
        self.assertEqual(self.drive()["modified"]["fees.py"], digest("value = 19\n"))

    def test_repeated_full_writes_stop_before_another_effect(self):
        self.transfer_for_test()
        self.codex.actions = [dict(op="write", path="fees.py", text=f"value = {n}\n")
                              for n in (12, 19, 26, 33)]
        t = self.drive("blocked")
        self.assertIn("перезапись", t["reason"])
        self.assertEqual(t["modified"]["fees.py"], digest("value = 12\n"))
        self.assertEqual(len(self.codex.sent), 3)
        self.assertFalse(t["inflight"])

    def test_separate_point_edits_are_not_repeated_overwrites(self):
        self.transfer_for_test()
        self.codex.actions = [
            dict(op="write", path="fees.py", text="value = 12\nvalid = False\n"),
            dict(op="replace", path="fees.py", old="False", new="True"),
            dict(op="finish", text="Done"),
        ]
        self.assertEqual(self.drive()["modified"]["fees.py"], digest("value = 12\nvalid = True\n"))

    def test_read_cycles_stop_but_different_fragments_are_allowed(self):
        self.transfer_for_test()
        varied = [dict(op="read", path="fees.py", offset=i) for i in range(7)]
        self.codex.actions = varied + [dict(op="read", path="fees.py", offset=i) for i in [0, 7] * 5]
        t = self.drive("blocked")
        self.assertIn("без новых данных", t["reason"])
        self.assertEqual(len(self.codex.sent), len(varied) + 6)

    def test_address_change_blocks_old_window_but_preserves_idempotent_receipt(self):
        original = self.start()
        self.cli()
        stale = dict(id=self.key, revision=original["revision"], text="Draft in another tab",
                     token=uuid.uuid4().hex)
        _, change = self.preview(author=self.agent)
        self.apply(change)
        with self.assertRaisesRegex(Block, "адресата"):
            conversation.enqueue(self.app, stale)
        data = dict(stale, recipientStamp=details(self.app, self.key)["routing"]["recipientStamp"])
        self.assertTrue(data["recipientStamp"])
        self.assertEqual(conversation.enqueue(self.app, data)["token"], stale["token"])
        self.assertEqual(conversation.enqueue(self.app, stale)["token"], stale["token"])
        self.assertEqual(len(conversation.pending(self.app.store, self.get())), 1)

    def test_explicit_reviewer_keeps_original_client_on_switch(self):
        self.peer("accept")
        self.start("queued", reviewer=dict(enabled=True, model=dict(id="pro")))
        self.drive()
        view, change = self.preview(author=self.cli())
        self.assertEqual(view["firstReviewer"]["connection"], "gigacode")
        self.assertEqual(view["firstReviewer"]["model"], dict(id="pro"))
        self.apply(change)
        task = self.get()
        self.assertEqual(routing.panel(self.app, task)[0]["role"]["connection"], "gigacode")
        self.message("Check the updated implementation")
        self.codex.actions = [dict(op="write", path="fees.py", text="def price(x):\n    return round(x, 2)\n"),
                              dict(op="finish", text="Checked")]
        self.drive("queued")
        last = self.drive()
        self.assertEqual(last["reviewStep"]["panel"][0]["role"]["model"]["id"], "pro")
        self.assertEqual(last["reviewStep"]["reports"][0]["model"]["id"], "pro")

    def test_projection_excludes_delegate_policy_and_sensitive_answer(self):
        t = self.start()
        t["decisionLog"] = [dict(decision=0)]
        t["decisions"] = ["confidential justification", "retained", "withdrawn"]
        t["withdrawnDecisions"] = {"2": "no longer needed"}
        for result in ("password: hidden", "saved in " + t["session"], "<think>secret</think>"):
            with self.assertRaises(Block):
                handoff.brief(dict(t, result=result), include=True)
        t["handoff"] = dict(priorDecisions=3, context=handoff.brief(t))
        body = dict(history=["private tool history"], progress=dict(userTurn=[0, 3], hidden="raw"),
                    decisions=packets.decisions(t))
        handoff.frame(t, body)
        self.assertEqual(body["decisions"], ["retained"])
        for word in ("confidential", "private tool history", "raw", "withdrawn", t["session"]):
            self.assertNotIn(word, str(body))
        self.assertTrue(t["scopeChoice"])
        for prompt in (operations.context(self.home, t), native.message(self.home, t)):
            envelope = json.loads(prompt.rsplit("\n", 1)[1])
            self.assertEqual(envelope["decisions"], ["retained"])
            selected = envelope.get("openspec", envelope.get("change"))
            self.assertEqual(selected["restrictions"], ["retained"])
            self.assertNotIn("confidential justification", prompt)

    def test_explicit_previous_result_and_changed_file(self):
        self.start()
        view, change = self.preview(author=self.cli(), includeResult=True)
        self.assertIn("PRIVATE", view["context"]["previousResult"])
        (self.src / "fees.py").write_text("new version", "utf-8")
        with self.assertRaises(Block):
            self.apply(change)
        self.assertEqual(routing.author(self.get())["connection"], "gigacode")

    def test_never_transfer_hidden_or_queued_work(self):
        self.start()
        self.cli()
        original = self.get()
        for addition in (dict(question={"id": "q"}), dict(nativePending=True), dict(turnUnknown=True),
                         dict(verifyOnly=True), dict(inflight=True), dict(reviewStep=dict(state="held")),
                         dict(delivery={"phase": "prepared"}), dict(focus="child")):
            with self.subTest(addition=addition), self.assertRaises(Block):
                handoff.available(self.app, original | addition)
        with self.assertRaises(Block):
            self.preview(author=self.agent, direct=True)
        with self.assertRaises(Block):
            self.preview(author=dict(connection="api"))
        with self.assertRaises(Block):
            self.preview(author=self.agent, targets=["new.py"])
        with self.assertRaises(Block):
            self.preview(author=dict(self.agent, agentProfile={}))
        _, change = self.preview(author=self.agent)
        with patch.object(resources, "acquire", return_value=None), self.assertRaises(Block):
            self.apply(change)
        self.message("active")
        with self.assertRaises(Block):
            self.apply(change)
        self.assertFalse(self.codex.sent)

    def test_per_role_budget_without_team_survives_switch(self):
        self.start()
        self.cli()
        _, choice = self.preview(author=dict(self.agent, budget=1))
        self.apply(choice)
        self.message("Read first")
        t = self.drive("blocked")
        self.assertIn("лимит обращений", t["reason"])
        self.assertEqual(len(self.codex.sent), 1)
        self.assertEqual(sum(r["role"] == "primary" for r in t["roleAttempts"]), 1)

    def test_stop_first_switch_and_refuse_changed_account(self):
        self.key = self.app.submit(self.request)
        self.app.control(self.key, "pause")
        _, choice = self.preview(author=self.cli())
        self.apply(choice)
        self.assertEqual(self.get()["state"], "paused")
        self.codex.mode = "account"
        self.message("continue")
        self.drive("blocked")
        self.assertFalse(self.codex.sent)

    def test_direct_to_controlled_needs_explicit_targets(self):
        self.start(mode="agent", route="auto", trust=self.project["key"], write=[], change="")
        self.cli()
        view, _ = self.preview(author=self.agent)
        self.assertEqual((view["mode"], view["write"]), ("analysis", []))
        view, change = self.preview(author=self.agent, targets=["fees.py"])
        self.assertEqual(view["mode"], "code")
        self.apply(change)
        self.assertEqual(self.get()["write"], ["fees.py"])
        self.assertFalse(self.get().get("nativeVersion"))
        self.codex.actions = [dict(op="write", path="fees.py", text="def price(x):\n    return round(x)\n"),
                              dict(op="finish", text="Checked")]
        self.message("Fix it and review what was written")
        self.drive()

    def test_new_role_on_same_installation_never_reuses_old_thread(self):
        self.cli()
        cfg = self.agent
        self.codex.actions = [dict(op="finish", text="Initial")]
        original = self.start("done", mode="analysis", write=[], change="", agentProfile=cfg["agentProfile"],
                              models=dict(primary=cfg["model"]), connectionId="codex")
        view, change = self.preview(author=dict(cfg, model=dict(id="helper")))
        self.assertEqual(view["author"]["model"]["id"], "helper")
        self.apply(change)
        self.codex.forced = original["session"]
        self.message("next")
        self.drive("blocked")
        self.assertEqual(len(self.codex.sent), 1)
