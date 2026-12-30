"""Cross-project tests use disposable folders and an isolated CLI protocol peer."""

import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

from gigacode2api.runner import batch_directory
from tests.fixture import Workspace
from tests.test_interaction import peer
from workbench import api_profiles, conversation, directories, native, operations, profile, resources, workspace
from workbench.engine import Engine
from workbench.paths import Block
from workbench.server import details
from workbench.store import schema_level


class Directories(Workspace):
    def setUp(self):
        super().setUp()
        self.projects = self.base / "Папка проектов"
        self.main = self.projects / "Заметки"
        self.sibling = self.projects / "Сервис"
        self.other = self.base / "Другой каталог"
        self.home = self.base / "profile"
        for path in (self.main, self.sibling, self.other):
            path.mkdir(parents=True)
        self.file = self.sibling / "тест.txt"
        self.file.write_text("Старт", "utf-8")
        (self.main / "тест.txt").write_text("Основной", "utf-8")
        (self.other / "тест.txt").write_text("Другой", "utf-8")
        self.app = Engine(self.home, peer("sibling"))
        self.addCleanup(lambda: self.app.close())
        self.rows = [dict(path=str(p), mode="write") for p in (self.projects, self.other)]
        self.label = "@dir1/Сервис/тест.txt"

    def info(self, root=None):
        return workspace.api(self.app, "inspect", dict(root=str(root or self.main)))

    def form(self, root=None):
        cfg = self.info(root)
        return dict(root=cfg["root"], projectKey=cfg["key"], policyVersion=cfg["policy"],
                    directoryRevision=cfg["directoryRevision"], request=uuid.uuid4().hex)

    def save(self, rows=None, **data):
        return workspace.api(self.app, "project-directories", dict(
            data or self.form(), directories=self.rows if rows is None else rows))

    def submit(self, **data):
        args = dict(self.form(), mode="analysis", goal="Изучить соседний проект", route="manual")
        args.update(data)
        return self.app.store.get(self.app.submit(args))

    def direct(self):
        return self.submit(mode="agent", route="auto", trust=self.info()["key"], settingsRevision=0)

    def do(self, t, op, **args):
        return operations.inspect_action(self.home, t, dict(op=op, **args), lambda: None)

    def test_form_retry_policy_and_restart(self):
        first = self.form()
        self.assertLess(schema_level(self.app.store.db), 15)
        result = self.save(**first)
        self.assertEqual(self.save(**first), result)
        self.assertEqual(schema_level(self.app.store.db), 15)
        with self.assertRaises(Block):
            self.save([], **first)
        with self.assertRaises(Block):
            self.save([], **dict(first, request=uuid.uuid4().hex))
        with self.assertRaises(Block):
            self.submit(**first)
        self.assertEqual(self.info(self.sibling)["directories"], [])
        self.app.close()
        self.app = Engine(self.home, peer("sibling"))
        self.assertEqual(self.info()["directories"], result["directories"])
        self.assertEqual(self.submit()["directories"][1]["alias"], "@dir2")
        before = self.form()
        (self.home / "policy.json").write_text(json.dumps({"allowedRoots": [str(self.main)]}), "utf-8")
        with self.assertRaises(Block):
            self.save(**before)
        with self.assertRaises(Block):
            self.submit()
        self.assertNotIn("directories", self.submit(useDirectories=False))

    def test_invalid_folders_and_aliases(self):
        under = self.main / "Внутри"
        under.mkdir()
        for path in [self.main, self.home, self.base, under, self.projects / "..", self.other / "lost"]:
            with self.subTest(path=path), self.assertRaises(Block):
                self.save([dict(path=str(path), mode="read")])
        for path in [self.sibling, self.projects]:
            with self.assertRaises(Block):
                self.save([self.rows[0], dict(path=str(path), mode="read")])
        with self.assertRaises(Block):
            self.submit(directories=self.rows)
        self.save()
        with self.assertRaises(Block):
            self.submit(feature={})
        original = self.submit()
        self.other.rename(self.base / "Было")
        self.other.mkdir()
        with self.assertRaises(Block):
            self.do(original, "list", prefix="@dir2")
        with self.assertRaises(Block):
            self.save()
        self.save(self.rows[:1])
        self.assertEqual(self.save()["directories"][1]["alias"], "@dir3")

    def test_list_read_search_write_and_snapshot(self):
        self.save()
        new = "@dir2/итог.md"
        (self.sibling / "AGENTS.md").write_text("Условия проверки", "utf-8")
        t = self.submit(mode="code", write=[self.label, new])
        self.assertIn("@dir1/Сервис/AGENTS.md", t["rules"])
        self.assertNotIn(str(self.projects), operations.context(self.home, t))
        self.assertNotIn("Другой\"", operations.context(self.home, t))
        self.assertIn(self.label, self.do(t, "list", prefix="@dir1"))
        self.assertNotIn("@dir1/Заметки/тест.txt", self.do(t, "list", prefix="@dir1"))
        self.assertEqual(self.do(t, "read", path="тест.txt")["text"], "Основной")
        self.assertEqual(self.do(t, "read", path=self.label)["text"], "Старт")
        self.assertEqual(self.do(t, "read", path="@dir2/тест.txt")["text"], "Другой")
        self.assertEqual(self.do(t, "search", query="Старт", prefix="@dir1/Сервис")[0][0], self.label)
        for label in ["@dir1/../тест.txt", "@dir1/Заметки/тест.txt", "@dir9/тест.txt",
                      "@dir1/Сервис/.env.txt", "@dir2/.git/config.md", "@dir2//тест.txt"]:
            with self.subTest(label=label), self.assertRaises(Block):
                self.do(t, "read", path=label)
        more = self.projects / "Позже"
        more.mkdir()
        (more / "факт.md").write_text("Новый проект", "utf-8")
        self.assertEqual(self.do(t, "read", path="@dir1/Позже/факт.md")["text"], "Новый проект")
        self.do(t, "write", path=new, text="Итог").apply()
        self.assertEqual((self.other / "итог.md").read_text("utf-8"), "Итог")
        change = self.do(t, "replace", path=self.label, old="Старт", new="Новый текст")
        self.file.write_text("Внешнее", "utf-8")
        with self.assertRaises(Block):
            change.apply()
        with self.assertRaises(Block):
            self.do(t, "write", path=self.label, text="Поздняя запись")
        self.assertEqual(self.file.read_text("utf-8"), "Внешнее")
        (self.sibling / "AGENTS.md").write_text("Другое правило", "utf-8")
        with self.assertRaisesRegex(Block, "AGENTS"):
            profile.validate(self.home, t)

    def test_protected_subproject_and_note(self):
        self.save([dict(self.rows[0], mode="read")])
        t = self.submit()
        self.assertEqual(self.do(t, "read", path=self.label)["text"], "Старт")
        for data in [dict(mode="document", note=str(self.file)), dict(mode="code", write=[self.label])]:
            with self.assertRaises(Block):
                self.submit(**data)
        with self.assertRaisesRegex(Block, "Авто"):
            self.direct()
        self.save()
        for target in ["@dir1/Сервис/AGENTS.md", "@dir1/Сервис/openspec/tasks.md", "@dir1/Заметки/тест.txt"]:
            with self.assertRaises(Block):
                self.submit(mode="code", write=[target])
        (self.home / "policy.json").write_text(json.dumps({"projects": {str(self.sibling): {"requireSpec": True}}}), "utf-8")
        with self.assertRaisesRegex(Block, "OpenSpec"):
            self.submit(mode="code", write=[self.label])
        with self.assertRaisesRegex(Block, "OpenSpec"):
            self.direct()
        self.submit(mode="code", write=["@dir2/тест.txt"])

    def test_link_and_recipient_refused(self):
        self.save()
        t = self.submit()
        recipient = dict(projects={self.form()["projectKey"]: str(self.main)}, base="https://example.test")
        with self.assertRaises(Block):
            api_profiles.grant(self.home, t, recipient)
        recipient["projects"].update(directories.project_paths(t))
        api_profiles.grant(self.home, t, recipient)
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(self.main), str(self.other / "alias"))
        else:
            (self.other / "alias").symlink_to(self.main, target_is_directory=True)
        with self.assertRaises((Block, OSError)):
            self.do(t, "read", path="@dir2/alias/тест.txt")
        self.assertNotIn("@dir2/alias/тест.txt", self.do(t, "list", prefix="@dir2"))

    def test_access_does_not_spread_and_revocation_is_durable(self):
        prior = self.submit()
        self.save()
        with self.assertRaises((Block, OSError)):
            self.do(prior, "read", path=self.label)
        active = self.submit()
        self.app.active[active["id"]] = 1
        with self.assertRaises(Block):
            self.save([])
        self.app.active.clear()
        self.save([])
        self.save()
        with self.assertRaisesRegex(Block, "отключена"):
            profile.validate(self.home, active)
        self.assertTrue(self.file.is_file())
        self.assertEqual(self.app.store.get(prior["id"])["root"], str(self.main))

    def test_network_volume_and_nested_mount(self):
        from workbench import volumes

        with patch.object(volumes, "local_tree", return_value=False), self.assertRaises(Block):
            self.save()
        self.save()
        t = self.submit()
        with patch.object(volumes, "local_tree", return_value=False):
            with self.assertRaises(Block):
                self.do(t, "read", path=self.label)
            with self.assertRaises(Block):
                self.do(t, "list", prefix="@dir1")
            with self.assertRaises(Block):
                self.direct()
        if os.name != "nt":
            with patch.object(volumes, "excluded", return_value={self.sibling}):
                self.assertFalse(volumes.local_tree(self.projects))
                self.assertTrue(volumes.local_tree(self.other))
                with self.assertRaises(Block):
                    self.do(t, "list", prefix="@dir1")

    def test_review_checks_more_specific_agent_policy(self):
        from workbench import teams

        limits = {"agentAllowed": {str(self.projects): ["qwen", "codex"],
                                   str(self.sibling): ["codex"], str(self.main): ["qwen", "codex"]}}
        (self.home / "policy.json").write_text(json.dumps(limits), "utf-8")
        self.save(self.rows[:1])
        task = self.submit()
        task.update(route="cli", team=dict(project=self.form()["projectKey"],
                    roles={"reviewer": {"connection": "qwen"}}))
        directories.check_recipient(profile.policy(self.home)[0], task, "codex")
        with patch("workbench.teams.active"), patch("workbench.teams.resolve") as resolve:
            with self.assertRaisesRegex(Block, "вложенного"):
                teams.grant(self.app, task, "reviewer")
            resolve.assert_not_called()

    def test_handoff_cannot_extend_access_to_an_excluded_sibling(self):
        from tests.managed_peer import Peer
        from workbench import handoff

        limits = {"agentAllowed": {str(self.projects): ["codex"], str(self.main): ["codex"],
                                   str(self.sibling): ["qwen"]}}
        (self.home / "policy.json").write_text(json.dumps(limits), "utf-8")
        self.save(self.rows[:1])
        task = self.submit(route="cli", connectionId="gigacode", settingsRevision=0)
        self.app.control(task["id"], "pause")
        t = self.app.store.get(task["id"])
        external = Peer()
        with external.installed():
            cfg = self.app.providers.adapters["codex"].catalog()["profile"]
            data = dict(id=t["id"], revision=t["revision"], generation=t["generation"],
                        choice=dict(author=dict(connection="codex", agentProfile=cfg)))
            with self.assertRaisesRegex(Block, "вложенного"):
                handoff.handle(self.app, "handoff-preview", data)
            self.assertFalse(external.sent)

    def test_resource_overlap_and_unknown(self):
        self.save(self.rows[:1])
        t = self.direct()
        dependent = profile.create(self.home, dict(root=str(self.sibling), mode="analysis", route="manual", goal="read"))
        independent = profile.create(self.home, dict(root=str(self.other), mode="analysis", route="manual", goal="read"))
        claimed = resources.acquire(t, self.home, hold=True)
        self.assertTrue(claimed)
        try:
            self.assertIsNone(resources.acquire(dependent))
            other = resources.acquire(independent)
            self.assertTrue(other)
            resources.release(other)
        finally:
            resources.release(claimed)
        t["nativePending"] = dict(stage="verify")
        self.save([])
        resources.release_owner(self.home, t)
        self.assertIsNone(resources.acquire(dependent))
        t.update(nativePending=None, state="done")
        resources.release_owner(self.home, t)
        free = resources.acquire(dependent)
        self.assertTrue(free)
        resources.release(free)

    def test_native_first_and_resume(self):
        self.save()
        k = self.direct()["id"]
        self.app.drive(k)
        first = self.app.store.get(k)
        self.assertEqual(first["state"], "review", first["reason"])
        self.assertEqual(self.file.read_text("utf-8"), "Первый")
        conversation.enqueue(self.app, dict(id=k, revision=1, text="Продолжай", token=uuid.uuid4().hex))
        self.app.drive(k)
        final = self.app.store.get(k)
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(final["session"], first["session"])
        self.assertEqual(self.file.read_text("utf-8"), "Второй")

    def test_apply_to_existing_dialog(self):
        k = self.direct()["id"]
        self.app.drive(k)
        before = self.app.store.get(k)
        self.assertEqual(before["state"], "review", before["reason"])
        self.save()
        change = dict(self.form(), id=k, generation=before["generation"], revision=before["revision"])
        with self.assertRaises(Block):
            directories.apply(self.app, dict(change, generation=1000))
        self.app.active[k] = 1
        with self.assertRaises(Block):
            directories.apply(self.app, change)
        self.app.active.clear()
        self.assertEqual(directories.apply(self.app, change), directories.apply(self.app, change))
        self.assertNotIn("grant", str(details(self.app, k)["directories"]))
        conversation.enqueue(self.app, dict(id=k, revision=1, text="Добавил позже", token=uuid.uuid4().hex))
        self.app.drive(k)
        final = self.app.store.get(k)
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(final["session"], before["session"])
        self.assertEqual(final["root"], before["root"])
        self.assertEqual(self.file.read_text("utf-8"), "Второй")

    def test_old_cli_and_unsafe_argv(self):
        self.save()
        self.app.argv = peer("old-client")
        k = self.direct()["id"]
        self.app.drive(k)
        t = self.app.store.get(k)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("не подтвердил поддержку", t["reason"])
        self.assertIsNone(t["session"])
        self.assertFalse(t.get("nativePending"))
        for path in [r"C:\a & b", r"C:\%PATH%", r"C:\foo!d!", "D:/a|b", "D:/a\nb", "D:/../a"]:
            self.assertFalse(batch_directory(["gigacode.cmd", "--add-dir", path], 2))
        self.assertTrue(batch_directory(["gigacode.cmd", "--add-dir", r"D:\Мои проекты"], 2))
        self.assertFalse(batch_directory(["another.cmd", "--add-dir", r"D:\Мои проекты"], 2))
        with patch("workbench.native.run", return_value=(0, b"   --add-dir  [array]")):
            self.assertEqual(native.directory_args(["exe"], self.rows, lambda: None)[0], "--add-dir")
            with self.assertRaises(Block):
                native.directory_args(["exe"], [dict(path="ambiguous,path", mode="write")], lambda: None)
