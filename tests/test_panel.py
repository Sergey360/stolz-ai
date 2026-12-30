"""Independent, sequential reviews. Temporary roots, loopback providers and test-only CLIs."""

import json

from tests.api_endpoint import completion, endpoint
from tests.test_handoff import HandoffCase
from tests.test_teams import accept, revise
from workbench import panel, routing
from workbench.paths import Block
from workbench.server import details


def participant(a, required=True):
    return dict(role=a, required=required)


class Opinions(HandoffCase):
    def setUp(self):
        super().setUp()
        self.giga = dict(connection="gigacode")
        self.srv = self.enterContext(endpoint())
        self.api = self.profile("A", self.srv)

    def profile(self, name, server):
        row = self.app.api_steps.handle("api-save", dict(
            name=name, protocol="chat", model="example-model", auth="none",
            base=server.base, roots=[str(self.src)], efforts=["high"]))
        return dict(connection="api", profile=row["id"], profileRevision=1,
                    model=dict(id="example-model", effort="high"))

    def candidate(self, *rows, inherited=False, **cfg):
        self.assertEqual(self.app.limits()[0], 1)
        options = dict(reviews=list(rows or [participant(self.giga), participant(self.api)]), **cfg)
        job = dict(routing=options, confirmRouting=True, reviewer=dict(enabled=inherited))
        t = self.start("queued", **job)
        self.assertEqual(t["reviewStep"]["state"], "ready")
        return t

    def respond(self, obj, server=None):
        (server or self.srv).response = completion(json.dumps(obj))

    def decide(self, selected=None, *, note="Verified against the requirement", **kw):
        t = self.get()
        args = dict(generation=t["generation"], revision=t["revision"], node="",
                    expected=t["reviewStep"]["id"])
        text = note if selected is None else dict(findings=selected, note=note)
        op = "reviewManually" if selected is None else "reviewReturn"
        self.app.control(self.key, op, text, **(args | kw))

    def test_same_input_reopen_no_leak_all_agree(self):
        self.respond(accept())
        self.candidate(participant(self.api), participant(self.api))
        first = self.drive("queued")
        step = first["reviewStep"]
        self.assertEqual(len(step["reports"]), 1)
        self.assertEqual(step["state"], "ready")
        self.assertTrue(all(r["shared"] for r in step["reviewers"]))
        self.restart()
        final = self.drive("review")
        self.assertEqual(len(self.srv.calls), 2)
        self.assertEqual(self.srv.calls[0][1]["messages"], self.srv.calls[1][1]["messages"])
        self.assertNotIn("PRIVATE", str(self.srv.calls))
        self.assertNotIn(first["session"], str(self.srv.calls))
        result = final["proofs"][0]["review"]
        self.assertEqual(result["state"], "accepted")
        self.assertEqual([x["version"] for x in result["reports"]], [step["version"]] * 2)
        self.assertEqual(final["steps"], first["steps"] + 1)
        self.assertNotIn("authRef", json.dumps(details(self.app, self.key)))

    def test_handoff_csv_quoted_comma_codex_qwen_and_api(self):
        import ast
        import csv
        import sys
        from unittest.mock import patch

        from tests.managed_peer import Peer, Pipe
        from tests.test_qwen import QwenPeer

        first = self.start(goal="Support prices in CSV with quoted names")
        codex, qwen = Peer(), QwenPeer()

        def dispatch(argv, cwd, env):
            return Pipe(codex if "app-server" in argv else qwen, argv, cwd, env)

        self.enterContext(qwen.installed())
        self.enterContext(patch("workbench.providers.executable", return_value=sys.executable))
        self.enterContext(patch("workbench.agent_protocol.Child", dispatch))

        def role(peer, name):
            report = self.app.providers.adapters[peer.key].catalog()
            return dict(connection=peer.key, agentProfile=report["profile"], model=dict(id=name))

        options = dict(reviews=[participant(role(qwen, "helper")), participant(self.api)])
        _, change = self.preview(author=role(codex, "writer"), options=options)
        self.apply(change)
        sample = '"Service, Pro",42'
        draft = "def fields(line):\n    return line.split(',')\n"
        fixed = "import csv\n\ndef fields(line):\n    return next(csv.reader([line]))\n"
        self.assertNotEqual(sample.split(","), next(csv.reader([sample])))
        codex.actions = [action for text in (draft, fixed) for action in (
            dict(op="write", path="fees.py", text=text), dict(op="finish", text="CSV"))]
        comment = revise()
        comment["findings"][0].update(problem="Quoted comma splits a name",
                                      expected="Two fields including Service, Pro")
        qwen.actions = [comment, accept()]
        self.respond(accept())
        self.message("Read a quoted name as one CSV field.")
        author = self.drive("queued")
        self.assertNotEqual(first["session"], author["session"])
        self.drive("queued")
        held = self.drive("blocked")["reviewStep"]
        self.assertTrue(held["conflict"])
        self.assertNotIn("Quoted comma splits", str(self.srv.calls))
        self.assertNotIn("Quoted comma splits", str(codex.sent))
        self.decide([0], note="Confirmed with a quoted CSV field")
        revised = self.drive("queued")
        self.assertIn("Quoted comma splits", str(codex.sent))
        self.assertNotEqual(held["version"], revised["reviewStep"]["version"])
        self.drive("queued")
        last = self.drive("review")
        self.assertEqual(last["session"], author["session"])
        self.assertEqual(len({sid for sid, _ in qwen.sent}), 2)
        self.assertEqual(len(self.srv.calls), 2)
        self.assertEqual(len(last["reviewStep"]["reports"]), 2)
        # Inspect the reviewed expression, never import or execute the workspace.
        tree = ast.parse((self.src / "fees.py").read_text(encoding="utf-8"))
        self.assertEqual(ast.unparse(tree.body[1].body[0]), "return next(csv.reader([line]))")

    def test_three_independent_cli_sessions_and_no_api(self):
        self.peer("accept")
        candidate = self.candidate(participant(self.giga), participant(self.giga), inherited=True)
        self.drive("queued")
        self.drive("queued")
        checked = self.drive("review")
        ids = {x["id"] for x in self.calls() if x["role"] == "review"}
        self.assertEqual(len(ids), 3)
        self.assertNotIn(candidate["session"], ids)
        self.assertFalse(self.srv.calls)
        self.assertEqual(len(checked["reviewStep"]["reports"]), 3)

    def test_two_revisions_same_author_verdict_replaces_all_opinions(self):
        duplicate = revise()
        duplicate["findings"][0]["problem"] = "1.6 gives 1 <b>bad</b>"
        self.respond(duplicate)
        candidate = self.candidate()
        self.drive("queued")
        step = self.drive("queued")["reviewStep"]
        self.assertEqual(step["state"], "returned")
        self.assertEqual(len(step["output"]["findings"]), 1)
        self.respond(accept())
        changed = self.drive("queued")
        self.assertEqual(changed["session"], candidate["session"])
        self.assertNotEqual(changed["reviewStep"]["version"], step["version"])
        self.assertEqual(changed["reviewStep"]["reports"], [])
        self.drive("queued")
        final = self.drive("review")["reviewStep"]
        self.assertEqual(final["round"], 2)
        self.assertEqual(len(final["attempts"][0]["reports"]), 2)
        self.assertEqual(len(final["reports"]), 2)
        self.assertEqual([r["output"]["decision"] for r in final["reports"]], ["accept", "accept"])
        self.assertEqual(len(self.srv.calls), 2)

    def test_split_decision_no_vote_explicit_return_and_stale_decision(self):
        self.respond(accept())
        self.candidate(participant(self.giga), participant(self.api), participant(self.api))
        self.drive("queued")
        self.drive("queued")
        held = self.drive("blocked")["reviewStep"]
        self.assertTrue(held["conflict"])
        self.assertEqual(len(held["reports"]), 3)
        self.assertEqual(held["output"]["decision"], "conflict")
        self.assertFalse(any(row["feedback"] for row in self.calls()))
        self.restart()
        for bad in ([], [-1], [True], [0, 0], [1]):
            with self.assertRaises(Block):
                self.decide(bad)
        with self.assertRaises(Block):
            self.decide([0], generation=0)
        self.decide([0])
        with self.assertRaises(Block):
            self.decide([0])
        self.drive("queued")
        self.assertTrue(any(row["feedback"] for row in self.calls()))
        self.drive("queued")
        final = self.drive("queued")
        self.assertEqual(final["reviewStep"]["attempts"][0]["manual"]["findings"], [0])
        self.drive("review")

    def test_different_observations_same_expectation_remain_visible(self):
        findings = revise()
        other = revise()
        other["findings"][0]["problem"] = "2.9 gives 2"
        result = panel.compare([findings, other])
        self.assertEqual(result["decision"], "revise")
        self.assertEqual(len(result["findings"]), 2)

    def test_same_location_opposite_expectations_cannot_merge(self):
        first, second = revise(), revise()
        second["findings"][0]["expected"] = "The value must be 1"
        self.respond(first)
        self.candidate(participant(self.api), participant(self.api))
        self.drive("queued")
        self.respond(second)
        step = self.drive("blocked")["reviewStep"]
        self.assertEqual(len(step["output"]["findings"]), 2)
        with self.assertRaises(Block):
            self.decide([0, 1])
        with self.assertRaises(Block):
            self.decide(note=" ")
        self.decide()
        t = self.get()
        self.assertEqual(t["state"], "review")
        self.assertEqual(t["proofs"][0]["review"]["manual"]["by"], "owner")
        self.assertEqual(len(t["proofs"][0]["review"]["reports"]), 2)

    def test_required_revoked_neither_accept_nor_replay(self):
        self.candidate()
        self.drive("queued")
        self.app.api_steps.handle("api-drop", dict(profile=self.api["profile"], revision=1))
        step = self.drive("blocked")["reviewStep"]
        self.assertEqual(len(step["reports"]), 1)
        self.assertFalse(panel.complete(step))
        self.assertFalse(self.srv.calls)
        with self.assertRaises(Block):
            self.decide()
        self.restart()
        self.assertEqual(self.get()["state"], "blocked")

    def test_optional_revoked_no_extra_attempt(self):
        self.peer("accept")
        self.candidate(participant(self.giga), participant(self.api, False))
        self.drive("queued")
        self.app.api_steps.handle("api-drop", dict(profile=self.api["profile"], revision=1))
        step = self.drive("review")["reviewStep"]
        self.assertEqual(step["reports"][1]["skipped"], "unavailable")
        self.assertFalse(self.srv.calls)

    def test_optional_missing_after_send_never_treated_as_skip(self):
        self.peer("accept")
        self.candidate(participant(self.giga), participant(self.api, False))
        self.drive("queued")
        self.srv.disappear = True
        t = self.drive("blocked")
        self.assertEqual(t["reviewStep"]["state"], "held")
        self.assertEqual(t["roleAttempts"][-1]["state"], "unknown")
        self.restart()
        self.assertEqual(len(self.srv.calls), 1)
        with self.assertRaises(Block):
            self.decide()

    def test_changed_files_stop_before_second_review(self):
        self.candidate()
        self.drive("queued")
        (self.src / "fees.py").write_text("different", "utf-8")
        self.drive("blocked")
        self.assertFalse(self.srv.calls)
        with self.assertRaises(Block):
            self.decide()

    def test_unverified_distinctness_and_mandatory_minimum(self):
        for rows, strict in (([participant(self.api, False)], False), ([participant(self.api)] * 4, False),
                             ([participant(self.api)] * 2, True),
                             ([participant(self.giga), participant(self.api)], True)):
            with self.assertRaises(Block):
                self.app.submit(dict(self.request, confirmRouting=True,
                                     routing=dict(reviews=rows, distinct=strict)))
        author = self.cli()
        self.codex.actions = [accept()]
        self.respond(accept())
        self.assertIsNone(routing.recipient(dict(connection="api", recipient="https://gateway.test/v1")))
        self.assertEqual(routing.recipient(dict(connection="api", recipient="https://api.openai.com/v1")),
                         routing.recipient(author))
        self.assertNotEqual(routing.recipient(dict(connection="api", recipient="https://api.anthropic.com")),
                            routing.recipient(author))
        with self.assertRaises(Block):
            self.app.submit(dict(self.request, confirmRouting=True, routing=dict(
                reviews=[participant(author), participant(self.api)], distinct=True)))
        self.candidate(participant(author), participant(self.api))
        self.drive("queued")
        self.drive("review")
        self.assertEqual(len(self.codex.sent), 1)

    def test_revoked_optional_opinion_remains_in_history_without_a_vote(self):
        self.respond(revise())
        self.peer("accept")
        self.candidate(participant(self.api, False), participant(self.giga))
        self.drive("queued")
        self.app.api_steps.handle("api-drop", dict(profile=self.api["profile"], revision=1))
        step = self.drive("review")["reviewStep"]
        self.assertEqual(step["reports"][0]["skipped"], "revoked")
        self.assertNotIn("output", step["reports"][0])
        self.assertEqual(step["output"]["decision"], "accept")

    def test_revocation_after_opinion_before_acceptance(self):
        self.respond(accept())
        self.peer("accept")
        self.candidate(participant(self.api), participant(self.giga))
        self.drive("queued")
        self.app.api_steps.handle("api-drop", dict(profile=self.api["profile"], revision=1))
        self.drive("blocked")
        with self.assertRaises(Block):
            self.decide()

    def test_changed_reviewers_recheck_managed_code_after_a_text_only_turn(self):
        self.recheck_after_text(False)

    def test_changed_reviewers_recheck_direct_code_after_a_text_only_turn(self):
        self.recheck_after_text(True)

    def recheck_after_text(self, direct):
        self.peer("optional")
        mode = dict(mode="agent", route="auto", trust=self.project["key"], write=[]) if direct else {}
        self.start("queued", change="", reviewer=dict(enabled=True), **mode)
        self.drive("queued")
        self.drive("queued")
        self.drive("review")
        self.message("А сегодня?")
        unchanged = self.drive("review")
        self.assertNotIn("reviewStep", unchanged)
        self.respond(accept())
        view, change = self.preview(options=dict(reviews=[participant(self.api)]))
        self.assertIn("fees.py", view["reviewPaths"])
        self.apply(change)
        self.restart()
        self.message("Проверь ещё раз.")
        ready = self.drive("queued")
        self.assertNotIn("noReviewChanges", ready["reviewStep"]["proof"])
        self.drive("queued")
        approved = self.drive("review")["reviewStep"]
        self.assertEqual(len(approved["reports"]), 2)
        self.assertIn("fees.py", str(self.srv.calls))
        self.assertEqual(approved["state"], "accepted")

    def test_round_limit_change_requires_new_review_even_with_same_members(self):
        self.respond(accept())
        self.candidate(participant(self.api), rounds=3)
        original = self.drive("review")
        view, change = self.preview(options=dict(reviews=[participant(self.api)], rounds=4))
        self.assertTrue(view["reviewsChanged"])
        self.apply(change)
        self.assertTrue(self.get()["handoffWait"])
        with self.assertRaises(Block):
            self.app.control(self.key, "accept", expected=original["proofs"][0]["snapshot"],
                             revision=original["revision"], generation=self.get()["generation"])

    def test_adding_review_to_a_paused_conversation(self):
        original = self.start()
        self.respond(accept())
        _, change = self.preview(options=dict(reviews=[participant(self.api)]))
        self.apply(change)
        t = self.get()
        self.assertEqual(t["state"], "paused")
        self.assertFalse(self.srv.calls)
        with self.assertRaises(Block):
            self.app.control(self.key, "accept", expected=original["proofs"][0]["snapshot"],
                             revision=t["revision"], generation=t["generation"])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.message("Review the current change")
        self.drive("queued")
        self.drive("review")
        self.assertEqual(len(self.srv.calls), 1)
