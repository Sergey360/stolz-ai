"""INI02. The service must linearize the complete decision, including new root receipts."""

import threading
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.test_initiative_plan import draft, row
from tests.test_runtime import agent
from workbench import initiative_plan as plan, initiative_roots as roots, initiative_store as repo, preferences
from workbench.engine import Engine
from workbench.paths import Block
from workbench.store import schema_level


class Setup(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "state"
        self.root = self.base / "Общий проект"
        self.root.mkdir()
        self.open()
        self.addCleanup(lambda: self.app.close())
        self.project = preferences.describe(self.home, self.root)

    def open(self):
        self.app = Engine(self.home, agent("analysis"), api_variables={})
        self.db = self.app.store.db

    def restart(self):
        self.app.close()
        self.open()

    def single(self, **kw):
        return self.app.submit(dict(dict(root=str(self.root), goal="Single question", mode="analysis",
                                         route="manual"), **kw))

    def make(self, *rows):
        group = repo.create(uuid.uuid4().hex, self.project)
        group["draft"] = draft(*rows)
        repo.save(self.app, group)
        return group

    def current(self, group):
        with self.app.store.mutex:
            return repo.get(self.db, group["id"])

    def approve(self, group):
        decision = dict(token=uuid.uuid4().hex, rev=group["rev"], seal=roots.prepare(self.app, group)[0]["seal"])
        roots.commit(self.app, group, decision)
        return [r["task"] for r in group["plan"]["items"]]


class Approval(Setup):
    def test_one_commit_no_sessions_no_launch_retains_existing(self):
        old = self.single()
        before = self.app.store.get(old)
        group = self.make(row(task=old), row("two", after=["one"]), row("three", selected=False))
        self.assertEqual(len(self.app.store.all()), 1)
        level = schema_level(self.db)
        inspection = roots.prepare(self.app, group)[0]
        self.assertEqual(len(inspection["rows"]), 2)
        self.assertEqual(len(self.app.store.all()), 1)
        self.assertLess(level, 11)
        first, second = self.approve(group)
        self.assertEqual(first, old)
        self.assertEqual(before, self.app.store.get(old))
        self.assertEqual(len(self.app.store.all()), 2)
        fresh = self.app.store.get(second)
        self.assertEqual(fresh["state"], "paused")
        self.assertFalse(fresh.get("session") or fresh.get("feature"))
        self.assertEqual(schema_level(self.db), 11)
        self.restart()
        self.assertEqual(self.current(group)["version"], 1)
        self.assertEqual(repo.membership(self.db, second), (group["id"], "two"))
        other = self.make(row(task=old))
        with self.assertRaisesRegex(plan.Issue, "owner"):
            self.approve(other)

    def test_cross_project_and_external_folders(self):
        other = self.base / "other"
        other.mkdir()
        group = self.make(row(task=self.single(root=str(other))))
        with self.assertRaisesRegex(plan.Issue, "project"):
            self.approve(group)
        for label in ("../escape.txt", "/tmp/file.txt", ".git/config"):
            with self.assertRaises(Block):
                self.make(row(note=label, mode="document"))

    def test_failed_second_root_leaves_no_first_task_card_or_receipt(self):
        group = self.make(row(), row("two"))
        real = self.app.store.write_task
        calls = []

        def write(*args):
            calls.append(args[0]["id"])
            if len(calls) == 2:
                raise RuntimeError("interrupted")
            return real(*args)

        with patch.object(self.app.store, "write_task", side_effect=write):
            with self.assertRaisesRegex(RuntimeError, "interrupted"):
                self.approve(group)
        self.assertFalse(self.app.store.all())
        for table in ("cards", "history", "initiative_members", "initiative_receipts"):
            self.assertFalse(self.db.execute("SELECT 1 FROM " + table).fetchone())
        restored = self.current(group)
        self.assertEqual(restored["version"], 0)
        self.assertEqual(len(self.approve(restored)), 2)

    def test_concurrent_confirmation_and_stale_editor(self):
        group = self.make(row(), row("two"))
        revision = group["rev"]
        key = uuid.uuid4().hex
        seal = roots.prepare(self.app, group)[0]["seal"]
        response = []
        barrier = threading.Barrier(2)

        def click():
            barrier.wait(timeout=5)
            response.append(self.app.initiatives.handle("initiative-approve", dict(
                confirmed=True, id=group["id"], rev=revision, token=key, seal=seal,
            )))

        threads = [threading.Thread(target=click) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(8)
        self.assertEqual(len(response), 2)
        self.assertTrue(all(r.get("version") == 1 for r in response), response)
        self.assertEqual(response[0]["plan"], response[1]["plan"])
        self.assertEqual(len(self.app.store.all()), 2)
        stale = self.app.initiatives.handle("initiative-approve", dict(
            id=group["id"], rev=revision, token=uuid.uuid4().hex, confirmed=True, seal=seal
        ))
        self.assertEqual(stale["error"], "stale")
        self.assertEqual(stale["current"]["plan"], response[0]["plan"])
