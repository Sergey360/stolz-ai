"""Offline PRD01-02. Real file metadata, throwaway profile, no real accounts."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import clients, preferences, volumes
from workbench.engine import Engine
from workbench.paths import Block


class Discovery(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.bin = self.base / "program files"
        self.other = self.base / "other"
        self.project = self.base / "project"
        self.project.mkdir()
        self.app = Engine(self.base / "state")
        self.addCleanup(self.app.close)
        self.store = self.app.store
        preferences.navigate(self.store, dict(action="add", root=str(self.project), revision=0))
        self.enterContext(patch.dict(os.environ, {"PATH": os.pathsep.join(map(str, (
            ".", "relative", "//not-a-host/testing", self.project, self.bin, self.other, self.bin,
        )))}))
        self.enterContext(patch("workbench.clients.Path.home", return_value=self.base))
        self.cli(self.project)

    def cli(self, folder, key="qwen"):
        folder.mkdir(exist_ok=True, parents=True)
        path = folder / (key + (".cmd" if os.name == "nt" else ""))
        path.write_text("test launcher", encoding="utf-8")
        path.chmod(0o700)
        return path

    def entry(self, key="qwen", **kw):
        return next(x for x in clients.inventory(self.app, **kw)["entries"] if x["key"] == key)

    def test_inventory_does_not_run_login_connect_or_consult_keys(self):
        self.cli(self.bin)
        api = self.app.api_steps.profiles
        for label in ("First", "Second"):
            api.save(dict(name=label, base="https://models.invalid/v1", auth="env",
                          variable="STOLZ_API_KEY_SAMPLE", protocol="responses"))
        def forbidden(*args, **kw):
            self.fail("Active operation during discovery")

        for op in ("subprocess.Popen", "socket.getaddrinfo", "socket.socket", "os.system"):
            self.enterContext(patch(op, forbidden))
        self.enterContext(patch.object(api, "credential", forbidden))
        self.enterContext(patch.object(api, "contains_key", forbidden))
        result = clients.inventory(self.app)
        self.assertEqual(self.entry()["status"], "found")
        self.assertEqual([x["label"] for x in result["entries"] if x["kind"] == "api"], ["First", "Second"])
        encoded = json.dumps(result)
        for word in (self.base.name, "STOLZ_API_KEY_SAMPLE", "models.invalid", "test launcher"):
            self.assertNotIn(word, encoded)

    def test_pins_survive_refresh_and_refuse_changed_binary_and_project(self):
        one = self.cli(self.bin)
        self.cli(self.other)
        row = self.entry()
        self.assertEqual((row["status"], len(row["choices"])), ("choose", 2))
        resolve = self.app.providers.adapters["qwen"].command
        with self.assertRaises(Block):
            resolve()
        with self.assertRaises(Block):
            clients.options(self.app, dict(action="pin", path=str(self.project / one.name),
                                           key="qwen", revision=0))
        clients.options(self.app, dict(action="pin", choice=row["choices"][0]["id"],
                                       key="qwen", revision=0))
        os.environ["PATH"] = str(self.other)
        self.assertEqual(self.entry(refresh=True)["status"], "pinned")
        self.assertEqual(resolve(), [str(one)])
        one.write_text("replacement with a different size")
        self.assertEqual(self.entry()["status"], "changed")
        with self.assertRaises(Block):
            resolve()
        with self.assertRaises(Block):
            clients.options(self.app, dict(action="reset", key="qwen", revision=0))

    def test_disabled_discovery_keeps_manual_path_and_respects_policy(self):
        exe = self.cli(self.other, "gigacode")
        clients.options(self.app, dict(action="automatic", value=False, revision=0))
        clients.options(self.app, dict(action="dismissed", value=True, revision=1))
        with patch.object(clients, "scan", side_effect=AssertionError):
            self.assertEqual(self.entry("gigacode")["status"], "off")
        self.assertEqual(self.entry("gigacode", refresh=True)["status"], "found")
        with self.assertRaises(Block):
            clients.options(self.app, dict(action="pin", key="gigacode", path="relative", revision=2))
        clients.options(self.app, dict(action="pin", key="gigacode", path=str(exe), revision=2))
        self.assertEqual(self.app.agent(), [str(exe)])
        with self.assertRaises(Block):
            clients.verify_task(self.app, dict(route="cli"))
        self.assertTrue(clients.inventory(self.app)["dismissed"])
        (self.app.home / "policy.json").write_text(json.dumps({"disabled": ["gigacode"]}))
        self.assertEqual(self.entry("gigacode", refresh=True)["status"], "blocked")
        with self.assertRaises(Block):
            self.app.agent()

    def test_volume_screening_before_directory_access_and_budget(self):
        blocked = volumes.linux_blocked([
            rb"1 0 0:0 / / rw - ext4 /dev/x rw",
            rb"2 1 1:0 / /mnt/network\040drive rw - nfs4 host:/path rw",
            rb"3 1 1:2 / /mirror rw - autofs automount rw",
        ])
        self.assertIn(Path("/mnt/network drive"), blocked)
        self.assertIn(Path("/mirror"), blocked)
        self.assertNotIn(Path("/"), blocked)
        with patch.object(volumes, "local", return_value=False), patch.object(
            Path, "lstat", side_effect=AssertionError("network metadata")
        ):
            self.assertIsNone(clients.candidate("qwen", str(self.bin / clients.names("qwen")[0]), "path", ()))
        self.cli(self.bin)
        with patch.object(clients.time, "monotonic", side_effect=[0, 9]):
            self.assertEqual(self.entry()["status"], "timeout")

    def test_duplicates_and_links_into_a_project(self):
        one = self.cli(self.bin)
        self.other.mkdir()
        os.link(one, self.other / one.name)
        self.assertEqual(len(self.entry()["choices"]), 1)
        if os.name == "nt":
            self.assertFalse(clients.local(r"\\not-a-host\dir\qwen.cmd"))
        else:
            hidden = self.cli(self.project, "codex")
            (self.bin / "codex").symlink_to(hidden)
            self.assertEqual(self.entry("codex")["status"], "missing")
