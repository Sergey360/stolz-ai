"""Synthetic two-project fixture. Never points to a developer checkout."""

import tempfile
import unittest
import uuid
from unittest.mock import patch
from pathlib import Path


def isolate_project_binding(case):
    guard = patch("workbench.scope.unbound", return_value=False)
    guard.start()
    case.addCleanup(guard.stop)


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="aw тест ")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        registry = patch("workbench.resources.DIRECTORY", self.base / "test-claims")
        registry.start()
        self.addCleanup(registry.stop)
        self.root = self.base / "Сервис цен"
        self.notes = self.base / "work"
        self.root.mkdir()
        (self.notes / "личное").mkdir(parents=True)
        self.marker = uuid.uuid4().hex
        (self.notes / "личное" / "дневник.md").write_text(self.marker, "utf-8")
        (self.root / "fees.py").write_text(
            "def price(x):\n    return int(x)\n", "utf-8"
        )
        (self.root / "моя правка.txt").write_text("Не менять", "utf-8")
        # Old engine unit tests use disposable folders with no OpenSpec CLI.
        # Real binding tests use a separate TestCase and never install this double.
        isolate_project_binding(self)
        self.request = dict(
            root=str(self.root),
            note=str(self.notes / "выводы.md"),
            goal="Исправить округление без изменения API и записать итог",
            mode="code",
            write=["fees.py"],
            route="acp",
            skills=[],
        )


class Example(Workspace):
    def test_isolated(self):
        matches = [
            p
            for p in self.base.rglob("*")
            if p.is_file() and self.marker in p.read_text("utf-8")
        ]
        self.assertEqual(matches, [self.notes / "личное" / "дневник.md"])
        self.assertFalse(Path(self.request["note"]).exists())
