import json
from unittest.mock import patch

from tests.fixture import Workspace
from tests.test_interaction import peer
from workbench import memo, native, questions
from workbench.engine import Engine
from workbench.runner import Block
from workbench.operations import context
from workbench.server import details


class TaskMemory(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, peer("evidence"))
        self.addCleanup(lambda: self.app.close())

    def test_native_error_survives_restart_for_both_roles(self):
        k = self.app.submit(
            dict(
                root=str(self.root),
                mode="agent",
                goal="test",
                route="auto",
                answerBy="agent",
            )
        )
        self.app.drive(k)
        self.app.close()
        self.app = Engine(self.home, peer("evidence"))
        row = self.app.store.get(k)
        self.assertEqual(row["state"], "queued", row["reason"])
        self.assertEqual(memo.summary(row)["stage"], "Выбор решения")
        self.assertNotIn("OMIT_", str(details(self.app, k)))
        observed = []
        real = questions.giga.single

        def see(argv, cwd, prompt, *args):
            observed.append(json.loads(prompt.split("\n")[-1]))
            return real(argv, cwd, prompt, *args)

        with patch.object(questions.giga, "single", side_effect=see):
            self.app.drive(k)
        info = observed[0]
        self.assertIn("run_shell_command", info["progress"]["lastError"]["text"])
        self.assertIn("read_file · fees.py", str(info["recent"]))
        self.assertIn("expected 42", str(info["recent"]))
        self.assertIn("исправить округление", info["background"]["message"])
        self.assertNotIn("OMIT_", str(info))
        after = self.app.store.get(k)
        self.assertEqual(after["state"], "review", after["reason"])
        self.assertIn("Пройдены", after["progress"]["lastCheck"]["text"])
        self.assertIn("expected 42", native.message(self.home, after))

    def test_unconfirmed_native_call_before_question(self):
        task = dict(
            root=str(self.root),
            mode="agent",
            route="auto",
            goal="demo",
            answerBy="agent",
        )
        for scenario in ("observed", "observed-ask"):
            self.app.argv = peer(scenario)
            key = self.app.submit(task)
            self.app.drive(key)
            t = self.app.store.get(key)
            if scenario == "observed-ask":
                self.assertEqual(t["state"], "queued", t["reason"])
                self.assertTrue(t["question"])
            else:
                self.assertEqual(t["state"], "blocked", t["reason"])
                self.assertIn("observed", t["nativePending"]["calls"].values())
                self.assertFalse(t.get("question"))
                with self.assertRaises(Block):
                    self.app.control(key, "resume")
                self.app.control(
                    key,
                    "reconcile",
                    "Synthetic call did not write files",
                    t["revision"],
                    t["generation"],
                )
                self.app.control(key, "cancel")

    def test_snapshot_and_revision(self):
        k = self.app.submit(dict(self.request, route="manual"))
        self.app.drive(k, dict(op="read", path="fees.py"))
        self.app.drive(k, dict(op="verify"))
        self.app.drive(
            k,
            dict(
                op="ask",
                text="Почему?",
                context="Разные цены",
                recommendation="Округлять",
            ),
        )
        t = self.app.store.get(k)
        self.assertIn("Округлять", str(t["question"]["background"]))
        self.assertIn("Не подтверждена", memo.summary(t)["lastError"]["text"])
        self.app.control(k, "amend", "Изменить сумму")
        t = self.app.store.get(k)
        summary = memo.summary(t)
        self.assertEqual((summary["epoch"], summary["revision"]), (2, 2))
        self.assertNotIn("lastCheck", summary)
        self.assertTrue(summary["previous"]["events"])
        self.assertIn("Изменить сумму", context(self.home, t))
        fresh = self.app.store.get(self.app.submit(dict(self.request, route="manual")))
        self.assertNotIn("Изменить сумму", context(self.home, fresh))
        self.assertNotIn("previous", memo.summary(fresh))

    def test_no_sensitive_observations(self):
        k = self.app.submit(dict(self.request, route="manual"))
        t = self.app.store.get(k)
        memo.tool_result(
            t,
            "shell",
            None,
            dict(content="test command example: 6 passed, 1 skipped\nOMIT_PRIVATE"),
        )
        self.assertIn("6 passed", str(t))
        self.assertNotIn("OMIT_PRIVATE", str(t))
        for value in [
            "error password=abc123",
            "error\nBearer Qwertyuiop",
            "<think>private</think>",
            "token: abc123",
        ]:
            memo.tool_result(t, "shell", None, dict(content=value, is_error=True))
            self.assertNotIn("abc123", str(t))
            self.assertNotIn("Qwertyuiop", str(t))
            self.assertNotIn("<think>", str(t))
        for _ in range(65):
            memo.record(t, "message", "x" * 12000)
        self.assertEqual(len(t["progress"]["events"]), 24)
        self.assertEqual(len(memo.summary(t)["events"]), 10)
        self.assertLess(len(json.dumps(memo.summary(t))), 12000)
        self.assertIn("исключено", memo.summary(t)["lastError"]["text"])
