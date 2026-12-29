"""New, explicitly bound and legacy conversations through the real admission path."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture
from tests.test_runtime import agent
from workbench import conversation, review, scope
from workbench.engine import Engine
from workbench.features import git
from workbench.parallel import example_repo
from workbench.paths import Block
from workbench.profile import inspect_project, policy, validate
from workbench.server import Server, api


class OptionalSpec(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        claims = patch("workbench.resources.DIRECTORY", self.base / "claims")
        claims.start()
        self.addCleanup(claims.stop)
        self.src = self.base / "notes"
        self.src.mkdir()
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("normal"))
        self.addCleanup(lambda: self.app.close())
        self.job = dict(root=str(self.src), goal="Explain", mode="analysis", route="cli")
        self.reviewer = dict(enabled=True, rounds=3, model="inherit")

    def rules(self, **values):
        (self.home / "policy.json").write_text(json.dumps(values), "utf-8")

    def restart(self):
        argv = self.app.argv
        self.app.close()
        self.app = Engine(self.home, argv)

    def send(self, t):
        return conversation.enqueue(
            self.app, dict(id=t["id"], text="А сегодня?", revision=t["revision"], token="follow-up-test-input")
        )

    def drive(self, key, manual=None):
        self.app.drive(key, manual)
        return self.app.store.get(key)

    def native(self, mode):
        self.app.argv = [
            sys.executable, "-IB", str(Path(__file__).with_name("interactive_peer.py").resolve()), mode,
        ]
        return self.app.submit(dict(self.job, mode="agent", route="auto", reviewer=self.reviewer,
                                    answerBy="agent" if mode == "ask" else "user"))

    def test_answer_style_never_replaces_the_control_protocol(self):
        from workbench.operations import GUIDE, context, parse

        goal = "Ответь только числом."
        key = self.app.submit(dict(self.job, goal=goal))
        task = self.app.store.get(key)
        for last in (None, {"error": "Ответьте ровно одним JSON-объектом согласно инструкции."}):
            data = json.loads(context(self.home, task, last).split(GUIDE, 1)[1])
            self.assertEqual(data["goal"], goal)
            self.assertIn('"op":"finish"', data["replyFormat"])
            self.assertEqual(data["last"], last)
        self.assertIsNone(parse("17"))
        self.assertEqual(parse('{"op":"finish","text":"17"}'), {"op": "finish", "text": "17"})

    def test_latest_user_turn_is_the_goal_even_after_restart_and_model_answers(self):
        from workbench import native, operations

        key = self.app.submit(dict(self.job, goal="Вчера 51, сегодня 72. Сколько было вчера?"))
        first = self.drive(key)
        self.send(first)
        self.drive(key)
        self.restart()
        task = self.app.store.get(key)
        self.assertEqual(task["decisions"], ["А сегодня?"])
        self.assertEqual(task["goal"], first["goal"])

        def check(data, goal, earlier):
            self.assertEqual(data["initialGoal"], first["goal"])
            self.assertEqual(data["goal"], goal)
            self.assertEqual(data["decisions"], earlier)
            self.assertNotIn("userTurn", data["progress"])

        def prompts(task):
            for message in (
                operations.context(self.home, task),
                operations.context(self.home, task, {"error": "retry"}),
                native.message(self.home, task),
            ):
                yield json.loads(message.rsplit("\n", 1)[1])

        for data in prompts(task):
            check(data, "А сегодня?", [])
        for token, text in (("compare-with-yesterday", "Сравни с первым днём."),
                            ("format-the-comparison", "Укажи разницу.")):
            conversation.enqueue(self.app, dict(id=key, revision=task["revision"],
                                                text=text, token=token))
        task = self.drive(key)
        self.assertEqual(task["state"], "done")
        # A subsequent answer to the agent is not the next user request.
        task["decisions"].append("В штуках")
        for data in prompts(task):
            check(data, "Сравни с первым днём.\n\nУкажи разницу.", ["А сегодня?", "В штуках"])
        task["withdrawnDecisions"] = {"1": "Отозвано"}
        for data in prompts(task):
            check(data, "Укажи разницу.", ["А сегодня?", "В штуках"])
        conversation.advance(task)
        self.assertNotIn("userTurn", task["progress"])
        for data in prompts(task):
            self.assertNotIn("initialGoal", data)
            self.assertEqual(data["goal"], first["goal"])
            self.assertNotIn("Сравни с первым днём.", data["decisions"])

    def test_empty_folder_without_cli_and_restart(self):
        self.assertFalse(inspect_project(self.home, str(self.src))["requireSpec"])
        with patch("workbench.scope.spec_gate", side_effect=AssertionError), patch(
            "workbench.operations.spec_gate", side_effect=AssertionError
        ):
            key = self.app.submit(self.job)
            first = self.drive(key)
            self.assertEqual(first["state"], "done", first["reason"])
            self.assertEqual(first["reads"], {})
            self.assertTrue(first["withoutSpec"])
            self.restart()
            self.send(first)
            t = self.drive(key)
            self.assertEqual(t["state"], "done", t["reason"])
            self.assertEqual(t["session"], first["session"])
            self.assertEqual(t["decisions"], ["А сегодня?"])
            self.assertFalse(t.get("plan", {}).get("items"))
            self.assertFalse(conversation.pending(self.app.store, t))
            self.assertNotEqual(t["proofs"][0]["snapshot"], first["proofs"][0]["snapshot"])

    def test_direct_conversation_without_review_or_scope_prompt(self):
        key = self.native("dialog")
        first = self.drive(key)
        self.assertEqual(first["state"], "review", first["reason"])
        self.assertEqual(first["result"], "Вчера")
        self.assertNotIn("reviewStep", first)
        self.send(first)
        self.restart()
        t = self.drive(key)
        self.assertEqual(t["result"], "Сегодня", t["reason"])
        self.assertEqual(t["session"], first["session"])
        self.assertNotIn("reviewStep", t)
        self.assertNotIn("conditions", t["proofs"][0])
        self.assertFalse(conversation.pending(self.app.store, t))
        self.assertIn("Вчера", str(self.app.store.result_page(key, None)))

    def test_direct_answer_by_helper(self):
        key = self.native("ask")
        t = self.drive(key)
        for _ in range(3):
            if t["state"] != "queued":
                break
            t = self.drive(key)
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertTrue(t["decisions"])
        self.assertIsNone(t.get("question"))
        self.assertNotIn("reviewStep", t)

    def test_unverified_empty_change_is_not_trusted(self):
        key = self.native("dialog")
        t = self.app.store.get(key)
        self.assertTrue(review.offer(self.app, t, {"snapshot": "synthetic"}))
        self.assertEqual(t["state"], "blocked")

    def test_document_code_and_manual(self):
        target = self.base / "output" / "report.md"
        target.parent.mkdir()
        t = self.drive(self.app.submit(dict(self.job, mode="document", note=str(target))))
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertIn("@note", t["modified"])
        (self.src / "fees.py").write_text("def price(x): return int(x)\n", "utf-8")
        key = self.app.submit(dict(self.job, mode="code", write=["fees.py"]))
        t = self.drive(key)
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertIn("fees.py", t["modified"])
        self.app.control(key, "accept", revision=t["revision"], expected=t["proofs"][0]["snapshot"])
        key = self.app.submit(dict(self.job, route="manual"))
        m = self.drive(key, dict(op="finish", text="Discuss"))
        self.assertEqual(m["state"], "done", m["reason"])
        with self.assertRaises(Block):
            self.app.submit(dict(self.job, write=["fees.py"]))

    def test_required_ancestor_and_global_rule_are_additive(self):
        sub = self.src / "sub"
        sub.mkdir()
        for global_rule in (False, True):
            self.rules(requireSpec=global_rule, projects={
                str(self.src): {"requireSpec": not global_rule}, str(sub): {"requireSpec": False},
            })
            with Server(self.app) as srv:
                self.assertTrue(api(srv, "inspect", {"root": str(sub)})["requireSpec"])
                key = self.app.submit(dict(self.job, root=str(sub), withoutSpec=True, requireSpec=False))
                t = self.app.store.get(key)
                self.assertEqual(t["state"], "planning")
                with self.assertRaises(Block):
                    self.send(t)
                self.assertFalse(conversation.pending(self.app.store, t))
                with self.assertRaises(Block):
                    validate(self.home, dict(t, withoutSpec=True))
                with self.assertRaises(Block):
                    self.app.drive(key)

    def test_malformed_rule_and_write_to_another_protected_project(self):
        sub = self.src / "other"
        sub.mkdir()
        for invalid in (
            {"requireSpec": 1},
            {"projects": {"relative": {"requireSpec": True}}},
            {"projects": {str(sub): {"requireSpec": "false"}}},
            {"projects": {str(sub): {}, str(sub) + "/": {}}},
        ):
            self.rules(**invalid)
            with self.assertRaises(Block):
                policy(self.home)
        self.rules(projects={str(sub): {"requireSpec": True}})
        for draft in (
            dict(mode="code", write=["other/x.py"]),
            dict(mode="document", note=str(sub / "a.md")),
            dict(mode="document", note=str(sub / "a.md"), change="something"),
        ):
            with self.assertRaisesRegex(Block, "откройте"):
                self.app.submit({**self.job, **draft})

    def test_legacy_waits_and_policy_changes_do_not_opt_out(self):
        key = self.app.submit(self.job)
        t = self.app.store.get(key)
        earlier = dict(t)
        earlier.pop("withoutSpec")
        scope.planning(earlier)
        self.app.store.save(earlier, "user", "Before the update", mutation=lambda db: db.execute(
            "INSERT INTO inbox(token,id,node,rev,payload,state,at) VALUES (?,?,?,?,?,?,?)",
            ("old", key, "", 1, "Follow up", "queued", 10),
        ))
        self.restart()
        old = self.app.store.get(key)
        self.assertTrue(scope.unbound(old))
        self.assertEqual(old["state"], "planning")
        self.assertEqual(len(conversation.pending(self.app.store, old)), 1)
        with self.assertRaises(Block):
            self.app.drive(key)
        self.rules(requireSpec=True)
        with self.assertRaises(Block):
            validate(self.home, t)

    def test_explicit_scope_cannot_downgrade(self):
        for fields in ({"scope": {"tasks": ["1.1"]}}, {"change": None}, {"scope": []}):
            with self.assertRaises(Block):
                self.app.submit({**self.job, **fields})
        key = self.app.submit(dict(self.job, change="missing", withoutSpec=True))
        t = self.drive(key)
        self.assertEqual(t["state"], "blocked")
        self.assertFalse(t["withoutSpec"])
        fixture(self.src)
        info = inspect_project(self.home, str(self.src))
        self.assertEqual(info["changes"], ["add-prices"])
        self.assertFalse(info["requireSpec"])
        item = self.app.store.get(self.app.submit(dict(self.job, route="manual")))
        self.assertTrue(item["withoutSpec"])
        scope.bind(self.app, dict(item, change="add-prices"))
        bound = self.app.store.get(item["id"])
        self.assertFalse(bound.get("withoutSpec"))
        self.assertTrue(bound.get("scopeChoice"))

    @unittest.skipUnless(shutil.which("git"), "requires Git")
    def test_feature_inherits_source_before_worktree_creation(self):
        src = self.base / "repo"
        example_repo(src)
        sha = git(src, "rev-parse", "HEAD").decode().strip()
        for strict in (False, True):
            self.rules(projects={str(src): {"requireSpec": strict}})
            key = self.app.submit(dict(self.job, root=str(src), mode="code", write=["price.py"],
                                       feature=dict(name="strict" if strict else "free", sha=sha)))
            t = self.app.store.get(key)
            self.assertEqual(t["state"], "planning" if strict else "queued")
            self.assertEqual(t["withoutSpec"], not strict)
            validate(self.home, t)

    def test_review_with_feedback_and_no_fake_scenarios(self):
        self.review_conversation(False)

    def test_native_review_then_question_does_not_repeat_the_review(self):
        self.review_conversation(True)

    def review_conversation(self, direct):
        (self.src / "fees.py").write_text("def price(x): return int(x)\n", "utf-8")
        self.app.argv = [
            sys.executable, "-IB", str(Path(__file__).with_name("review_peer.py").resolve()),
            "optional", str(self.base / "trace.jsonl"),
        ]
        key = self.app.submit(dict(self.job, goal="PRIVATE", mode="agent" if direct else "code",
                                   route="auto" if direct else "cli",
                                   write=[] if direct else ["fees.py"], reviewer=self.reviewer))
        author = None
        for phase in ("ready", "returned", "ready", "accepted"):
            t = self.drive(key)
            self.assertEqual(review.state(t), phase, t["reason"])
            author = author or t["session"]
            self.assertEqual(author, t["session"])
        self.assertNotIn("conditions", t["proofs"][0])
        self.assertEqual(t["state"], "review")
        self.assertIn("technical", review.public(t)["conditions"])
        self.restart()
        self.send(t)
        t = self.drive(key)
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["result"], "Reply only")
        self.assertEqual(t["session"], author)
        self.assertIsNone(t.get("reviewStep"))
        self.assertNotIn("review", t["proofs"][0])
