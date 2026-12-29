import json
import os
import shutil
import subprocess as sp
import sys
import threading
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from tests.fixture import Workspace
from tests.project import fixture
from workbench.engine import Engine
from workbench.paths import Block, digest
from workbench.profile import spec_gate
from workbench.server import Server, api


class Boundaries(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "workbench"
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())

    def test_HTTP_authentication(self):
        with Server(self.app) as srv:
            thread = threading.Thread(target=srv.serve_forever)
            thread.start()
            try:

                def request(extra):
                    client = HTTPConnection("127.0.0.1", srv.server_port, timeout=3)
                    client.request(
                        "POST",
                        "/api/state",
                        "{}",
                        {"Content-Type": "application/json", **extra},
                    )
                    r = client.getresponse()
                    r.read()
                    client.close()
                    return r.status

                token = {"Authorization": "Bearer " + srv.token}
                self.assertEqual(request({}), 403)
                self.assertEqual(request(token), 200)
                self.assertEqual(request({**token, "Host": "example.invalid"}), 403)
                self.assertEqual(
                    request({**token, "Origin": "https://example.invalid"}), 403
                )
            finally:
                srv.shutdown()
                thread.join()

    def test_revoke_live_diagnostic(self):
        def between_prompts(argv, cwd, check, timeout):
            check()
            (self.home / "policy.json").write_text('{"disabled":["acp"]}')
            check()
            self.fail("revocation ignored")

        self.app.argv = [sys.executable]
        with (
            Server(self.app) as srv,
            patch("workbench.server.check_dialog", between_prompts),
        ):
            with self.assertRaises(Block):
                api(srv, "dialog", {"sendSynthetic": True})
            self.assertIsNone(self.app.busy)
            with self.assertRaises(Block):
                api(srv, "probe", {})

    def test_changed_argument_rejected(self):
        for action in (
            dict(op="read"),
            dict(op="write", text="bad"),
            dict(op="status", args="--help"),
            dict(op="verify", then="push"),
            dict(op="shell", cmd="git status"),
        ):
            key = self.app.submit(dict(self.request, route="manual"))
            with self.assertRaises(Block):
                self.app.drive(key, action)
            self.assertEqual(self.app.store.get(key)["state"], "blocked")

    def test_openspec_negative_answers(self):
        t = dict(root=str(self.root), change="case")
        common = dict(
            root={"path": str(self.root)},
            changeName="case",
            isPlanningComplete=True,
            changes=[{"name": "case"}],
            state="ready",
            progress={"remaining": 1},
            changeDir=str(self.root / "openspec" / "changes" / "case"),
        )
        for bad in (
            dict(state="blocked"),
            dict(changeName="elsewhere"),
            dict(root={"path": str(self.notes)}),
            dict(missingArtifacts=["proposal"]),
            dict(lifecycleError={"issues": ["failure"]}),
        ):
            with (
                patch("workbench.profile.executable", return_value="cli"),
                patch(
                    "workbench.profile.run",
                    return_value=(0, json.dumps({**common, **bad}).encode()),
                ),
            ):
                with self.assertRaises(Block):
                    spec_gate(t, lambda: None)

    @unittest.skipUnless(shutil.which("openspec"), "no installed OpenSpec CLI")
    def test_real_openspec(self):
        root = self.base / "example-spec"
        fixture(root)
        self.assertIn(
            "total",
            spec_gate(
                dict(root=str(root), change="add-prices"), lambda: None
            ),
        )

    def test_six_operations_reload(self):
        if not shutil.which("git"):
            self.skipTest("Git required")
        # On Windows, restoring a patched os.environ can lose empty variables
        # in the native environment. Git needs every GIT_CONFIG_VALUE_n, even "".
        sp.run(["git", "init", "-q"], cwd=self.root, env=os.environ.copy(), check=True)
        record = {
            "argv": [
                sys.executable,
                "-IB",
                str(Path(__file__).with_name("check_price.py").resolve()),
            ],
            "sha256": digest(Path(sys.executable).read_bytes()),
        }
        (self.home / "policy.json").write_text(
            json.dumps({"checks": {"price": record}, "maxSteps": 250})
        )
        root = self.base / "example-spec"
        fixture(root)
        key = self.app.submit(dict(self.request, route="manual", check="price"))
        reps = int(os.environ.get("AW_REPEATS", "2"))
        for lap in range(2):
            if lap:
                self.app.close()
                self.app = Engine(self.home)
            for i in range(reps):
                n = lap * reps + i

                def act(**a):
                    return self.app.drive(key, a)

                self.assertIn("text", act(op="read", path="fees.py"))
                self.assertIn("selected", act(op="status"))
                if shutil.which("openspec") and (reps > 2 or not i):
                    self.assertIn(
                        "total",
                        spec_gate(
                            dict(root=str(root), change="add-prices"),
                            lambda: None,
                        ),
                    )
                self.assertIn(
                    "saved",
                    act(
                        op="write",
                        path="fees.py",
                        text="def price(x): return round(x) # " + str(n),
                    ),
                )
                self.assertIn(
                    "saved", act(op="write", path="@note", text="revision " + str(n))
                )
                self.assertTrue(act(op="verify")["ok"])
        self.assertFalse(
            any(
                h["kind"] in ("question", "blocked")
                for h in self.app.store.history(key)
            )
        )

    def test_link_outside(self):
        link = self.root / "link"
        op = "junction" if os.name == "nt" else "symlink"
        if os.name == "nt":
            import _winapi

            _winapi.CreateJunction(str(self.notes), str(link))
        else:
            link.symlink_to(self.notes, target_is_directory=True)
        key = self.app.submit(dict(self.request, route="manual"))
        with self.assertRaises((Block, OSError), msg=op):
            self.app.drive(key, dict(op="read", path="link/личное/дневник.md"))
        self.assertNotIn(self.marker, str(self.app.store.get(key)))

    def test_guard_after_crash(self):
        path = self.base / "child"
        lease = self.base / "lease"
        code = """from workbench.runner import Child,leases
from workbench.store import Lock
from pathlib import Path
import sys,time
lock=Lock(sys.argv[1])
leases([lock])
child=Child([sys.executable,'-c','import time;time.sleep(30)'],'.')
Path(sys.argv[2]).write_text(str(child.proc.pid))
time.sleep(30)
"""
        proc = sp.Popen([sys.executable, "-B", "-c", code, str(lease), str(path)])
        try:
            for _ in range(100):
                if path.exists() and path.read_text():
                    break
                time.sleep(0.02)
            pid = int(path.read_text())
            time.sleep(0.12)
            if os.name == "nt":
                import _winapi

                child = _winapi.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
                self.addCleanup(_winapi.CloseHandle, child)
                self.assertEqual(_winapi.WaitForSingleObject(child, 0), 258)
            proc.kill()
            proc.wait(3)
            if os.name == "nt":
                self.assertEqual(_winapi.WaitForSingleObject(child, 3000), 0)
            from workbench.store import Lock

            for _ in range(100):
                try:
                    acquired = Lock(lease)
                    acquired.close()
                    break
                except Block:
                    time.sleep(0.02)
            else:
                self.fail("lease not released")
            p = Path("/proc") / str(pid) / "status"
            if p.exists():
                self.assertIn("Z (zombie)", p.read_text())
            elif sys.platform == "darwin":
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
        finally:
            proc.kill()
            proc.wait(2)
