"""NEW01–NEW10: the service journal, not a second implementation of the wizard."""

import json
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.test_bootstrap_archive import compressed
from tests.test_bootstrap_git import Response, local_git, repository
from tests.test_models import executable
from workbench import bootstrap_archive, bootstrap_git, bootstrap_net, bootstrap_paths, bootstrap_tools
from workbench.engine import Engine
from workbench.preferences import groups


class Interrupted(Exception):
    pass


class Projects(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.base / "state"
        self.place = self.base / "новый каталог" / "документы"
        self.open()
        self.addCleanup(lambda: self.app.close())

    def open(self):
        self.app = Engine(self.home, executable("readiness"), api_variables={})
        self.bs = self.app.bootstrap

    def restart(self):
        self.app.close()
        self.open()

    def plan(self, **kw):
        return self.bs.handle("bootstrap-plan", dict(
            dict(name="notes", parent=str(self.place), request=uuid.uuid4().hex), **kw
        ))

    def act(self, job, op="run", **kw):
        return self.bs.handle("bootstrap-action", dict(id=job["id"], revision=job["revision"],
                                                      action=op, confirmed=True, **kw))

    def status(self, job):
        return self.bs.handle("bootstrap-status", dict(id=job["id"]))

    def test_create_offline_then_existing_and_replay(self):
        with patch("workbench.bootstrap_git.program", side_effect=AssertionError), patch(
                "subprocess.Popen", side_effect=AssertionError):
            key = uuid.uuid4().hex
            job = self.plan(request=key)
            self.assertEqual(self.plan(request=key)["id"], job["id"])
            self.assertEqual(len(job["missing"]), 3)
            self.assertFalse(self.place.exists())
            new = self.act(job)
            self.assertEqual(new["state"], "ready", new)
            self.assertEqual(list(Path(new["root"]).iterdir()), [])
            self.assertEqual(self.act(job)["project"], new["project"])
            self.assertEqual(len(groups(self.app.store)["projects"]), 1)
            self.assertEqual(self.plan()["error"], "existing")
            self.assertFalse(self.app.store.all())

    def test_permission_and_replaced_parent(self):
        self.place.mkdir(parents=True)
        job = self.plan()
        self.place.rename(self.place.with_name("old"))
        self.place.mkdir()
        self.assertIn("redirected", self.act(job).values())
        self.assertFalse((self.place / "notes").exists())
        (self.home / "policy.json").write_text(json.dumps({"allowedRoots": []}))
        self.assertEqual(self.plan()["error"], "policy")
        self.assertEqual(self.act(job)["error"], "stale")

    def test_no_git_blocks_only_explicit_git(self):
        with patch("workbench.bootstrap_git.program", return_value=None):
            job = self.plan(git="local")
            self.assertFalse(job["gitAvailable"])
            self.assertEqual(self.act(job)["error"], "noGit")
            self.assertFalse(self.place.exists())
            self.assertEqual(self.act(self.plan())["state"], "ready")

    def test_registered_folder_is_final_even_if_reply_is_lost(self):
        for chosen in (True, False):
            plan = self.plan(spec=chosen, name="spec" if chosen else "plain")
            register = self.bs.register

            def finish(item):
                register(item)
                raise Interrupted()

            with patch.object(self.bs, "register", side_effect=finish), self.assertRaises(Interrupted):
                self.act(plan)
            self.restart()
            latest = self.status(plan)
            self.assertIn("register", latest["done"])
            self.assertEqual(latest["state"], "setup" if chosen else "ready")
            self.assertEqual(len(self.bs.defaults()["pending"]), 1)

    def test_interruption_after_mkdir_resumes_once(self):
        plan = self.plan()
        with patch.object(self.bs, "register", side_effect=Interrupted):
            with self.assertRaises(Interrupted):
                self.act(plan)
        saved = self.place / "notes" / "keep.md"
        saved.write_text("owner")
        self.restart()
        job = self.status(plan)
        self.assertEqual(job["state"], "paused")
        first, second = [], []
        entered, release = threading.Event(), threading.Event()
        real = self.bs.register

        def pause(item):
            entered.set()
            release.wait(5)
            real(item)

        with patch.object(self.bs, "register", side_effect=pause):
            worker = threading.Thread(target=lambda: first.append(self.act(job)))
            worker.start()
            self.assertTrue(entered.wait(4))
            second.append(self.act(job))
            release.set()
            worker.join(6)
        self.assertEqual(first[0]["state"], "ready", first)
        self.assertEqual(second[0]["error"], "busy")
        self.assertEqual(saved.read_text(), "owner")
        self.assertEqual(len(groups(self.app.store)["projects"]), 1)

    def test_import_never_executes_and_preserves_placement(self):
        src = self.base / "hello.zip"
        src.write_bytes(compressed([("hello-main/AGENTS.md", b"no authority"), ("hello-main/install.cmd", b"ignored"),
                                    ("hello-main/.agents/skills/git/SKILL.md", b"do not execute")]).getvalue())
        job = self.plan(name="", source=str(src))
        with patch("subprocess.Popen", side_effect=AssertionError):
            staged = self.act(job)
            self.assertEqual(staged["state"], "trust", staged)
            self.assertEqual(self.act(staged)["error"], "trust")
            self.assertFalse(Path(staged["root"]).exists())
            self.assertFalse(groups(self.app.store)["projects"])
            with patch.object(self.bs, "register", side_effect=Interrupted):
                with self.assertRaises(Interrupted):
                    self.act(staged, trust=True)
            self.restart()
            with patch.object(bootstrap_archive, "unpack", side_effect=AssertionError):
                latest = self.act(self.status(job))
                self.assertEqual(latest["state"], "ready", latest)
                self.assertTrue((Path(latest["root"]) / "install.cmd").is_file())
                self.assertFalse(self.app.store.all())

    def test_signed_link_is_ephemeral_and_no_repeat_after_receive(self):
        url = "https://download.invalid/archive.zip?secret=only_here"
        planned = self.plan(name="", source=url)
        self.assertNotIn("only_here", json.dumps(self.bs.records()))
        blob = compressed([("main/foo", b"ok")]).getvalue()
        with patch.object(bootstrap_net, "exchange", return_value=Response(blob)) as get:
            review = self.act(planned)
            self.assertEqual(review["state"], "trust", review)
            self.restart()
            fresh = self.status(review)
            self.assertEqual(self.act(fresh, trust=True)["state"], "ready")
            self.assertEqual(get.call_count, 1)
        self.assertNotIn("only_here", json.dumps(self.bs.records()))

    def test_origin_requires_separate_history_acknowledgment(self):
        src = repository(self.base / "source")
        job = self.plan(git="origin", origin=str(src))
        self.assertEqual(self.act(job)["error"], "inspectFirst")
        inspected = self.act(job, "inspect")
        self.assertTrue(inspected["authority"]["history"])
        self.assertEqual(self.act(inspected)["error"], "history")
        ready = self.act(inspected, linkOnly=True)
        self.assertEqual(ready["state"], "ready", ready)
        self.assertEqual(local_git(ready["root"], "remote", "get-url", "origin"), str(src))
        self.assertFalse((Path(ready["root"]) / "readme.md").exists())

    def test_clone_is_the_only_git_source_operation(self):
        src = repository(self.base / "prices")
        job = self.plan(name="", localGit=True, source=str(src))
        with patch.object(bootstrap_git, "init", side_effect=AssertionError):
            stage = self.act(job)
            self.assertEqual(stage["state"], "trust", stage)
            result = self.act(stage, trust=True)
            self.assertEqual(result["state"], "ready", result)
            self.assertEqual(local_git(result["root"], "rev-list", "--count", "HEAD"), "2")
            self.assertEqual(Path(result["root"]).name, "prices")

    def test_resume_between_filesystem_change_and_receipt(self):
        src = repository(self.base / "prices")
        for step in ("folder", "init", "attach", "place"):
            with self.subTest(step=step):
                if step == "place":
                    job = self.act(self.plan(name=step, localGit=True, source=str(src)))
                else:
                    job = self.act(self.plan(name=step, git="origin", origin=str(src)), "inspect")
                original = self.bs.done

                def interrupted(item, current, **kw):
                    if current == step:
                        raise Interrupted()
                    original(item, current, **kw)

                with patch.object(self.bs, "done", side_effect=interrupted), self.assertRaises(Interrupted):
                    self.act(job, linkOnly=True, trust=True)
                self.restart()
                resumed = self.status(job)
                forbidden = {"folder": "clone", "init": "init", "attach": "attach", "place": "clone"}[step]
                with patch.object(bootstrap_git, forbidden, side_effect=AssertionError):
                    completed = self.act(resumed, linkOnly=True, trust=True)
                self.assertEqual(completed["state"], "ready", completed)
                root = Path(job["root"])
                self.assertEqual(local_git(root, "remote", "get-url", "origin").replace("\\", "/"),
                                 str(src).replace("\\", "/"))

    def test_unavailable_lfs_needs_explicit_limited_checkout(self):
        src = repository(self.base / "media")
        pointer = "version https://git-lfs.github.com/spec/v1\noid sha256:" + "0" * 64 + "\nsize 10000\n"
        (src / "clip").write_text(pointer)
        local_git(src, "add", "clip")
        local_git(src, "commit", "-q", "-m", "pointer")
        stage = self.act(self.plan(localGit=True, source=str(src)))
        self.assertEqual(stage["received"]["pointers"], 1)
        self.assertEqual(self.act(stage, trust=True)["error"], "pointers")
        self.assertFalse(Path(stage["root"]).exists())
        accepted = self.act(stage, trust=True, acceptPointers=True)
        self.assertTrue(accepted["limited"])
        self.assertEqual(accepted["state"], "ready")

    def test_recover_completed_package_only_without_second_install(self):
        job = self.act(self.plan(spec=True))
        root = self.home / ("openspec-" + bootstrap_tools.VERSION + "-test")
        script = root / "node_modules/@fission-ai/openspec/bin/openspec.js"
        script.parent.mkdir(parents=True)
        node = self.home / "node"
        node.write_text("test program")
        script.write_text("fixture, never executed")
        record = dict(id=job["id"], path=str(root), node=str(node),
                      identity=bootstrap_tools.identity(root), program=bootstrap_tools.file_key(node))
        self.app.store.setting("installIntent", record)
        with patch.object(bootstrap_git, "program", return_value=None), patch.object(
            bootstrap_tools, "invoke", return_value=bootstrap_tools.VERSION
        ) as invoke:
            first = self.act(job, "spec-check")
            self.assertEqual(first["specStatus"]["reason"], "noSpec")
            invoke.assert_not_called()
            self.app.store.setting("installIntent", dict(record, complete=True))
            self.restart()
            updated = self.act(self.status(job), "spec-check")
            self.assertEqual(updated["specStatus"]["reason"], "unbound", updated)
            self.assertTrue(all(call.args[0][-1] == "--version" for call in invoke.call_args_list))
            self.assertEqual(bootstrap_tools.installed(self.app), [str(node), str(script)])

    def test_existing_remote_can_resume_after_sign_in_without_changing_recipient(self):
        for host in ("gitlab.com", "bitbucket.org", "github.com"):
            with self.subTest(host=host):
                url = "https://" + host + "/team/project-403.git"
                job = self.plan(name=host, git="origin", origin=url)
                with patch.object(bootstrap_net, "resolve", return_value="192.0.2.1"), patch.object(
                    bootstrap_git, "run", side_effect=[
                        (128, b"Authentication failed"), (0, b"ref\trefs/heads/main\n")
                    ]
                ) as cli:
                    refused = self.act(job, "inspect")
                    self.assertEqual(refused["issue"], "signin")
                    self.assertFalse(Path(job["root"]).exists())
                    self.assertEqual(cli.call_count, 1)
                    self.restart()
                    result = self.act(self.status(job), "inspect")
                    self.assertEqual(result["authority"]["branch"], "unknown")
                    self.assertEqual(result["authority"]["read"], "yes")
                    self.assertEqual(cli.call_count, 2)
                    for call in cli.call_args_list:
                        self.assertEqual(call.args[0][-4:], ["ls-remote", "--refs", "--", url])
                        self.assertNotIn("push", call.args[0])
                        self.assertNotIn("--dry-run", call.args[0])

    def test_service_lost_receipt_must_not_reissue_create(self):
        (self.home / "project-setup.json").write_text(json.dumps(dict(services={
            "lab": dict(account="demo", host="gitlab.com", variable="STOLZ_API_KEY_GIT")
        })))
        job = self.plan(git="service", service="lab", space="testing", slug="docs")
        with patch.object(bootstrap_git, "verify_service", return_value=dict(user=1, namespace=2)):
            checked = self.act(job, "inspect")
            count = []

            def lost(app, item, guard, mark):
                mark()
                count.append(item["service"]["visibility"])
                raise bootstrap_paths.Problem("network")

            with patch.object(bootstrap_git, "create_remote", side_effect=lost):
                unknown = self.act(checked)
                self.assertEqual(unknown["state"], "unknown", unknown)
                self.restart()
                self.assertEqual(self.act(unknown)["error"], "unknown")
                self.assertEqual(count, ["private"])
                self.assertEqual(local_git(unknown["root"], "remote"), "")
                record = dict(path_with_namespace="testing/docs", visibility="private",
                              http_url_to_repo="https://gitlab.com/testing/docs.git", id=51)
                with patch.object(bootstrap_git, "gitlab", return_value=record) as lookup:
                    match = self.act(unknown, "find-remote")
                    self.assertEqual(match["state"], "remoteReview", match)
                    self.assertFalse(lookup.call_args.kwargs.get("data"))
                    self.assertEqual(local_git(unknown["root"], "remote"), "")
                    ready = self.act(match, "accept-remote")
                    self.assertEqual(ready["state"], "ready", ready)
                    self.assertEqual(ready["remoteId"], 51)
                    self.assertEqual(count, ["private"])

    def test_setup_without_open_spec_advice_never_runs_a_task(self):
        (self.home / "policy.json").write_text(json.dumps({"requireSpec": True}))
        with patch.object(bootstrap_tools, "installed", return_value=None):
            job = self.act(self.plan())
            self.assertTrue(job["required"])
            check = self.act(job, "spec-check")
            self.assertEqual(check["specStatus"]["reason"], "noSpec")
            blocked = self.act(check, "complete")
            self.assertEqual(blocked["issue"], "unbound")
            preview = self.act(blocked, "ask-plan")
            self.assertNotIn(str(self.place), preview["help"]["prompt"])
            self.assertIn("openspec init", preview["help"]["prompt"])
            agent = self.app.providers.adapters["gigacode"]

            def show(role, prompt, guard, seconds, claim):
                guard()
                self.assertEqual(prompt, preview["help"]["prompt"])
                claim("only")
                return '{"advice":"Read the approved steps."}', {}

            with patch.object(agent, "evaluate", side_effect=show):
                done = self.act(preview, "ask")
            self.assertEqual(done["advice"], "Read the approved steps.")
            self.assertFalse(self.app.store.all())
            with patch.object(bootstrap_tools, "install", side_effect=PermissionError):
                refused = self.act(done, "spec-install")
                self.assertEqual(refused["issue"], "access")
        self.restart()
        for name in ("specs", "changes"):
            (Path(job["root"]) / "openspec" / name).mkdir(parents=True)
        fake = self.base / "program"
        fake.write_text("test program")
        with patch.object(bootstrap_tools, "installed", return_value=[str(fake)]), patch.object(
            bootstrap_tools, "invoke", side_effect=["2.4.1", json.dumps(dict(
                root=dict(path=job["root"]), changes=[]))]
        ):
            current = self.act(self.status(job), "spec-check")
            self.assertTrue(current["specStatus"]["ready"])
            self.assertEqual(self.act(current, "complete")["state"], "ready")
        self.assertFalse(self.app.store.all())

    def test_agent_cannot_recommend_trial_writes(self):
        item = self.act(self.plan(spec=True))
        preview = self.act(item, "ask-plan")
        with patch.object(self.app.providers.adapters["gigacode"], "evaluate",
                          return_value=('{"advice":"git push --dry-run"}', {})):
            result = self.act(preview, "ask")
        self.assertEqual(result["issue"], "advice")
        self.assertNotIn("advice", result)
        self.assertFalse(self.app.store.all())

    def test_npm_profile_config_is_independent_of_users_and_projects(self):
        with patch.object(bootstrap_tools, "run", return_value=(0, b"")) as process:
            bootstrap_tools.invoke(["node", "npm-cli.js"], self.home, lambda: None, install=True)
        env = process.call_args.kwargs["env"]
        user = Path(env["NPM_CONFIG_USERCONFIG"])
        global_file = Path(env["NPM_CONFIG_GLOBALCONFIG"])
        self.assertNotEqual(user, global_file)
        self.assertFalse(user.is_relative_to(self.home))
        self.assertFalse(global_file.is_relative_to(self.home))

    def test_interrupted_install_checks_instead_of_repeating(self):
        job = self.act(self.plan(spec=True))
        with patch.object(bootstrap_tools, "installed", return_value=None):
            check = self.act(job, "spec-check")

        def failed(app, item, guard, mark):
            mark()
            raise Interrupted()

        with patch.object(bootstrap_tools, "install", side_effect=failed):
            with self.assertRaises(Interrupted):
                self.act(check, "spec-install")
        self.restart()
        saved = self.status(job)
        self.assertEqual(saved["state"], "unknown")
        self.assertEqual(self.act(saved, "spec-install")["error"], "unknown")
        with patch.object(bootstrap_tools, "installed", return_value=None):
            updated = self.act(saved, "spec-check")
        self.assertEqual(updated["specStatus"]["reason"], "noSpec")

    def test_exchanged_spec_directory_invalidates_confirmation(self):
        job = self.act(self.plan(spec=True))
        root = Path(job["root"])
        spec = root / "openspec"
        for name in ("specs", "changes"):
            (spec / name).mkdir(parents=True)
        fake = self.base / "fake"
        fake.write_text("test")
        with patch.object(bootstrap_tools, "installed", return_value=[str(fake)]), patch.object(
            bootstrap_tools, "invoke", side_effect=["2.4.1", json.dumps(dict(
                root=dict(path=str(root)), changes=[]))]
        ):
            checked = self.act(job, "spec-check")
            self.assertTrue(checked["specStatus"]["ready"])
            spec.rename(root / "old")
            for name in ("specs", "changes"):
                (spec / name).mkdir(parents=True)
            self.assertEqual(self.act(checked, "complete")["issue"], "foreignSpec")

    def test_compatible_existing_openspec_cannot_be_reinitialized(self):
        job = self.act(self.plan(spec=True))
        root = Path(job["root"])
        spec = root / "openspec"
        for name in ("specs", "changes"):
            (spec / name).mkdir(parents=True)
        config = spec / "config.yaml"
        config.write_text("unchanged")
        with patch.object(bootstrap_tools, "installed", return_value=[str(config)]), patch.object(
            bootstrap_tools, "invoke", side_effect=["2.4.1", json.dumps(dict(
                root=dict(path=str(root)), changes=[]))]
        ):
            checked = self.act(job, "spec-check")
        self.assertEqual(checked["specStatus"]["reason"], "bound")
        self.assertEqual(self.act(checked, "spec-init")["issue"], "stale")
        self.assertEqual(config.read_text(), "unchanged")

    def test_skill_sources_selection_and_changed_candidate(self):
        profile = self.base / "person"
        profile.mkdir()
        with patch.object(Path, "home", return_value=profile):
            self.assertEqual(bootstrap_tools.trusted_skills(self.app), [])
            for provider in (".codex", ".agents"):
                path = profile / provider / "skills" / "openspec-setup"
                path.mkdir(parents=True)
                (path / "SKILL.md").write_text("only guidance")
            if os.name == "posix":
                (path.parent / "git-unsafe").symlink_to(path, target_is_directory=True)
            skills = bootstrap_tools.trusted_skills(self.app)
            self.assertEqual(len(skills), 2)
            self.assertNotEqual(skills[0]["id"], skills[1]["id"])
            plan = self.plan(spec=True, skill=skills[0]["id"])
            self.assertEqual(plan["skill"]["source"], skills[0]["source"])
            self.assertNotIn("only guidance", json.dumps(plan))
            (path / "SKILL.md").write_text("changed")
            self.assertEqual(self.act(plan)["error"], "skill")
            self.assertFalse(self.place.exists())
