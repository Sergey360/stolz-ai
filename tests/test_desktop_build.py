"""Offline desktop source checks. No Rust toolchain, display or external account needed."""

import json
import os
import plistlib
import secrets
import socket
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from desktop import build, session, trial
from tools.inputs import NATIVE_SOURCES
from workbench import VERSION
from workbench.desktop_link import Local, Offline


class NativeBuild(unittest.TestCase):
    def setUp(self):
        stack = tempfile.TemporaryDirectory(prefix="stolz-build-")

        # A detached Windows service can release the profile just before the
        # OS closes the process' working-directory handle. Retry cleanup only
        # on that actual sharing violation, within a bounded interval.
        def clean_up():
            deadline = time.monotonic() + 8
            while True:
                try:
                    stack.cleanup()
                    return
                except PermissionError as exc:
                    if (
                        getattr(exc, "winerror", None) != 32
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(0.05)

        self.addCleanup(clean_up)
        self.root = Path(stack.name).resolve() / "Пример сборки"
        self.root.mkdir()

    def test_architecture(self):
        self.assertEqual(build.target("darwin", "arm64"), "aarch64-apple-darwin")
        self.assertEqual(build.target("darwin", "x86_64"), "x86_64-apple-darwin")
        self.assertEqual(build.target("win32", "AMD64"), "x86_64-pc-windows-msvc")
        with self.assertRaises(build.NotReady):
            build.target("win32", "arm64")
        self.assertEqual(build.target("linux", "x86_64"), "x86_64-unknown-linux-gnu")
        with self.assertRaises(build.NotReady):
            build.target("linux", "aarch64")

    def test_refuses_unreviewed_build_hooks(self):
        for name in NATIVE_SOURCES:
            file = self.root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        self.assertEqual(
            build.native_sources(self.root), self.root / "desktop" / "Cargo.toml"
        )
        (self.root / "desktop" / "build.rs").touch()
        with self.assertRaises(build.NotReady):
            build.native_sources(self.root)

    def test_no_download_on_missing_tools_or_packages(self):
        with (
            patch.dict(os.environ, {"STOLZ_RUST_BIN": str(self.root / "missing")}),
            patch("desktop.build.subprocess.run") as run,
        ):
            with self.assertRaises(build.NotReady):
                build.compiler("rustc", "aarch64-apple-darwin")
            with self.assertRaises(build.NotReady):
                build.dependencies(
                    "cargo",
                    {},
                    "x86_64-pc-windows-msvc",
                    self.root,
                    self.root / "missing",
                    None,
                )
            run.assert_not_called()

    def test_stable_minimum_is_not_a_pin_and_nightly_is_not_selected(self):
        triple = "x86_64-pc-windows-msvc"
        for version in ("1.100.0", "1.101.0", "1.104.7"):
            self.assertEqual(
                build.checked_version(f"release: {version}\nhost: {triple}\n", triple),
                version,
            )
        for version in ("1.99.0", "1.101.0-beta.1", "1.102.0-nightly", "unknown"):
            with self.assertRaises(build.NotReady):
                build.checked_version(f"release: {version}\nhost: {triple}\n", triple)
        with self.assertRaises(build.NotReady):
            build.checked_version(
                "release: 1.101.0\nhost: aarch64-apple-darwin\n", triple
            )

    def test_selects_an_installed_stable_pair_without_changing_user_defaults(self):
        triple = "aarch64-apple-darwin"
        with (
            patch.dict(os.environ, {"STOLZ_RUST_BIN": ""}),
            patch("desktop.build.shutil.which", return_value="rustup"),
            patch("desktop.build.subprocess.run") as run,
        ):
            run.return_value = subprocess.CompletedProcess(
                [],
                0,
                f"nightly-{triple} (default)\n1.100.0-{triple}\nstable-{triple}\n",
            )
            _, name, opts = build.versions(triple)
            self.assertEqual(name, "stable-" + triple)
            self.assertEqual(opts["RUSTUP_AUTO_INSTALL"], "0")
            self.assertEqual(run.call_args.args[0], ["rustup", "toolchain", "list"])
            run.return_value.stdout = (
                f"1.99.0-{triple}\n1.101.0-{triple}\n1.101.1-x86_64-apple-darwin\n"
            )
            self.assertEqual(build.versions(triple)[1], "1.101.0-" + triple)
            run.return_value.stdout = f"nightly-{triple}\n"
            with self.assertRaises(build.NotReady):
                build.versions(triple)

    def test_locked_metadata_and_no_global_config(self):
        manifest = self.root / "Cargo.toml"
        deps = self.root / "deps"
        deps.mkdir()
        fake = {
            "packages": [
                {
                    "id": name,
                    "name": name,
                    "version": "0.3.0",
                    "source": "registry+offline",
                }
                for name in ("gpui", "gpui_platform")
            ],
            "resolve": {"root": "stolz"},
        }
        result = subprocess.CompletedProcess([], 0, json.dumps(fake), "")
        with patch("desktop.build.subprocess.run", return_value=result) as run:
            build.dependencies(
                "cargo", {}, "x86_64-pc-windows-msvc", self.root, deps, manifest
            )
            self.assertIn("--frozen", run.call_args.args[0])
            self.assertEqual(self.root, run.call_args.kwargs["cwd"])
        settings = self.root / ".cargo"
        settings.mkdir()
        (settings / "config.toml").touch()
        with self.assertRaises(build.NotReady):
            build.dependencies(
                "cargo", {}, "x86_64-pc-windows-msvc", self.root, deps, manifest
            )

    def test_mac_bundle_structure_with_inert_placeholder(self):
        binary = self.root / "placeholder"
        binary.touch()
        for arch in ("arm64", "x86_64"):
            app = self.root / arch
            app.mkdir()
            program, runtime = build.package(
                app, build.target("darwin", arch), binary, [], []
            )
            self.assertEqual(program.parent.name, "MacOS")
            self.assertEqual(runtime.parent.name, "Resources")
            # Exercise plist semantics without claiming to have launched a Mac.
            info = plistlib.loads((program.parents[1] / "Info.plist").read_bytes())
            self.assertEqual(info["CFBundleExecutable"], program.name)
            self.assertEqual(info["CFBundleShortVersionString"], VERSION)

    def test_controller_cannot_start_on_ambiguous_home(self):
        with patch("desktop.session.subprocess.Popen") as start:
            for path in (Path("relative"), self.root / ".." / "not-a-home"):
                with self.assertRaises(Offline):
                    session.connect(path, start=True)
            home = self.root / "profile"
            home.mkdir()
            (home / "service.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(Offline):
                session.connect(home, start=True)
            start.assert_not_called()

    def test_locales_are_data_and_all_labels_are_present(self):
        required = set(session.WORDS.split())
        for lang in ("ru", "en"):
            labels = session.strings(lang)
            self.assertEqual(set(labels), required)
            self.assertTrue(all(isinstance(x, str) and x for x in labels.values()))

    def test_studio_entry_keeps_the_draft_and_never_returns_a_credential(self):
        from workbench.desktop_link import Refused

        with trial.laboratory(self.root) as (home, key, service):
            native = session.Session(Local(home))
            native.act({"op": "sync"})
            address = native.task["address"]
            with patch.object(session.webbrowser, "open_new_tab", return_value=True) as launch:
                self.assertEqual(native.act({"op": "studio"}), {"opened": True})
            url = launch.call_args.args[0]
            self.assertRegex(url, rf"^http://127\.0\.0\.1:{service.server_port}/_stolz/studio#[a-zA-Z0-9_-]{{43}}$")
            self.assertNotIn(service.token, url)
            self.assertNotIn(key, url)
            with patch.object(session.webbrowser, "open_new_tab", return_value=True) as launch:
                self.assertEqual(native.act({"op": "projects-browser"}), {"opened": True})
            folders = launch.call_args.args[0]
            self.assertRegex(folders, rf"^http://127\.0\.0\.1:{service.server_port}/_stolz/projects#[a-zA-Z0-9_-]{{43}}$")
            self.assertNotIn(service.token, folders)
            self.assertNotIn(key, folders)
            with patch.object(session.webbrowser, "open_new_tab", return_value=True) as launch:
                with self.assertRaises(Refused):
                    native.act({"op": "task-browser", "id": "stale"})
                self.assertEqual(native.act({"op": "task-browser", "id": key}), {"opened": True})
                redirect = launch.call_args.args[0]
                self.assertNotIn(key, redirect)
                self.assertNotIn(service.token, redirect)
                grant = redirect.split("#")[-1]
                self.assertEqual(service.windows.exchange(None, "view-studio", {}, grant)["task"], key)
            self.assertEqual(native.id, key)
            self.assertEqual(native.read_draft(address)["body"], trial.DRAFT)
            with patch.object(session.webbrowser, "open_new_tab", return_value=False) as launch:
                with self.assertRaises(Refused) as refused:
                    native.act({"op": "studio"})
                self.assertEqual(refused.exception.code, "browser")
                launch.assert_called_once()
            self.assertEqual(native.id, key)

    def test_concurrent_recovery_of_dead_owner_without_browser(self):
        self.open_shared(stale=True)

    def test_shared_runtime_opens_once_and_survives_helper_exit(self):
        self.open_shared(stale=False)

    def open_shared(self, *, stale):
        dummy = self.root / "placeholder"
        dummy.touch()
        inputs = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        inputs.extend(
            (name, build.safe_path(build.ROOT, name))
            for name in ("desktop/__init__.py", "desktop/session.py")
        )
        _, archive = build.package(
            self.root, "x86_64-pc-windows-msvc", dummy, [], inputs
        )
        home = self.root / "Проверка службы"
        cmd = [
            sys.executable,
            "-I",
            "-B",
            "-X",
            "utf8",
            str(archive),
            "--window-io",
            "--home",
            str(home),
        ]

        def exchange(*args):
            return subprocess.run(
                [*cmd, *args],
                input=b'{"op":"sync"}\n',
                check=False,
                capture_output=True,
                timeout=22,
                cwd=self.root,
                **trial.hidden(),
            )

        try:
            if stale:
                home.mkdir()
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    old_port = sock.getsockname()[1]
                marker = home / "service.json"
                marker.write_text(json.dumps({"port": old_port, "token": secrets.token_urlsafe(32)}))
                marker.chmod(0o600)
                self.assertEqual(exchange("--existing").returncode, 2)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    left, right = (pool.submit(exchange), pool.submit(exchange))
                    opened, other = left.result(), right.result()
                self.assertEqual(other.returncode, 0)
                self.assertTrue(json.loads(other.stdout)["ok"])
            else:
                opened = exchange()
            self.assertEqual(opened.returncode, 0, opened.stderr)
            first = json.loads(opened.stdout)
            self.assertTrue(first["ok"])
            self.assertIsNone(first["value"]["current"])
            self.assertNotIn("token", first["value"])
            owner = Local(home)
            second = exchange("--existing")
            self.assertEqual(second.returncode, 0)
            self.assertEqual(owner.call("ping"), {"version": VERSION})
            self.assertEqual(exchange("--existing", "--fixture").returncode, 2)
            self.assertEqual(owner.call("can-stop"), {"idle": True})
        finally:
            if (home / "service.json").is_file():
                Local(home).call("quit", confirmed=True)
                until = time.monotonic() + 8
                while (home / "service.json").exists() and time.monotonic() < until:
                    time.sleep(0.025)
                if (home / "service.json").exists():
                    raise RuntimeError("The test owner failed to stop")


if __name__ == "__main__":
    unittest.main()
