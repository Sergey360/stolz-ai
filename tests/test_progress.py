"""Checkbox synchronization is an explicit action with its own recoverable receipt."""

import json
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from workbench import progress, scope, workspace
from workbench.engine import Engine
from workbench.operations import check_snapshot
from workbench.paths import Block, commit


class Progress(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / "profile"
        self.root = base / "example"
        self.base = fixture(self.root, 2)
        self.file = self.base / "tasks.md"
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())
        for mock in (
            structured_gate(),
            verify_gate(),
            patch("workbench.resources.DIRECTORY", base / "user"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def start(self, allow=True):
        if allow:
            (self.home / "policy.json").write_text(
                json.dumps({"progressRoots": [str(self.root)]})
            )
        self.key = self.app.submit(
            dict(
                root=str(self.root),
                goal="Change prices",
                mode="code",
                route="manual",
                write=["fees.py"],
                change="add-prices",
            )
        )
        self.app.drive(
            self.key, dict(op="read", path="openspec/changes/add-prices/tasks.md")
        )
        self.app.drive(
            self.key, dict(op="replace", path="fees.py", old="int(x)", new="round(x)")
        )
        self.app.drive(self.key, dict(op="finish", text="Rounded"))
        t = self.task()
        self.assertEqual(t["state"], "review", t["reason"])
        self.app.control(
            self.key,
            "accept",
            revision=t["revision"],
            expected=t["proofs"][-1]["snapshot"],
        )
        t = self.task()
        self.assertEqual(t["state"], "done")
        coverage = workspace.coverage(self.app, dict(id=self.key))
        self.assertEqual(coverage["canMark"], allow)
        self.assertEqual(len(coverage["confirmed"]), 2)
        return self.request(coverage["tasks"][1]["id"], coverage["files"])

    def task(self):
        return self.app.store.get(self.key)

    def request(self, key, files=None):
        t = self.task()
        return dict(
            id=self.key,
            task=key,
            confirmed=True,
            request=uuid.uuid4().hex,
            snapshot=t["proofs"][-1]["snapshot"],
            revision=t["revision"],
            generation=t["generation"],
            files=files,
        )

    def test_note_alias_cannot_edit_the_task_plan(self):
        with self.assertRaisesRegex(Block, "OpenSpec"):
            self.app.submit(
                dict(
                    root=str(self.root),
                    goal="note",
                    mode="document",
                    route="manual",
                    note=str(self.file),
                    change="add-prices",
                )
            )

    def test_feature_index_allows_only_verified_progress_marks(self):
        import shutil
        from workbench.features import git
        from workbench.integration import review_index
        from unittest.mock import patch as replace

        git(self.root, "init", "--initial-branch=dev")
        git(self.root, "add", "--", "fees.py", "openspec")
        git(
            self.root,
            "-c",
            "user.name=Training",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-m",
            "Training",
        )
        sha = git(self.root, "rev-parse", "HEAD").decode().strip()
        (self.home / "policy.json").write_text(
            json.dumps({"progressRoots": [str(self.root)]})
        )
        self.key = self.app.submit(
            dict(
                root=str(self.root),
                goal="Change prices",
                mode="code",
                route="manual",
                write=["fees.py"],
                feature=dict(name="course", sha=sha),
                change="add-prices",
            )
        )
        self.app.drive(
            self.key, dict(op="replace", path="fees.py", old="int(x)", new="round(x)")
        )
        self.app.drive(self.key, dict(op="finish", text="Rounded"))
        t = self.task()
        self.app.control(
            self.key,
            "accept",
            revision=t["revision"],
            expected=t["proofs"][-1]["snapshot"],
        )
        for i in range(2):
            book = scope.index(self.task())
            key = list(book["tasks"])[i]
            progress.synchronize(self.app, self.request(key, book["files"]))
        t = self.task()
        label = scope.task_label(t)
        root = Path(t["root"])
        git(root, "add", "--", "fees.py", label)
        if not shutil.which("openspec"):
            stub = replace(
                "workbench.integration.spec_gate", return_value={"remaining": 0}
            )
            stub.start()
            self.addCleanup(stub.stop)
        result = review_index(self.home, t)
        self.assertEqual(result["paths"], ["fees.py", label])
        self.assertFalse(result["published"])
        t["syncHistory"].pop(0)
        with self.assertRaisesRegex(Block, "вне подтверждённых"):
            review_index(self.home, t)
        other = root / label
        other.write_text(other.read_text("utf-8").replace("[x]", "[X]", 1), "utf-8")
        git(root, "add", "--", label)
        with self.assertRaisesRegex(Block, "tasks.md"):
            review_index(self.home, self.task())

    def test_explicit_one_mark_without_reset(self):
        self.file.write_bytes(
            b"```markdown\r\n- [ ] example only\r\n```\r\n" + self.file.read_bytes()
        )
        req = self.start()
        self.assertEqual(len(scope.index(self.task())["tasks"]), 2)
        with self.assertRaises(Block):
            progress.synchronize(self.app, {**req, "confirmed": False})
        proof = self.task()["proofs"][-1]
        with patch("workbench.progress.commit", wraps=commit) as publish:
            note = progress.synchronize(self.app, req)
            self.assertEqual(progress.synchronize(self.app, req), note)
            self.assertEqual(publish.call_count, 1)
        self.assertEqual(note["outcome"], "marked")
        t = self.task()
        check_snapshot(t)
        self.assertEqual(t["proofs"][-1], proof)
        self.assertEqual(
            [x["done"] for x in scope.index(t)["tasks"].values()], [False, True]
        )
        self.assertIn(b"- [ ] example only\r\n", self.file.read_bytes())

    def test_default_no_writes(self):
        req = self.start(False)
        with self.assertRaisesRegex(Block, "разрешённый проект"):
            progress.synchronize(self.app, req)
        self.assertTrue(self.task()["proofs"])

    def test_external_progress_not_evidence_or_scope_change(self):
        req = self.start()
        original = self.file.read_text("utf-8")
        self.file.write_text(original.replace("[ ]", "[X]", 1), "utf-8")
        check_snapshot(self.task())
        with self.assertRaisesRegex(Block, "изменился"):
            progress.synchronize(self.app, req)
        self.file.write_text(original.replace("DoD", "Changed", 1), "utf-8")
        with self.assertRaises(Block):
            check_snapshot(self.task())
        data = workspace.coverage(self.app, dict(id=self.key))
        self.assertFalse(data["canMark"])
        self.assertFalse(data["confirmed"])

    def test_lost_receipt_no_replay_after_restart(self):
        req = self.start()

        def lost(*args):
            commit(*args)
            raise OSError("Uncertain outcome")

        with patch("workbench.progress.commit", side_effect=lost):
            with self.assertRaises(OSError):
                progress.synchronize(self.app, req)
        self.app.close()
        self.app = Engine(self.home)
        t = self.task()
        with patch(
            "workbench.progress.commit", side_effect=AssertionError("Must not replay")
        ):
            with self.assertRaises(Block):
                progress.synchronize(self.app, req)
            with self.assertRaises(Block):
                self.app.control(self.key, "delete")
            with self.assertRaises(Block):
                self.app.idle()
            probe = self.request(req["task"])
            note = progress.synchronize(
                self.app, dict(probe, inspect=True, intent=t["syncIntent"]["nonce"])
            )
        self.assertEqual(note["outcome"], "marked")
        self.assertFalse(self.task().get("syncIntent"))
        self.app.idle()

    def test_marked_unverified_input_does_not_skip(self):
        text = self.file.read_text("utf-8").replace("[ ]", "[X]", 1)
        self.file.write_text(text, "utf-8")
        book = scope.index(dict(change="add-prices", root=str(self.root)))
        both = list(book["tasks"])
        key = self.app.submit(
            dict(
                root=str(self.root),
                goal="Check",
                mode="analysis",
                route="manual",
                change="add-prices",
                scope=dict(tasks=both),
            )
        )
        self.app.drive(key, dict(op="read", path="fees.py"))
        coverage = workspace.coverage(self.app, dict(id=key))
        self.assertTrue(coverage["tasks"][0]["done"])
        self.assertFalse(coverage["confirmed"])
        self.assertEqual(len(coverage["outcomes"]), 2)
