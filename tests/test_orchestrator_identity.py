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
        self.new = self.base / "GigaAISDLC"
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

    def test_legacy_obstruction_fails_closed(self):
        self.old.write_text("test")
        with self.assertRaises(Block):
            app.default_profile(self.base)
        self.assertFalse(self.new.exists())

    def test_platform_defaults(self):
        if os.name == "nt":
            with patch.dict(os.environ, LOCALAPPDATA=str(self.base)):
                self.assertEqual(app.location(), self.new)
        else:
            with (
                patch.object(Path, "home", return_value=self.base),
                patch.object(sys, "platform", "darwin"),
            ):
                self.assertEqual(
                    app.location(), self.base / "Library/Application Support/GigaAISDLC"
                )
            with (
                patch.dict(os.environ, XDG_STATE_HOME=str(self.base)),
                patch.object(sys, "platform", "linux"),
            ):
                self.assertEqual(app.location(), self.base / "giga-ai-sdlc")
