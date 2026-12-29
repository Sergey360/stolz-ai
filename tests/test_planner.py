"""Exercise outcome identity separately from provider sessions and token budgets."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate
from tests.test_runtime import agent
from workbench import planning, scope, stages
from workbench.engine import Engine
from workbench.paths import Block


class Contracts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        # A blocked assignment intentionally keeps its ownership. An unrelated
        # case may get the same inode when Linux recycles the temporary project.
        self.enterContext(patch("workbench.resources.DIRECTORY", base / "test-claims"))
        self.project = base / "project"
        self.app = Engine(base / "profile", agent("analysis"))
        self.addCleanup(self.app.close)

    def prepare(self):
        key = self.app.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                goal="Check all agreed outcomes",
                change="add-prices",
                split="auto",
            )
        )
        t = self.app.store.get(key)
        book = scope.index(t)
        t["scopeChoice"] = scope.selection(t, book)
        planning.propose(t, book)
        return t, book, planning.obligations(t, book)

    def test_thirty_descriptions_share_one_criterion_and_one_assignment(self):
        base = fixture(self.project, 1)
        source = base / "tasks.md"
        source.write_text(
            "## 1. Prices\n\n"
            + "".join(
                f"- [ ] 1.{n} Wording {n} of the same price requirement\n"
                "  - **Основание** — [Price for region 1](specs/prices/spec.md)\n"
                "  - **DoR** — OpenSpec.current\n"
                "  - **DoD** — Confirm observed value for region 1.\n"
                for n in range(1, 31)
            ),
            "utf-8",
        )
        t, book, outcomes = self.prepare()
        self.assertEqual(len(outcomes), 1)
        key = next(iter(outcomes))
        self.assertEqual(len(outcomes[key]["tasks"]), 30)
        self.assertFalse(t["plan"]["items"])
        for phrase in (
            "Прочитать файл",
            "Run tests",
            "Составить план",
            "Read the file",
        ):
            with self.subTest(phrase), self.assertRaises(Block):
                planning.add(t, dict(goal=phrase, outcomes=[key]), outcomes)
        first = planning.add(
            t, dict(goal="Confirm the agreed price", outcomes=[key]), outcomes
        )
        for n in range(30):
            self.assertIsNone(
                planning.add(
                    t,
                    dict(goal=f"Variant {n}", outcomes=[key]),
                    outcomes,
                    author="planner",
                )
            )
        self.assertEqual(t["plan"]["items"], [first])
        planning.propose(t, book)
        self.assertEqual(t["plan"]["items"], [first])

    def test_overlap_retains_only_the_unassigned_outcome(self):
        fixture(self.project, 3)
        t, _, outcomes = self.prepare()
        a, b, c = outcomes
        t.pop("plan")
        first = planning.add(t, dict(goal="First two", outcomes=[a, b]), outcomes)
        next_item = planning.add(
            t, dict(goal="Last two", outcomes=[b, c]), outcomes, author="planner"
        )
        self.assertEqual([d["id"] for d in next_item["dod"]], [c])
        self.assertEqual(next_item["after"], [first["id"]])
        self.assertEqual(planning.ready(t, next_item), "dependency")
        first.update(state="cancelled")
        with self.assertRaises(Block):
            planning.add(t, dict(goal="Silent replacement", outcomes=[a]), outcomes)
        self.assertEqual(planning.ready(t, next_item), "dependency")

    def test_platform_observations_cannot_cover_each_other(self):
        base = fixture(self.project)
        path = base / "tasks.md"
        path.write_text(
            path.read_text("utf-8").replace(
                "observed value", "Windows and macOS observed value"
            ),
            "utf-8",
        )
        t, _, obligations = self.prepare()
        self.assertEqual(
            {value["platform"] for value in obligations.values()}, {"windows", "macos"}
        )
        entries = t["plan"]["items"]
        self.assertEqual(len(entries), 2)
        with patch("workbench.planning.sys.platform", "win32"):
            self.assertEqual(
                sorted(planning.ready(t, row) for row in entries), ["platform", "ready"]
            )
            stages.schedule(t, {"maxSteps": 20})
            self.assertEqual(planning.current(t)["dod"][0]["platform"], "windows")

    def test_external_targets_are_unique_and_never_grant_a_local_pass(self):
        self.assertEqual(planning.environments("ordinary task"), ["local"])
        self.assertEqual(planning.environments("удалённый рабочий стол"), ["remote"])
        with patch("workbench.planning.sys.platform", "win32"):
            self.assertFalse(planning.local(planning.environments("[env:Windows]")[0]))
        for fragment in ("[env:]", "[ENV:..]", "[env:lab", "[env:a/b]"):
            with self.subTest(fragment=fragment), self.assertRaises(Block):
                planning.environments(fragment)
        path = fixture(self.project) / "tasks.md"
        path.write_text(
            path.read_text("utf-8").replace(
                "observed value", "Windows [env:lab-1] [env:LAB-1] [env:lab-2]"
            ),
            "utf-8",
        )
        t, book, items = self.prepare()
        self.assertEqual(
            [x["platform"] for x in items.values()],
            ["windows", "env:lab-1", "env:lab-2"],
        )
        self.assertEqual(
            [x["dod"][0]["method"] for x in t["plan"]["items"]][1:], ["external"] * 2
        )
        self.assertEqual(set(items), set(planning.obligations(t, book)))

    def test_older_external_criterion_stays_external_only_on_its_bound_version(self):
        fixture(self.project, 2)
        t, book, _ = self.prepare()
        row = t["plan"]["items"][0]
        goal = row["dod"][0]
        goal.update(platform="old-lab", method="external")
        same = list(planning.obligations(t, book).values())
        self.assertEqual([x["platform"] for x in same], ["old-lab", "local"])
        self.assertEqual(planning.criterion(t, same[0])["method"], "external")
        row["dor"]["version"] = "previous"
        self.assertEqual(
            {x["platform"] for x in planning.obligations(t, book).values()}, {"local"}
        )

    def test_root_without_plan_retains_external_target_after_receipt_is_retired(self):
        fixture(self.project)
        t, book, items = self.prepare()
        t.pop("plan")
        outcome = dict(next(iter(items.values())), platform="test-site")
        t["proofs"] = [dict(conditions=[planning.criterion(t, outcome)])]
        self.app.store.save(t)
        restored = self.app.store.get(t["id"])
        self.assertEqual(planning.root_criteria(restored)[0]["method"], "external")
        restored["proofs"] = []
        self.app.store.save(restored)
        updated = self.app.store.get(t["id"])
        self.assertFalse(updated["proofs"])
        self.assertEqual(planning.root_criteria(updated)[0]["platform"], "test-site")
        updated["externalTargets"]["binding"][1] = "earlier"
        self.assertEqual(planning.root_criteria(updated)[0]["platform"], "local")

    def test_small_budget_does_not_discard_work_or_launch_any_session(self):
        fixture(self.project, 30)
        (self.app.home / "policy.json").write_text(json.dumps({"maxSteps": 1}), "utf-8")
        t, _, _ = self.prepare()
        with (
            structured_gate(),
            patch("workbench.giga.cli_turn", side_effect=AssertionError),
        ):
            self.app.drive(t["id"])
        stored = self.app.store.get(t["id"])
        self.assertEqual(stored["state"], "blocked", stored["reason"])
        self.assertEqual(stored["steps"], 0)
        self.assertFalse(stored.get("used_sessions"))
        self.assertEqual(len(stored["plan"]["items"]), 30)
        self.assertTrue(all(not row["attempt"] for row in stored["plan"]["items"]))

    def test_policy_change_between_assignment_and_start_prevents_delivery(self):
        fixture(self.project, 2)
        t, _, _ = self.prepare()
        with (
            structured_gate(),
            patch("workbench.giga.cli_turn", side_effect=AssertionError) as send,
        ):
            self.app.drive(t["id"])
            self.assertTrue(self.app.store.get(t["id"]).get("focus"))
            (self.app.home / "policy.json").write_text(
                json.dumps({"disabled": ["cli"]}), "utf-8"
            )
            self.app.drive(t["id"])
            stored = self.app.store.get(t["id"])
            send.assert_not_called()
        self.assertEqual(stored["state"], "blocked")
        self.assertFalse(stored.get("session"))
        self.assertEqual(stored["steps"], 0)
