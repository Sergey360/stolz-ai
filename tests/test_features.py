import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench.engine import Engine
from workbench import features, resources
from workbench.features import git, project_info
from workbench.parallel import example_repo, exercise
from workbench.runner import Block, Login
from workbench.server import Server, api
from tests.test_runtime import agent
from tests.fixture import isolate_project_binding


def wait_for(predicate, seconds=30):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if predicate():
            return
        time.sleep(0.04)
    raise AssertionError("timed out waiting for fixture state")


class FeatureTests(unittest.TestCase):
    def setUp(self):
        isolate_project_binding(self)
        tmp = tempfile.TemporaryDirectory(prefix="aw feature ")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        registry = patch("workbench.resources.DIRECTORY", self.base / "test-claims")
        registry.start()
        self.addCleanup(registry.stop)
        self.source = self.base / "Расчёт"
        example_repo(self.source)
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("slow"))
        self.addCleanup(lambda: self.app.close())
        self.sha = git(self.source, "rev-parse", "HEAD").decode().strip()
        self.note = self.base / "work"
        self.note.mkdir()

    def data(self, name="one", **kw):
        return dict(
            dict(
                root=str(self.source),
                goal="Изменить цену",
                mode="code",
                route="cli",
                feature=dict(name=name, sha=self.sha),
                write=["price.py"],
            ),
            **kw,
        )

    def job(self, name="one", **kw):
        return self.app.submit(self.data(name, **kw))

    def restart(self):
        self.app.close()
        self.app = Engine(self.home, agent("slow"))

    def get(self, k):
        return self.app.store.get(k)

    def rules(self, **config):
        (self.home / "policy.json").write_text(
            json.dumps({"projects": {str(self.source): config}})
        )

    def test_profile_and_hooks(self):
        self.assertEqual(project_info(self.home, self.source)["stage"], "local")
        self.rules(owner="n8n", base="dev", project="example/test", stage="mr")
        self.assertEqual(project_info(self.home, self.source)["owner"], "n8n")
        for p in (
            {"owner": "auto"},
            {"stage": "push"},
            {"stage": "release"},
            {"handoff": "pending"},
            {"base": "../master"},
        ):
            self.rules(**p)
            with self.assertRaises(Block):
                self.job()
        self.rules()
        hook = self.source / ".git" / "hooks" / "post-checkout"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("exit 1")
        with self.assertRaisesRegex(Block, "хук"):
            self.job()
        self.assertFalse(self.app.store.features())

    def test_bad_request_does_not_consume_branch(self):
        with self.assertRaises(Block):
            self.job(write=[])
        self.assertFalse(self.app.store.features())
        self.assertIsNone(
            git(
                self.source,
                "show-ref",
                "--verify",
                "--quiet",
                "refs/heads/aw/one",
                optional=True,
            )
        )

    def test_replaced_directory_blocks_only_its_owner(self):
        a = self.job(route="manual")
        b = self.job("two", route="manual")
        root = Path(self.get(a)["root"])
        root.rename(root.with_name("preserved"))
        root.mkdir()
        (root / "price.py").write_text("outside")
        action = dict(op="write", path="price.py", text="price = 7\n")
        with self.assertRaises(Block):
            self.app.drive(a, action)
        self.app.drive(b, action)
        self.assertEqual((root / "price.py").read_text(), "outside")
        self.assertEqual(
            (Path(self.get(b)["root"]) / "price.py").read_text(), "price = 7\n"
        )

    def test_interrupted_registration_states_are_never_reused(self):
        for i, stage in enumerate(("branch", "registration")):
            name = "test-" + str(i)

            def partial(src, *args, **kw):
                if args[:2] == ("worktree", "add"):
                    if stage == "branch":
                        git(src, "branch", "aw/" + name, self.sha)
                    else:
                        git(src, *args, **kw)
                        Path(args[-2]).rename(self.base / "saved")
                    raise SystemExit
                return git(src, *args, **kw)

            with (
                patch("workbench.features.git", side_effect=partial),
                self.assertRaises(SystemExit),
            ):
                self.job(name)
            self.restart()
            phase, info = next(
                (p, f)
                for p, f in self.app.store.features()
                if f["branch"] == "aw/" + name
            )
            self.assertEqual(phase, "inspect")
            self.assertFalse(info["observed"]["folder"])
            self.assertEqual(info["observed"]["registered"], stage == "registration")
            with self.assertRaises(Block):
                self.job(name)

    def test_crash_in_transit(self):
        k = self.job()
        self.app.control(k, "cancel")

        def partial(src, *args, **kw):
            if args[:2] == ("worktree", "remove"):
                raise SystemExit
            return git(src, *args, **kw)

        with (
            patch("workbench.features.git", side_effect=partial),
            self.assertRaises(SystemExit),
        ):
            self.app.control(k, "releaseTree", revision=1)
        self.restart()
        phase, info = self.app.store.features()[0]
        self.assertEqual(phase, "inspect")
        self.assertTrue(info["observed"]["registered"])
        self.assertEqual(
            (Path(info["archive"]) / "price.py").read_text(), "price = 0\n"
        )

    def test_tree_base_and_index(self):
        git(self.source, "add", "local.txt")
        prior = git(self.source, "diff", "--cached")
        with self.assertRaises(Block):
            self.job(feature=dict(name="stale", sha="0" * 40))
        k = self.job()
        t = self.get(k)
        root = Path(t["root"])
        self.assertFalse((root / "local.txt").exists())
        self.assertEqual(git(root, "branch", "--show-current").strip(), b"aw/one")
        self.assertEqual(git(self.source, "diff", "--cached"), prior)
        with self.assertRaisesRegex(Block, "занята"):
            self.job()
        with patch("workbench.features.uuid.uuid4") as generate:
            generate.return_value.hex = root.name
            with self.assertRaisesRegex(Block, "занята"):
                self.job("two")
        self.assertEqual((self.source / "price.py").read_text(), "price = 0\n")

    def test_branch_swap_stops_before_mutation(self):
        k = self.job(route="manual")
        root = Path(self.get(k)["root"])
        git(root, "switch", "-c", "another")
        with self.assertRaises(Block):
            self.app.drive(k, dict(op="write", path="price.py", text="price = 3"))
        self.assertEqual(self.get(k)["state"], "blocked")
        self.assertEqual((root / "price.py").read_text(), "price = 0\n")

    def test_exact_index(self):
        k = self.job(route="manual")
        self.app.drive(k, dict(op="write", path="price.py", text="price = 5\n"))
        self.app.drive(k, dict(op="finish", text="готово"))
        t = self.get(k)
        self.app.control(
            k, "accept", revision=t["revision"], expected=t["proofs"][-1]["snapshot"]
        )
        root = Path(t["root"])
        with Server(self.app) as srv:

            def check():
                return api(srv, "check-index", {"id": k})

            with self.assertRaises(Block):
                check()
            git(root, "add", "--", "price.py")
            result = check()
            self.assertEqual(result["paths"], ["price.py"])
            self.assertFalse(result["published"])
            (root / "other.py").write_text("extra")
            git(root, "add", "--", "other.py")
            with self.assertRaisesRegex(Block, "Посторонняя"):
                check()
            git(root, "restore", "--staged", "--", "other.py")
            (root / "other.py").unlink()
            git(
                self.source,
                "-c",
                "user.name=AW",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgSign=false",
                "commit",
                "--allow-empty",
                "-m",
                "new base",
            )
            with self.assertRaisesRegex(Block, "База"):
                check()

    def test_index_changes_and_returns_to_start(self):
        k = self.job(route="manual")
        self.app.drive(k, dict(op="write", path="price.py", text="price = 5\n"))
        self.app.drive(k, dict(op="finish", text="готово"))
        t = self.get(k)
        self.app.control(
            k, "accept", revision=t["revision"], expected=t["proofs"][-1]["snapshot"]
        )

        def swap(root, *args, **kw):
            if args[0] in ("diff-index", "diff-tree"):
                git(root, "add", "--", "price.py")
            value = git(root, *args, **kw)
            if args[:2] == ("ls-files", "-v"):
                git(root, "restore", "--staged", "--", "price.py")
            return value

        with (
            Server(self.app) as srv,
            patch("workbench.integration.git", side_effect=swap),
        ):
            with self.assertRaises(Block):
                api(srv, "check-index", {"id": k})

    def test_file_changes_only_during_blob_comparison(self):
        k = self.job(route="manual")
        self.app.drive(k, dict(op="write", path="price.py", text="price = 5\n"))
        self.app.drive(k, dict(op="finish", text="готово"))
        t = self.get(k)
        self.app.control(
            k, "accept", revision=t["revision"], expected=t["proofs"][-1]["snapshot"]
        )
        root = Path(t["root"])
        file = root / "price.py"
        accepted = file.read_bytes()
        file.write_bytes(b"price = 7\n")
        git(root, "add", "--", "price.py")
        file.write_bytes(accepted)

        def swap(task, label):
            file.write_bytes(b"price = 7\n")
            git(root, "add", "--", "price.py")
            return file.read_text()

        def restore(root, *args, **kw):
            data = git(root, *args, **kw)
            if args[:2] == ("ls-files", "-v"):
                file.write_bytes(accepted)
            return data

        with (
            Server(self.app) as srv,
            patch("workbench.integration.git", side_effect=restore),
            patch("workbench.integration.fetch", side_effect=swap),
        ):
            with self.assertRaisesRegex(Block, "изменился после приёмки"):
                api(srv, "check-index", {"id": k})

    def test_cleanup_preserves_unknown_and_new_commit(self):
        k = self.job()
        self.app.control(k, "cancel")
        root = Path(self.get(k)["root"])
        path = root / "hidden.tmp"
        path.write_text("keep")
        with self.assertRaises(Block):
            self.app.control(k, "releaseTree", revision=1)
        self.assertEqual(path.read_text(), "keep")
        git(root, "add", "hidden.tmp")
        git(
            root,
            "-c",
            "user.name=AW",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-m",
            "local",
        )
        with self.assertRaises(Block):
            self.app.control(k, "releaseTree", revision=1)
        self.assertTrue(path.exists())

    def test_same_git_lock_and_lost_create(self):
        info = project_info(self.home, self.source)
        second = Engine(self.base / "other")
        self.addCleanup(second.close)
        with features.repo_lock(info), self.assertRaises(Block):
            second.submit(self.data())
        with (
            patch("workbench.features.registration", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.job()
        phase, info = self.app.store.features()[0]
        self.assertEqual(phase, "creating")
        self.restart()
        phase, info = self.app.store.features()[0]
        self.assertEqual(phase, "inspect")
        self.assertTrue(all(info["observed"].values()))
        self.assertTrue(Path(info["path"]).is_dir())
        with self.assertRaises(Block):
            self.job()

    def test_lost_release(self):
        k = self.job()
        self.app.control(k, "cancel")
        with (
            patch.object(self.app.store, "save", side_effect=SystemExit),
            self.assertRaises(SystemExit),
        ):
            self.app.control(k, "releaseTree", revision=1)
        self.restart()
        self.assertFalse(self.app.store.features())
        self.assertTrue(self.get(k)["released"])
        self.assertTrue(Path(self.get(k)["archive"]).is_dir())
        self.assertFalse(Path(self.get(k)["root"]).exists())
        self.assertEqual(
            git(self.source, "rev-parse", "aw/one").decode().strip(), self.sha
        )

    def test_late_ignored_file_survives(self):
        k = self.job()
        self.app.control(k, "cancel")
        root = Path(self.get(k)["root"])

        exclude = self.source / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text("late.tmp\n")

        def late(src, *args, **kw):
            if args[:2] == ("worktree", "move"):
                (root / "late.tmp").write_text("keep")
            return git(src, *args, **kw)

        with patch("workbench.features.git", side_effect=late):
            self.app.control(k, "releaseTree", revision=1)
        t = self.get(k)
        self.assertEqual((Path(t["archive"]) / "late.tmp").read_text(), "keep")
        self.assertNotIn(b"aw/one", git(self.source, "worktree", "list", "--porcelain"))

    def test_parallel_peer(self):
        result = exercise(self.home)
        self.assertEqual(result["workers"], 2)
        self.assertTrue(result["separateSessions"])
        self.assertEqual(result["restarts"], [0, 0])

    def test_same_id_cannot_cross_features(self):
        a = self.job()
        b = self.job("beta")
        self.app.configure(2)
        sid = "b44bcf32-c3e0-4b9b-a420-261ff3cce4e1"

        def fake(argv, cwd, prompt, check, timeout, previous, *, observe=None):
            return (
                sid,
                json.dumps(
                    dict(op="finish", text="готово")
                    if previous
                    else dict(op="write", path="price.py", text="price = 2\n")
                ),
            )

        with patch("workbench.giga.cli_turn", side_effect=fake):
            self.app.start()
            wait_for(
                lambda: {self.get(k)["state"] for k in (a, b)} == {"blocked", "review"}
            )
        for key in (a, b):
            t = self.get(key)
            content = (Path(t["root"]) / "price.py").read_text()
            if t["state"] == "blocked":
                self.assertIn("другой задаче", t["reason"])
                self.assertEqual(content, "price = 0\n")
                self.assertIsNone(t["session"])
            else:
                self.assertEqual(content, "price = 2\n")
                self.assertEqual(t["session"], sid)

    def test_live_revocation(self):
        start = Engine.start

        def revoke(engine):
            (self.home / "policy.json").write_text('{"disabled":["cli"]}')
            start(engine)

        with (
            patch.object(Engine, "start", revoke),
            patch("workbench.giga.cli_turn") as send,
        ):
            with self.assertRaises(Block):
                exercise(self.home, True, agent("slow"))
            send.assert_not_called()

    def test_waiter_does_not_consume_slot(self):
        note = str(self.note / "log.md")
        a = self.job("alpha", note=note)
        b = self.job("beta", note=note)
        c = self.job("gamma")
        self.app.configure(2)
        self.app.start()
        wait_for(lambda: set(self.app.active) == {a, c})
        self.assertEqual(self.get(b)["steps"], 0)
        self.assertIn("заметка", self.app.waiting[b])
        self.app.configure(1)
        self.app.control(a, "pause")
        wait_for(lambda: a not in self.app.active)
        self.assertEqual(self.get(c)["state"], "running")
        Path(note).write_text("external")
        self.app.control(c, "cancel")
        wait_for(lambda: self.get(b)["state"] == "blocked")
        self.assertEqual(Path(note).read_text(), "external")
        self.restart()
        self.assertEqual(self.get(a)["state"], "paused")
        self.assertEqual(self.get(c)["state"], "cancelled")
        self.assertEqual(self.app.limits()[0], 1)

    def test_ancestor_and_shared_build(self):
        a = dict(
            root=str(self.source), note="", check="", feature=dict(resources=["dist"])
        )
        original = resources.acquire(a)
        self.assertIsNotNone(original)
        try:
            for b in (
                dict(root=str(self.source / ".git"), note="", check=""),
                dict(
                    root=str(self.note), note=str(self.source / "local.txt"), check=""
                ),
                dict(a, root=str(self.note)),
            ):
                self.assertIsNone(resources.acquire(b))
        finally:
            resources.release(original)

    def test_login_persisted_no_second_start(self):
        a = self.job()
        b = self.job("two")
        self.app.configure(2)
        with patch("workbench.giga.cli_turn", side_effect=Login("Вход")) as call:
            self.app.start()
            wait_for(lambda: self.app.login)
            self.restart()
            self.app.start()
            time.sleep(0.3)
            self.assertEqual(call.call_count, 1)
            self.assertEqual(self.get(a)["steps"] + self.get(b)["steps"], 1)
            self.app.control(b, "cancel")
            self.app.control(a, "pause")
            self.app.signed_in()
            self.assertFalse(self.app.login)
            self.assertEqual(call.call_count, 1)

    def test_persistent_capacity(self):
        with Server(self.app) as srv:
            self.assertEqual(api(srv, "state", {})["workers"], 1)
            with self.assertRaises(Block):
                api(srv, "workers", {"count": 3})
            api(srv, "workers", {"count": 2})
        self.restart()
        self.assertEqual(self.app.limits(), (2, 2))
