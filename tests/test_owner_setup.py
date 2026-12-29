"""Import an owner policy from a ZIP checkout or a Git tree without clobbering state."""

import os
import shutil
import sqlite3
import subprocess as sp
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from workbench.owner_policy import INCOMING, install
from workbench import research
from workbench.paths import Block
from workbench.store import Lock

ROOT = Path(__file__).resolve().parents[1]
RULE = "Выбирай учебную ветку."


class OwnerSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="SDLC профиль ")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "Исходники"
        self.root.mkdir()
        self.home = self.base / "данные" / "личный профиль"
        self.drop = self.root / INCOMING
        (self.root / research.PREFERENCES).write_text(
            "Шаблон проекта", encoding="utf-8"
        )

    def test_project_template_is_never_an_import_source(self):
        self.assertEqual(install(self.root, self.home), "absent")
        self.assertFalse(self.home.exists())

    def test_zip_installs_owner_and_keeps_project_separate(self):
        self.drop.write_text(RULE, encoding="utf-8")
        self.assertEqual(install(self.root, self.home), "installed")
        context = research.configure(
            self.home, self.root, {"answerBy": "agent"}, {"disabled": []}
        )
        task = {"consultation": context, "root": str(self.root)}
        prefs = research.preferences(self.home, task)
        self.assertIn("учебную ветку", prefs["owner"])
        self.assertIn("Шаблон проекта", prefs["project"])
        self.assertIsNone(
            research.configure(self.home, self.root, {"answerBy": "user"}, {})
        )

    def test_existing_owner_is_left_alone(self):
        self.home.mkdir(parents=True)
        (self.home / research.PREFERENCES).write_text(
            "Прежние правила", encoding="utf-8"
        )
        self.drop.write_text(RULE, encoding="utf-8")
        with patch("workbench.owner_policy.commit", side_effect=AssertionError):
            self.assertEqual(install(self.root, self.home), "kept")

    def test_service_lock_and_marker_prevent_writes(self):
        self.drop.write_text(RULE, encoding="utf-8")
        self.home.mkdir(parents=True)
        with patch("workbench.owner_policy.commit", side_effect=AssertionError):
            with closing(Lock(self.home / "service.lock")):
                self.assertEqual(install(self.root, self.home), "deferred")
            (self.home / "service.json").write_text("{}", encoding="utf-8")
            self.assertEqual(install(self.root, self.home), "deferred")

    def test_unfinished_and_closed_tasks(self):
        self.drop.write_text(RULE, encoding="utf-8")
        for state in ("running", "blocked", "review", "cancelled", "done"):
            with self.subTest(state=state):
                home = self.base / state
                home.mkdir()
                with closing(sqlite3.connect(home / "workbench.sqlite")) as db:
                    db.execute("CREATE TABLE jobs (state TEXT NOT NULL)")
                    db.execute("INSERT INTO jobs VALUES (?)", (state,))
                    db.commit()
                expected = "installed" if state in ("cancelled", "done") else "deferred"
                self.assertEqual(install(self.root, home), expected)

    def test_current_profile_and_unknown_schema(self):
        self.drop.write_text(RULE, encoding="utf-8")
        self.home.mkdir(parents=True)
        with closing(sqlite3.connect(self.home / "workbench.sqlite")) as db:
            with self.assertRaises(Block):
                install(self.root, self.home)
            db.execute("CREATE TABLE tasks_v2 (state TEXT NOT NULL)")
            db.execute("PRAGMA user_version=999")
            with self.assertRaises(Block):
                install(self.root, self.home)
            db.execute("PRAGMA user_version=10")
            db.execute("INSERT INTO tasks_v2 VALUES ('review')")
            db.commit()
            self.assertEqual(install(self.root, self.home), "deferred")
            db.execute("UPDATE tasks_v2 SET state='done'")
            db.commit()
            self.assertEqual(install(self.root, self.home), "installed")

    def test_invalid_profiles_and_sensitive_rules_are_rejected(self):
        self.drop.write_text(RULE, encoding="utf-8")
        for home in (self.root, self.root / "subdir", self.base, Path("relative")):
            with self.subTest(home=home), self.assertRaises(Block):
                install(self.root, home)
        for text in ("", "x" * 12001, "authorization: example-test-only"):
            self.drop.write_text(text, encoding="utf-8")
            with self.assertRaises(Block):
                install(self.root, self.home)
        self.assertFalse(self.home.exists())

    def test_linked_inputs_are_not_followed(self):
        self.drop.hardlink_to(self.root / research.PREFERENCES)
        with self.assertRaises(Block):
            install(self.root, self.home)

    @unittest.skipUnless(shutil.which("git"), "Git not available")
    def test_git_ignored_import_and_tracked_refusal(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        sp.run(["git", "init", "-q"], cwd=self.root, env=env, check=True, timeout=10)
        self.drop.write_text(RULE, encoding="utf-8")
        shutil.copyfile(ROOT / ".gitignore", self.root / ".gitignore")
        self.assertEqual(install(self.root, self.home), "installed")
        # A supplied Git tree must not impose its own rules as the owner's.
        tracked = self.base / "tracked"
        tracked.mkdir()
        sp.run(["git", "init", "-q"], cwd=tracked, env=env, check=True, timeout=10)
        (tracked / INCOMING).write_text("Tracked test fixture", encoding="utf-8")
        sp.run(
            ["git", "add", "--", INCOMING], cwd=tracked, env=env, check=True, timeout=10
        )
        shutil.copyfile(ROOT / ".gitignore", tracked / ".gitignore")
        with self.assertRaises(Block):
            install(tracked, self.base / "other-user")

    def test_actual_launcher_with_old_dual_and_explicit_profiles(self):
        for name in ("workbench", "gigacode2api"):
            shutil.copytree(
                ROOT / name,
                self.root / name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )
        for name in ("run.py", "gigasdlc", "gigasdlc.cmd", "stolz", "stolz.cmd"):
            shutil.copyfile(ROOT / name, self.root / name)
        self.drop.write_text(RULE, encoding="utf-8")
        base = self.base / "user"
        env = dict(os.environ, GIGA_PYTHON=sys.executable)
        previous, current = "AgentWorkbench", "GigaAISDLC"
        if os.name == "nt":
            env["LOCALAPPDATA"] = str(base)
            cmd = ["cmd.exe", "/d", "/c", "gigasdlc.cmd"]
        else:
            cmd = ["sh", "./gigasdlc"]
            if sys.platform == "darwin":
                env["HOME"] = str(base)
                base = base / "Library/Application Support"
            else:
                env["XDG_STATE_HOME"] = str(base)
                previous, current = "agent-workbench", "giga-ai-sdlc"

        def run(*args, expected=0):
            r = sp.run(
                [*cmd, "setup-policy", *args],
                env=env,
                cwd=self.root,
                capture_output=True,
                timeout=20,
                encoding="utf-8",
                errors="replace",
            )
            self.assertEqual(r.returncode, expected, r.stderr)
            self.assertNotIn(RULE, r.stdout + r.stderr)
            return r.stdout.strip()

        from workbench import VERSION

        primary = [*cmd[:-1], "stolz.cmd" if os.name == "nt" else "./stolz"]
        for option in ("--version", "self-test"):
            result = sp.run(
                [*primary, "--home", str(self.home), option],
                cwd=self.root, env=env, capture_output=True, timeout=60,
                encoding="utf-8", errors="replace",
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            if option == "--version":
                self.assertEqual(result.stdout.strip(), VERSION)
        self.assertFalse((self.home / research.PREFERENCES).exists())
        (base / previous).mkdir(parents=True)
        self.assertEqual(run(), "installed")
        (base / current).mkdir()
        run(expected=1)
        self.assertEqual(run("--home", str(base / previous)), "kept")
        self.assertEqual(run("--home", str(base / current)), "installed")
