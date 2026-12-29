import shutil
import tempfile
import unittest
from pathlib import Path

from workbench import planning, scope, training
from workbench.engine import Engine
from workbench.paths import Block


class Training(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.project = training.create(str(self.base / "Учебный проект"))

    def test_existing_or_ambiguous_path_is_rejected(self):
        for path in (
            str(self.project),
            "relative",
            "",
            str(self.project / ".." / "training"),
        ):
            with self.subTest(path=path), self.assertRaises(Block):
                training.create(path)

    def test_two_results_need_two_scopes_and_a_dependency(self):
        app = Engine(self.base / "data")
        self.addCleanup(app.close)
        key = app.submit(
            dict(
                root=str(self.project),
                mode="code",
                route="cli",
                change="add-prices",
                goal="Round both values",
                write=["fees.py", "retail.py"],
                split="suggest",
            )
        )
        t = app.store.get(key)
        book = scope.index(t)
        t["scopeChoice"] = scope.selection(t, book)
        planning.propose(t, book)
        self.assertEqual(t["plan"]["status"], "proposed")
        first, second = t["plan"]["items"]
        self.assertEqual(second["after"], [first["id"]])
        self.assertEqual(first["write"], ["fees.py"])
        self.assertEqual(second["write"], ["retail.py"])

    @unittest.skipUnless(shutil.which("openspec"), "requires local OpenSpec")
    def test_training_changes_satisfy_real_openspec_gate(self):
        app = Engine(self.base / "data")
        self.addCleanup(app.close)
        for change, n in (("add-prices", 2), ("record-price", 1), ("set-price", 1)):
            with self.subTest(change=change):
                key = app.submit(
                    dict(
                        root=str(self.project),
                        mode="analysis",
                        route="manual",
                        goal="Review the example",
                        change=change,
                    )
                )
                t = app.store.get(key)
                scope.begin(t, lambda: None)
                self.assertEqual(len(t["scopeChoice"]["tasks"]), n)
