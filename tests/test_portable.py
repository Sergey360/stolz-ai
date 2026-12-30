"""Package invariants exercised offline on both the full and public source trees."""

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from desktop import build, linux_entry, notices, portable
from workbench import VERSION


class Portable(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_native_layout_and_interpreter_are_specific_to_the_target(self):
        binary = self.root / "placeholder"
        binary.touch()
        for triple, label in portable.PLATFORMS.items():
            dest = self.root / triple
            dest.mkdir()
            program, pyz = build.package(dest, triple, binary, [], [], portable=True)
            data = pyz.parent
            if label.startswith("macos-"):
                self.assertTrue((data / "stolz.icns").is_file())
            self.assertTrue(program.is_file())
            self.assertEqual(program.suffix, ".exe" if label == "windows-x64" else "")
            self.assertFalse((data / "python.txt").exists())
            self.assertEqual((data / "Stolz.build").read_text().strip(), VERSION + " " + label)
            meta = json.loads((data / "requirements.json").read_text("utf-8"))
            self.assertFalse(meta["machineLocal"])
            self.assertEqual(meta["target"], triple)
            self.assertRegex(meta["python"], r"^3\.13\.\d+$")
            self.assertNotIn(str(Path(sys.executable).parent), str(meta))

    def test_portable_compilation_replaces_local_source_prefixes(self):
        vendor = self.root / "another folder"
        vendor.mkdir()
        env = {}
        portable.remap(env, self.root, vendor)
        flags = env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f")
        self.assertIn(f"--remap-path-prefix={vendor}=crates", flags)
        self.assertIn(f"--remap-path-prefix={self.root}=stolz", flags)

    def test_apple_shader_source_uses_the_application_lock(self):
        vendor = self.root / "vendor"
        vendor.mkdir()
        (vendor / "gpui-0.3.0").mkdir()
        with patch("desktop.build.subprocess.run") as run:
            with self.assertRaisesRegex(build.NotReady, "cargo vendor --locked"):
                build.dependencies("cargo", {}, "aarch64-apple-darwin", self.root,
                                   vendor, self.root / "Cargo.toml")
            run.assert_not_called()

    def test_interpreter_has_no_ambient_modules_or_unsafe_paths(self):
        for name in ("bin/python3.13", "lib/libpython3.13.dylib", "lib/python3.13/os.py"):
            self.assertEqual(str(portable.runtime_path("python/" + name).as_posix()), name)
        for name in ("python/lib/python3.13/site-packages/other", "python/bin/pip",
                     "python/lib/python3.13/ensurepip/__main__.py"):
            self.assertIsNone(portable.runtime_path(name))
        for name in ("../other", "python/../../other", "/tmp/file", "python//file", "python/lib\\evil"):
            with self.assertRaises(ValueError):
                portable.runtime_path(name)
        archive = self.root / "python.zip"
        with ZipFile(archive, "w") as file:
            file.writestr("python313._pth", "C:\\another")
            file.writestr("python.exe", b"fixture")
        portable.unpack_windows(archive, self.root)
        self.assertEqual((self.root / "python313._pth").read_text().splitlines(),
                         ["python313.zip", ".", "../Stolz.pyz"])
        with ZipFile(archive, "w") as file:
            file.writestr("../python.exe", b"unsafe")
        with self.assertRaises(ValueError):
            portable.unpack_windows(archive, self.root)

    def test_notices_fail_closed_without_an_identified_license(self):
        self.assertIn("Apache", notices.supplemental(
            {"name": "sample", "license": "MIT OR Apache-2.0"}, self.root
        ))
        for license_id in ("MIT", "other", None):
            with self.assertRaises(ValueError):
                notices.supplemental({"name": "sample", "license": license_id}, self.root)
        for address, digest in [*portable.RUNTIMES.values(), portable.APPIMAGE, *notices.TERMS.values()]:
            self.assertTrue(address.startswith("https://"))
            self.assertRegex(digest, r"^[a-f0-9]{64}$")

    @unittest.skipUnless(sys.platform == "linux", "AppImage user installation")
    def test_image_identity_concurrency_and_partial_copy(self):
        from concurrent.futures import ThreadPoolExecutor

        src = self.root / "app"
        dest = self.root / "versions"
        src.mkdir()
        (src / "stolz").write_text("trusted")
        data = {"build": VERSION + "-linux-x64-" + "0" * 24, "files": linux_entry.inventory(src)}
        with ThreadPoolExecutor(4) as pool:
            paths = list(pool.map(lambda _: linux_entry.install(src, dest, data), range(6)))
        app = paths[0]
        self.assertEqual(set(paths), {app})
        (app / "stolz").write_text("changed")
        with self.assertRaises(ValueError):
            linux_entry.install(src, dest, data)
        different = dict(data, build=data["build"][:-1] + "1")
        with patch("desktop.linux_entry.shutil.copytree", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                linux_entry.install(src, dest, different)
        self.assertFalse((dest / different["build"]).exists())
        other = linux_entry.install(src, dest, different)
        self.assertNotEqual(app, other)
        (other / "runtime").symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            linux_entry.install(src, dest, different)
        with self.assertRaises(ValueError):
            linux_entry.install(src, dest, dict(data, build="../target"))
        link = self.root / "link"
        link.symlink_to(dest, target_is_directory=True)
        with self.assertRaises(ValueError):
            linux_entry.install(src, link, data)

    def test_successful_format_survives_failure_in_either_order(self):
        def bad(_):
            raise ValueError("format unavailable")

        def good(path):
            path.write_bytes(b"fixture")

        for index, formats in enumerate((
            {".tar.gz": good, ".AppImage": bad}, {".AppImage": bad, ".tar.gz": good},
        )):
            stage = self.root / str(index)
            stage.mkdir()
            with patch("desktop.accept.exercise") as check, patch("builtins.print"):
                with self.assertRaises(ExceptionGroup):
                    portable.deliver_each(formats, "linux-x64", stage, stage, False)
                self.assertEqual(check.call_count, 1)
            self.assertEqual([f.suffix for f in stage.glob("portable-*/*")], [".gz"])

    def test_macos_status_item_avoids_synchronous_icon_service(self):
        menu = (build.ROOT / "desktop/platform/menubar.m").read_text("utf-8")
        self.assertNotRegex(menu, r"applicationIconImage|iconForFile:|iconForURL:")
        self.assertIn("image.template = YES", menu)
        claim = menu.split("int32_t stolz_claim(", 1)[1].split("return 1;", 1)[0]
        self.assertIn('URLForResource:@"stolz" withExtension:@"icns"', claim)
        self.assertIn("initWithData:artwork", claim)
        self.assertIn("[NSApp setApplicationIconImage:icon]", claim)

    def test_profile_contains_a_real_format_10_plan(self):
        from desktop import accept
        from workbench import scenarios
        from workbench.engine import Engine
        from workbench.store import schema_level

        home, job = accept.profile(self.root)
        app = Engine(home)
        try:
            self.assertEqual(schema_level(app.store.db), 10)
            self.assertEqual(app.store.get(job)["state"], "done")
            plans = scenarios.handle(app, "studio-list", {})["library"]
            self.assertEqual([(item["kind"], item["name"]) for item in plans],
                             [("plan", "Portable")])
        finally:
            app.close()
        with self.assertRaisesRegex(RuntimeError, "Unexpected previous version"):
            accept.previous_profile(self.root, "", [])

    def test_x11_rejects_empty_or_uniform_graphics(self):
        from desktop.accept import has_picture

        self.assertFalse(has_picture(b""))
        self.assertFalse(has_picture(bytes([0, 0, 0]) * (96 * 60)))
        self.assertFalse(has_picture(bytes([25, 30, 32]) * 4000 + bytes([98, 224, 189]) * 1760))
        color = b"".join(bytes((40, 100 + i, 80)) for i in range(80))
        self.assertTrue(has_picture(bytes([25, 30, 32]) * (96 * 60 - 80) + color))

    def test_select_a_single_format_for_this_architecture(self):
        from desktop import accept

        target = portable.PLATFORMS[build.target(sys.platform, build.platform.machine())]
        suffix = next(iter(portable.formats(target, None, None)))[1:]
        path = self.root / f"Stolz-AI-{target}.{suffix}"
        path.touch()
        self.assertEqual(accept.select(self.root, target, suffix), path)
        for platform, extension in ((target, "other"), ("unknown", suffix)):
            with self.assertRaises(RuntimeError):
                accept.select(self.root, platform, extension)
        second = self.root / "other"
        second.mkdir()
        (second / path.name).touch()
        with self.assertRaises(RuntimeError):
            accept.select(self.root, target, suffix)

    def test_public_actions_have_no_publication_capability(self):
        workflow = (build.ROOT / ".github/workflows/desktop.yaml").read_text("utf-8")
        self.assertIn("permissions:\n  contents: read", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("fail-fast: false", workflow)
        self.assertNotRegex(workflow, r"pull_request|secrets\.|: write|gh release|git push|self-hosted")
        self.assertIn("github.sha", workflow)
        self.assertIn("needs: desktop", workflow)
        self.assertIn("name: staged-${{ matrix.target }}-${{ github.sha }}-${{ github.run_attempt }}", workflow)
        self.assertIn("artifact-ids: ${{ needs.desktop.outputs[matrix.target] }}", workflow)
        for target in portable.PLATFORMS.values():
            self.assertIn(target + ": ${{ steps.binding.outputs." + target + " }}", workflow)
        self.assertNotIn("--versioned-dirs", workflow)
        self.assertIn("python -u -m desktop.accept --x11", workflow)
        self.assertRegex(workflow, r"ref: [0-9a-f]{40} # 2\.10\.0\n +path: previous\n")
        self.assertIn("path: accepted/Stolz-AI-", workflow)
        self.assertIn("github.run_attempt", workflow)
        self.assertIn("GITHUB_REF_NAME", workflow)
        self.assertEqual(set(re.findall(r"target: (\S+)", workflow)), set(portable.PLATFORMS.values()))
        for action in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(action, r"^actions/[\w-]+@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
