"""Read-only decision sources, freshness, and isolation across a consultation."""

import json
from unittest.mock import patch

from tests.fixture import Workspace
from tests.test_interaction import peer
from workbench import questions, research
from workbench.engine import Engine
from workbench.parallel import example_repo
from workbench.runner import Block, Stop
from workbench.server import details

REPLY = dict(
    answers=[1, [0, 1], "Свой вариант"], reason="По регламенту", sources=["goal"]
)
READ = dict(op="read", source="lib1", path="rules.md")


class Sources(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, peer("ask"))
        self.addCleanup(lambda: self.app.close())
        self.job = dict(
            root=str(self.root),
            goal="Цвет и платформы",
            mode="agent",
            route="auto",
            answerBy="agent",
            libraries=[str(self.notes)],
        )
        self.file = self.notes / "rules.md"
        self.file.write_text("BUSINESS_RULE: Blue", encoding="utf-8")

    def start(self, **kw):
        key = self.app.submit(dict(self.job, **kw))
        self.app.drive(key)
        t = self.app.store.get(key)
        self.assertTrue(t["question"]["auto"], t["reason"])
        return t

    def run_replies(self, t, *messages):
        it = iter(messages)
        prompts = []

        def answer(argv, cwd, prompt, check, timeout):
            check()
            prompts.append(json.loads(prompt.split("\n")[-1]))
            data = next(it)
            return json.dumps(data() if callable(data) else data)

        with patch("workbench.questions.giga.single", side_effect=answer):
            self.app.drive(t["id"])
        return self.app.store.get(t["id"]), prompts

    def test_decision_policy(self):
        (self.home / research.PREFERENCES).write_text("OWNER_RULE", encoding="utf-8")
        (self.root / research.PREFERENCES).write_text("PROJECT_RULE", encoding="utf-8")
        row = self.start()
        self.assertNotIn("OWNER_RULE", str(row))
        end, ps = self.run_replies(
            row, dict(REPLY, sources=["ownerPolicy", "projectPolicy"])
        )
        self.assertEqual(
            ps[0]["preferences"], dict(owner="OWNER_RULE", project="PROJECT_RULE")
        )
        self.assertEqual(end["state"], "review", end["reason"])
        self.assertNotIn("OWNER_RULE", str(details(self.app, end["id"])))
        self.assertIn("ownerPolicy", end["decisionLog"][0]["cited"])
        with self.assertRaises(Block):
            self.app.submit(dict(self.request, write=[research.PREFERENCES]))
        with self.assertRaises(Block):
            self.app.submit(
                dict(self.request, note=str(self.notes / research.PREFERENCES))
            )

    def test_owner_policy_changed_returns_to_user(self):
        row = self.start()
        (self.home / research.PREFERENCES).write_text("changed")
        end, ps = self.run_replies(row, REPLY)
        self.assertEqual(ps, [])
        self.assertIn("DECISION_POLICY", end["reason"])
        self.assertFalse(end["decisions"])
        self.app.control(
            row["id"],
            "answer",
            [dict(choices=[1]), dict(choices=[0, 1]), dict(text="Свой вариант")],
            row["revision"],
            row["question"]["id"],
        )

    def test_read_and_search(self):
        t = self.start()
        end, ps = self.run_replies(
            t,
            dict(research=[dict(op="search", source="lib1", query="BUSINESS_RULE")]),
            dict(research=[READ, dict(op="list", source="project")]),
            dict(REPLY, sources=["R1", "R2", "progress"]),
        )
        self.assertEqual(end["state"], "review", end["reason"])
        self.assertEqual(end["steps"], 5)
        self.assertNotIn("BUSINESS_RULE", str(ps[0]))
        self.assertIn("rules.md", str(ps[1]["materials"]))
        self.assertEqual(
            ps[2]["materials"]["R2"]["result"]["text"], "BUSINESS_RULE: Blue"
        )
        self.assertNotIn(str(self.notes), str(ps))
        self.assertNotIn("pendingSources", end)
        self.assertNotIn("BUSINESS_RULE: Blue", str(details(self.app, t["id"])))
        self.assertEqual(end["decisionLog"][0]["requests"], 3)
        self.assertIn("rules.md", end["decisionLog"][0]["sources"]["R2"])
        evidence = end["decisionLog"][0]["materials"]["R1"]
        self.assertEqual(evidence["query"], "BUSINESS_RULE")
        self.assertEqual(evidence["matches"], [{"path": "rules.md", "line": 1}])
        self.assertFalse(evidence["limited"])
        self.assertTrue(evidence["version"])

    def test_display_alias_bound_to_one_grant(self):
        request = dict(READ, source=self.notes.name)
        end, ps = self.run_replies(self.start(), dict(research=[request]), REPLY)
        self.assertEqual(end["state"], "review", end["reason"])
        self.assertEqual(ps[1]["materials"]["R1"]["request"]["source"], "lib1")
        other = self.base / "separate" / self.notes.name
        other.mkdir(parents=True)
        row = self.start(libraries=[str(self.notes), str(other)])
        end, ps = self.run_replies(row, dict(research=[request]))
        self.assertEqual(end["state"], "blocked")
        self.assertIn("неоднозначно", end["reason"])
        self.assertEqual(len(ps), 1)

    def test_scope_and_links(self):
        t = self.start()
        (self.notes / "notes.md").write_text("password=SECRET_TEST")
        (self.notes / ".private.md").write_text("hidden")
        (self.notes / ".env").write_text("hidden")
        (self.notes / "hard.md").hardlink_to(self.root / "fees.py")
        forbidden = [
            "../rules.md",
            str(self.file),
            "notes.md",
            ".private.md",
            ".env",
            "hard.md",
            ".git/config",
            "rules.md:stream",
            "./rules.md",
            "../work/rules.md",
        ]
        try:
            (self.notes / "link.md").symlink_to(self.file)
            forbidden.append("link.md")
        except OSError:
            pass
        for request in [
            *(dict(READ, path=path) for path in forbidden),
            dict(READ, source="other"),
            dict(READ, command="shell"),
            dict(READ, op="write"),
            dict(op="list", prefix=".."),
            dict(op="history", path="--all"),
            dict(READ, offset=True),
            dict(READ, source=1),
        ]:
            with self.subTest(req=request), self.assertRaises(Block):
                research.inspect(self.home, t, request, lambda: None)
        self.assertNotIn(
            ".env",
            str(
                research.inspect(
                    self.home, t, dict(op="list", source="lib1"), lambda: None
                )
            ),
        )
        old = dict(t)
        del old["consultation"]
        with self.assertRaises(Block):
            research.inspect(self.home, old, READ, lambda: None)
        moved = self.base / "moved"
        self.notes.rename(moved)
        self.notes.mkdir()
        (self.notes / "rules.md").write_text("swapped")
        with self.assertRaisesRegex(Block, "заменена"):
            research.inspect(self.home, t, READ, lambda: None)

    def test_local_policy(self):
        (self.home / "policy.json").write_text(json.dumps({"disabled": ["research"]}))
        with self.assertRaises(Block):
            self.app.submit(self.job)
        t = self.start(libraries=[])
        end, ps = self.run_replies(t, dict(research=[dict(op="read", path="fees.py")]))
        self.assertFalse(ps[0]["available"])
        self.assertEqual(end["state"], "blocked")
        self.assertFalse(end["decisions"])
        with self.assertRaises(Block):
            self.app.submit(dict(self.job, answerBy="user"))

    def test_no_secret_preferences(self):
        for value in (
            "password=do_not_log",
            "Cookie: sessionid=fixture",
            "eyJaaaaaabbbbcccc.ddddddddd.eeeeeeee",
        ):
            (self.home / research.PREFERENCES).write_text(value)
            with self.assertRaises(Block):
                self.app.submit(self.job)
        self.assertTrue(self.app.submit(dict(self.job, answerBy="user", libraries=[])))

    def test_incomplete_search_after_exclusions(self):
        t = self.start()
        names = [".hidden.md", *(f"f{n}.md" for n in range(399)), "z999.md"]
        with (
            patch(
                "workbench.research.inventory",
                side_effect=lambda *a, limit: names[:limit],
            ),
            patch("workbench.research._file", return_value="absent"),
        ):
            _, result = research.inspect(
                self.home, t, dict(op="search", query="needle"), lambda: None
            )
        self.assertTrue(result["limited"])
        self.assertEqual(result["matches"], [])

    def test_stale_search_and_read(self):
        for req in (READ, dict(op="search", source="lib1", query="FUTURE_MATCH")):
            t = self.start()

            def changed():
                self.file.write_text("FUTURE_MATCH" if req["op"] == "search" else "new")
                return REPLY

            end, ps = self.run_replies(t, dict(research=[req]), changed)
            self.assertEqual(end["state"], "blocked", end["reason"])
            self.assertIn("источники", end["reason"])
            self.assertFalse(end["decisions"])
            self.assertNotIn("pendingSources", end)
            self.assertIsNotNone(end["question"])
            if req["op"] == "search":
                self.assertEqual(ps[-1]["materials"]["R1"]["result"]["matches"], [])
            self.app.control(t["id"], "cancel")

    def test_saved_decision_checked_before_resume(self):
        t = self.start()
        send = self.app.save

        def race(row, kind, message):
            send(row, kind, message)
            if kind == "decision":
                self.file.write_text("changed")

        with patch.object(self.app, "save", side_effect=race):
            end, _ = self.run_replies(t, dict(research=[READ]), REPLY)
        self.assertEqual(end["state"], "blocked")
        self.assertIn("источники", end["reason"])
        self.assertFalse(end.get("nativePending"))
        self.app.close()
        self.app = Engine(self.home, peer("ask"))
        self.app.control(t["id"], "resume")
        self.app.drive(t["id"])
        self.assertEqual(self.app.store.get(t["id"])["state"], "blocked")
        self.app.control(t["id"], "refresh")
        refreshed = self.app.store.get(t["id"])
        self.assertFalse(refreshed["decisions"])
        self.assertNotIn("pendingSources", refreshed)
        self.assertTrue(refreshed["decisionLog"][-1]["withdrawn"])

    def test_queries_bounded_and_attributed(self):
        one = dict(research=[READ])
        two = dict(research=[dict(op="list")])
        for attempts in (
            (one, one),
            (one, two, one),
            (dict(REPLY, sources=["R1"]),),
            (dict(research=[READ] * 4),),
            (dict(manual=True),),
        ):
            row = self.start()
            end, ps = self.run_replies(row, *attempts)
            self.assertEqual(end["state"], "blocked", end["reason"])
            self.assertFalse(end["decisions"])
            self.assertLessEqual(len(ps), 3)
            self.assertFalse(end["question"]["auto"])
            self.app.control(row["id"], "cancel")

    def test_single_cli_object_with_an_intro(self):
        body = json.dumps({"research": [READ]})
        for sample in (
            body,
            "Сначала сверюсь с `lib1/rules.md`.\n\n" + body,
            "```json\n" + body + "\n```",
            "Материалы\n```json\n" + body + "\n```",
        ):
            self.assertEqual(questions.parsed(sample), {"research": [READ]})
        for sample in (
            body + "\n" + body,
            "[" + body + "]",
            "x " + body,
            body + "\nпояснение",
            '{"answers":[],"answers":[1]}',
            '{"manual":true}\n' + body,
        ):
            with self.assertRaises(Block):
                questions.parsed(sample)

    def test_stop_during_query(self):
        t = self.start()

        def stop():
            raise Stop()

        with self.assertRaises(Stop):
            research.inspect(self.home, t, READ, stop)

    def test_git_read_only(self):
        repo = self.base / "repo"
        example_repo(repo)
        (repo / "price.py").write_text("price = 78\n")
        row = self.start(root=str(repo), write=["price.py"])
        end, ps = self.run_replies(
            row,
            dict(research=[dict(op="history", path="price.py")]),
            dict(REPLY, sources=["R1", "R2"]),
        )
        self.assertIn("+price = 78", ps[0]["materials"]["R1"]["result"]["patch"])
        self.assertEqual(ps[0]["git"]["branch"], "dev")
        self.assertEqual(
            ps[0]["git"]["head"], ps[0]["materials"]["R1"]["result"]["head"]
        )
        self.assertIn("fixture", ps[1]["materials"]["R2"]["result"]["entries"])
        self.assertEqual(end["state"], "review", end["reason"])

    def test_only_delivered_requests_count_as_repeats(self):
        repo = self.base / "repo"
        example_repo(repo)
        (repo / "price.py").write_bytes(b"price = 0\r\n")
        row = self.start(root=str(repo), write=["price.py"])
        facts = research.Evidence(self.home, row, lambda: None)
        self.assertFalse(facts.material)
        request = dict(op="diff", path="price.py")
        facts.provide(request)
        self.assertFalse(facts.material["R1"]["result"]["changed"])
        with self.assertRaisesRegex(Block, "повторил"):
            facts.provide(dict(request, source="project"))
        facts.provide(dict(op="read", path="price.py"))
        with self.assertRaisesRegex(Block, "повторил"):
            facts.provide(dict(op="read", path="price.py", offset=0))

    def test_diff_eol_and_missing_files(self):
        with (
            patch("workbench.research._head", return_value="a" * 40),
            patch("workbench.research._baseline") as old,
            patch("workbench.research._file") as new,
        ):
            for a, b, changed, eol, created, deleted in (
                ("A\n", "A\r\n", False, True, False, False),
                ("A\n", "A", True, False, False, False),
                (None, None, False, False, False, False),
                (None, "", True, False, True, False),
                ("", None, True, False, False, True),
            ):
                old.return_value, new.return_value = a, b
                _, diff = research._diff({}, self.root, "fees.py", lambda: None)
                self.assertEqual(diff["changed"], changed)
                self.assertEqual(diff["lineEndingsOnly"], eol)
                self.assertEqual(diff["new"], created)
                self.assertEqual(diff["deleted"], deleted)
                if changed and a and b:
                    self.assertTrue(diff["patch"])

    def test_controlled_patch_and_legacy(self):
        k = self.app.submit(dict(self.request, route="manual"))
        self.app.drive(k, dict(op="write", path="fees.py", text="now = 100\n"))
        self.app.drive(k, dict(op="ask", text="Proceed?"))
        t = self.app.store.get(k)
        t.pop("consultation")
        (self.home / research.PREFERENCES).write_text("new preferences")
        facts = research.Evidence(self.home, t, lambda: None)
        self.assertFalse(facts.preferences)
        self.assertIn("+now = 100", facts.material["R1"]["result"]["patch"])
