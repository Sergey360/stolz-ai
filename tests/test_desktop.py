"""Local entrypoints and atomic shutdown, with only disposable profiles and desktops."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import __main__ as cli
from workbench import shortcuts
from workbench.engine import Engine
from workbench.runner import Block
from workbench.server import Server, api


class Desktop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="Stolz вход ")
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.dest = base / "Рабочий стол"
        self.dest.mkdir()
        self.home = base / "Профиль разработчика"

    def test_entries_independent_of_live_url(self):
        for platform, suffix in (("linux", ".desktop"), ("darwin", ".app")):

            def create():
                return shortcuts.install(
                    self.home, desktop=self.dest, platform=platform
                )

            create()
            self.assertEqual(create(), self.dest)
            for title, op in (
                ("Stolz AI", "start"),
                ("Stolz AI - Stop", "stop-dialog"),
            ):
                path = self.dest / (title + suffix)
                if platform == "darwin":
                    with (path / "Contents/Info.plist").open("rb") as file:
                        self.assertEqual(plistlib.load(file)["CFBundleName"], title)
                    path = path / "Contents/MacOS/launch"
                instruction = path.read_text("utf-8")
                self.assertIn("workbench", instruction)
                self.assertIn(op, instruction)
                self.assertIn(self.home.name, instruction)
                for text in (
                    "127.0.0.1",
                    "service.json",
                    "policy.json",
                    "#token",
                    "DECISION_POLICY",
                ):
                    self.assertNotIn(text, instruction)
            with self.assertRaises(Block):
                shortcuts.install(
                    self.home.parent / "Other", desktop=self.dest, platform=platform
                )

    def test_foreign_launcher(self):
        foreign = self.dest / "Stolz AI - Stop.desktop"
        foreign.write_text("unrelated")
        with self.assertRaises(Block):
            shortcuts.install(self.home, desktop=self.dest, platform="linux")
        self.assertFalse((self.dest / "Stolz AI.desktop").exists())
        self.assertEqual(foreign.read_text(), "unrelated")

    def test_no_desktop(self):
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(Block):
            shortcuts.install(self.home, platform="linux")

    @unittest.skipUnless(os.name == "nt", "Windows Shell COM")
    def test_windows_shortcut_create_repeat_and_conflict(self):
        self.assertEqual(shortcuts.install(self.home, desktop=self.dest), self.dest)
        self.assertEqual(shortcuts.install(self.home, desktop=self.dest), self.dest)
        with self.assertRaises(Block):
            shortcuts.install(self.home.parent / "Другая служба", desktop=self.dest)

    def test_shortcut_action_is_explicit_and_server_owned(self):
        app = Engine(self.home)
        self.addCleanup(app.close)
        real = shortcuts.install
        with Server(app) as service, patch.object(
            shortcuts, "install",
            side_effect=lambda home, agent: real(home, agent, desktop=self.dest, platform="linux"),
        ) as install:
            def ask(data):
                return api(service, "desktop-shortcuts", data)["status"]

            create = {"action": "create", "confirmed": True}
            state = api(service, "workspace", {})
            self.assertTrue(state["shortcutOffer"])
            for data in ({}, {"action": "create"}, dict(create, confirmed=1),
                         dict(create, path="foreign"), dict(create, agent="other"),
                         dict(create, home="other"), dict(create, address="invalid"),
                         {"action": "dismiss", "desktop": "x"}):
                with self.assertRaises(Block):
                    ask(data)
            install.assert_not_called()
            with patch.object(app, "authorize", side_effect=Block("revoked")), self.assertRaises(Block):
                ask(create)
            install.assert_not_called()
            self.assertEqual(ask(create), "installed")
            install.assert_called_once_with(app.home, app.argv)
            self.assertFalse(api(service, "workspace", {"cursor": state["cursor"]})["shortcutOffer"])
            self.assertEqual(ask(create), "installed")
            self.assertTrue(shortcuts.offered(app.home, [str(self.dest / "new-agent")]))
            with patch.object(shortcuts, "__file__", str(self.dest / "moved")):
                self.assertTrue(shortcuts.offered(app.home, app.argv))
            self.assertEqual(ask({"action": "dismiss"}), "hidden")
            self.assertFalse(shortcuts.offered(app.home, [str(self.dest / "new-agent")]))
            self.assertTrue(shortcuts.offered(self.home.parent / "another", None))
            self.assertEqual(ask(create), "installed")

    def test_web_action_requires_local_origin_and_session(self):
        import threading
        from http.client import HTTPConnection

        app = Engine(self.home)
        self.addCleanup(app.close)
        with Server(app) as service, patch.object(shortcuts, "install") as install:
            thread = threading.Thread(target=service.serve_forever)
            thread.start()
            try:
                for origin, token in (("https://example.org", service.token), (service.origin, "bad")):
                    con = HTTPConnection(service.authority, timeout=5)
                    try:
                        con.request("POST", "/api/desktop-shortcuts", '{"action":"create","confirmed":true}', {
                            "Authorization": "Bearer " + token,
                            "Content-Type": "application/json",
                            "Origin": origin,
                        })
                        with con.getresponse() as result:
                            self.assertEqual(result.status, 403)
                    finally:
                        con.close()
                install.assert_not_called()
            finally:
                service.shutdown()
                thread.join(5)

    def test_shortcut_partial_pair_retry_and_conflict(self):
        app = Engine(self.home)
        self.addCleanup(app.close)
        real, write = shortcuts.install, shortcuts.file_new
        create = {"action": "create", "confirmed": True}

        def interrupt(path, *args):
            if "Stop" in path.name:
                raise PermissionError("private desktop")
            write(path, *args)

        with patch.object(shortcuts, "install", side_effect=lambda home, agent:
                          real(home, agent, desktop=self.dest, platform="linux")):
            with patch.object(shortcuts, "file_new", side_effect=interrupt):
                self.assertEqual(shortcuts.handle(app, create), {"status": "unavailable"})
            self.assertTrue(shortcuts.offered(app.home, app.argv))
            with patch.object(shortcuts, "remember", side_effect=PermissionError()):
                self.assertEqual(shortcuts.handle(app, create)["status"], "partial")
                self.assertEqual(shortcuts.handle(app, {"action": "dismiss"})["status"], "failed")
            self.assertEqual(shortcuts.handle(app, create)["status"], "installed")
            app.argv = [str(self.dest / "changed")]
            self.assertEqual(shortcuts.handle(app, create)["status"], "conflict")
            self.assertTrue(shortcuts.offered(app.home, app.argv))

    def test_incomplete_apple_bundle_is_not_success(self):
        write = shortcuts.file_new

        def interrupt(path, *args):
            if path.name == "stolz.icns":
                raise OSError("interrupted")
            write(path, *args)

        with patch.object(shortcuts, "file_new", side_effect=interrupt), self.assertRaises(OSError):
            shortcuts.install(self.home, desktop=self.dest, platform="darwin")
        with self.assertRaises(shortcuts.ShortcutConflict):
            shortcuts.install(self.home, desktop=self.dest, platform="darwin")

    def test_profile_scale_is_local_and_checked(self):
        from workbench import preferences

        app = Engine(self.home)
        try:
            store = app.store
            self.assertEqual(preferences.get(store)["scale"], 100)
            store.setting("workspace", {"language": "en", "scale": "125"})
            self.assertEqual(preferences.get(store)["scale"], 100)
            for value in (True, 125.0, 0, "100", 151, None, {}):
                with self.assertRaises(Block):
                    preferences.update(store, {"revision": 0, "values": {"scale": value}})
            updated = preferences.update(store, {"revision": 0, "values": {"scale": 125}})
            self.assertEqual(updated["language"], "en")
            with self.assertRaises(Block):
                preferences.update(store, {"revision": 0, "values": {"scale": 150}})
        finally:
            app.close()
        again = Engine(self.home)
        self.addCleanup(again.close)
        self.assertEqual(preferences.get(again.store)["scale"], 125)
        other = Engine(self.home.parent / "other")
        self.addCleanup(other.close)
        self.assertEqual(preferences.get(other.store)["scale"], 100)

    def test_busy_and_admissions(self):
        engine = Engine(self.home)
        self.addCleanup(engine.close)
        with Server(engine) as service:
            with self.assertRaises(Block):
                api(service, "quit", {})
            engine.diagnostic = True
            with self.assertRaises(Block):
                api(service, "can-stop", {})
            engine.diagnostic = False
            with engine.admission(), self.assertRaises(Block):
                engine.shutdown_idle()
            task = engine.submit(
                dict(root=str(self.dest), mode="analysis", route="cli", goal="prepare")
            )
            with self.assertRaises(Block):
                engine.shutdown_idle()
            self.assertFalse(engine.shutdown.is_set())
            engine.control(task, "cancel")
            engine.shutdown_idle()
            with self.assertRaises(Block):
                engine.submit(
                    dict(root=str(self.dest), mode="analysis", route="cli", goal="race")
                )
            self.assertTrue(engine.shutdown.is_set())

    def test_confirm_cancel_and_race(self):
        self.home.mkdir()
        (self.home / "service.json").write_text(
            json.dumps({"port": 2345, "token": "fixture"})
        )
        calls = []

        def record(info, endpoint, data):
            calls.append(endpoint)
            if endpoint == "quit":
                self.assertTrue(data["confirmed"])
                raise Block("busy")

        with (
            patch.object(
                sys, "argv", ["stolz", "--home", str(self.home), "stop-dialog"]
            ),
            patch.object(cli, "request", record),
        ):
            with patch.object(shortcuts, "notify_stop", return_value=False):
                cli.run()
                self.assertEqual(calls, ["can-stop"])
            with (
                patch.object(shortcuts, "notify_stop", return_value=True),
                self.assertRaises(Block),
            ):
                cli.run()
            self.assertEqual(calls, ["can-stop", "can-stop", "quit"])

    def test_reopen_same_service_and_explicit_stop(self):
        args = [
            sys.executable,
            "-B",
            "-m",
            "workbench",
            "--no-browser",
            "--home",
            str(self.home),
        ]
        proc = subprocess.Popen(
            [*args, "start"], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )
        try:
            file = self.home / "service.json"
            deadline = time.monotonic() + 15
            while not file.exists():
                self.assertIsNone(proc.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.04)
            info = json.loads(file.read_text())
            self.assertIn("version", cli.request(info, "ping", {}))
            subprocess.run(
                [*args, "start"], capture_output=True, timeout=10, check=True
            )
            self.assertIsNone(proc.poll())
            subprocess.run([*args, "stop"], capture_output=True, timeout=10, check=True)
            self.assertEqual(proc.wait(timeout=12), 0)
            subprocess.run([*args, "stop"], capture_output=True, timeout=10, check=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.communicate(timeout=10)
