"""Stable orchestrator identity and profile selection for existing workstations."""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from workbench import __main__ as app
from workbench.runner import Block


class Identity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.new = self.base / "StolzAI"
        self.previous = self.base / "GigaAISDLC"
        self.old = self.base / "AgentWorkbench"

    def test_selects_existing_without_creating_profile(self):
        self.assertEqual(app.default_profile(self.base), self.new)
        self.assertFalse(self.new.exists())
        self.old.mkdir()
        (self.old / "policy.json").write_text('{"disabled":["api"]}')
        self.assertEqual(app.default_profile(self.base), self.old)
        self.assertFalse(self.new.exists())
        self.new.mkdir()
        with self.assertRaisesRegex(Block, "--home"):
            app.default_profile(self.base)

    def test_single_intermediate_profile_and_mixed_generations(self):
        self.previous.mkdir()
        self.assertEqual(app.default_profile(self.base), self.previous)
        self.assertFalse(self.new.exists())
        self.new.mkdir()
        with self.assertRaisesRegex(Block, "--home"):
            app.default_profile(self.base)
        self.old.mkdir()
        with self.assertRaisesRegex(Block, "--home"):
            app.default_profile(self.base)

    def test_named_profiles_and_explicit_choice(self):
        self.new.mkdir()
        self.assertEqual(app.default_profile(self.base), self.new)
        with (
            patch.object(app, "location", side_effect=AssertionError),
            patch.object(sys, "argv", ["gigasdlc", "--home", str(self.old), "profile"]),
            redirect_stdout(io.StringIO()) as out,
        ):
            app.run()
        self.assertEqual(out.getvalue().strip(), str(self.old))
        self.assertFalse(self.old.exists())

    def test_profile_command_shortcuts_and_policy_share_a_clean_home(self):
        from workbench.owner_policy import INCOMING, install
        from workbench.research import PREFERENCES

        source = self.base / "source"
        source.mkdir()
        (source / INCOMING).write_text("Use local tests.", encoding="utf-8")
        env = dict(LOCALAPPDATA=str(self.base), XDG_STATE_HOME=str(self.base))
        expected = (self.new if os.name == "nt" else
                    self.base / "Library/Application Support/StolzAI"
                    if sys.platform == "darwin" else self.base / "stolz-ai")
        with patch.dict(os.environ, env), patch.object(Path, "home", return_value=self.base):
            with patch.object(sys, "argv", ["stolz", "profile"]), redirect_stdout(io.StringIO()) as out:
                app.run()
            self.assertEqual(out.getvalue().strip(), str(expected))
            self.assertFalse(expected.exists())
            with (patch.object(sys, "argv", ["stolz", "shortcuts"]),
                  patch("workbench.shortcuts.setup") as shortcuts,
                  redirect_stdout(io.StringIO())):
                app.run()
                shortcuts.assert_called_once_with(expected, None)
            self.assertEqual(install(source), "installed")
            self.assertTrue((expected / PREFERENCES).is_file())
            self.assertFalse((expected / "service.json").exists())

    def test_legacy_obstruction_fails_closed(self):
        self.old.write_text("test")
        with self.assertRaises(Block):
            app.default_profile(self.base)
        self.assertFalse(self.new.exists())

    def test_platform_defaults(self):
        if os.name == "nt":
            with patch.dict(os.environ, LOCALAPPDATA=str(self.base)):
                self.assertEqual(app.location(), self.new)
                self.previous.mkdir()
                self.assertEqual(app.location(), self.previous)
            with patch.dict(os.environ, LOCALAPPDATA=""):
                with self.assertRaisesRegex(Block, "--home"):
                    app.location()
        else:
            with (
                patch.object(Path, "home", return_value=self.base),
                patch.object(sys, "platform", "darwin"),
            ):
                self.assertEqual(
                    app.location(), self.base / "Library/Application Support/StolzAI"
                )
            with (
                patch.dict(os.environ, XDG_STATE_HOME=str(self.base)),
                patch.object(sys, "platform", "linux"),
            ):
                self.assertEqual(app.location(), self.base / "stolz-ai")
                (self.base / "giga-ai-sdlc").mkdir()
                self.assertEqual(app.location(), self.base / "giga-ai-sdlc")
                (self.base / "agent-workbench").mkdir()
                with self.assertRaisesRegex(Block, "--home"):
                    app.location()
            with (patch.dict(os.environ, XDG_STATE_HOME="relative"),
                  patch.object(Path, "home", return_value=self.base),
                  patch.object(sys, "platform", "linux")):
                self.assertEqual(app.location(), self.base / ".local/state/stolz-ai")
