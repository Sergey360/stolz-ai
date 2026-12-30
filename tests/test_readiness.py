"""PRD03-05. Exercise the service with isolated processes and a local HTTP peer."""

import json
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.api_endpoint import completion, endpoint
from tests.managed_peer import Peer
from tests.test_models import executable
from tests.test_qwen import QwenPeer
from workbench import clients, probes, readiness
from workbench.engine import Engine
from workbench.paths import Block
from workbench.server import api


class Readiness(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.srv = self.enterContext(endpoint())
        self.app = Engine(self.base / "state", executable("readiness"), api_variables={})
        self.addCleanup(lambda: self.app.close())
        self.profiles = self.app.api_steps.profiles
        self.secret = uuid.uuid4().hex
        self.cfg = dict(name="Private Profile", base=self.srv.base, auth="memory", credential=self.secret,
                        model="writer", efforts=["high"], effort="high", protocol="chat", standalone=True)
        self.row = self.profiles.save(self.cfg)
        self.key = self.row["id"]
        self.enterContext(patch("workbench.clients.directories", return_value=[]))

    def api(self, action, **data):
        return api(SimpleNamespace(app=self.app), "readiness-" + action, data)

    def entry(self, key=None):
        return next(x for x in self.api("list")["entries"] if x["key"] == (key or self.key))

    def target(self, key=None):
        row = self.entry(key)
        return dict(key=row["key"], generation=row["generation"])

    def finish(self, key=None):
        with self.app.store.mutex:
            job = self.app.readiness.jobs.get(key or self.key)
        if job:
            job.thread.join(6)
            self.assertFalse(job.thread.is_alive())
        return self.entry(key)

    def catalog(self, key=None):
        self.api("check", **self.target(key))
        return self.finish(key)["catalog"]["code"]

    def preview(self, key=None, **kw):
        return self.api("preview", **self.target(key),
                        **dict(dict(role="reviewer", model="writer", effort="high"), **kw))

    def probe(self, key=None, **kw):
        ticket = self.preview(key, **kw)["ticket"]
        self.api("run", ticket=ticket, confirmed=True)
        return self.finish(key)["probe"]["code"]

    def test_auth_permissions_catalog_and_missing_options(self):
        for status, expected in [(401, "signin"), (403, "forbidden"), (404, "noCatalog"),
                                 (429, "quota"), (500, "server"), (302, "redirect")]:
            self.srv.code = status
            self.srv.response = {"details": self.secret + str(self.base)}
            self.assertEqual(self.catalog(), expected)
        self.srv.code = 200
        self.srv.response = {"data": [{"id": "other"}]}
        self.assertEqual(self.catalog(), "model")
        self.srv.response = {"data": [{"id": "writer"}]}
        self.assertEqual(self.catalog(), "effort")
        with self.assertRaises(Block):
            self.preview()
        self.srv.response = None
        self.assertEqual(self.catalog(), "catalog")
        self.assertNotIn("probe", self.entry())
        self.profiles.keys.clear()
        before = len(self.srv.calls)
        self.assertEqual(self.catalog(), "signin")
        self.assertEqual(len(self.srv.calls), before)
        (self.app.home / "policy.json").write_text('{"disabled":["diagnostics"]}')
        with self.assertRaises(Block):
            self.catalog()
        self.assertEqual(len(self.srv.calls), before)

    def test_preview_binding_no_context_no_fabricated_effort(self):
        self.assertEqual(self.catalog(), "catalog")
        token = self.preview()
        self.assertEqual(token["recipient"], self.srv.base.split("/")[2])
        args = dict(confirmed=True, ticket=token["ticket"])
        with self.assertRaises(Block):
            self.api("run", **args, model="other")
        with self.assertRaises(Block):
            self.preview(role="primary")
        self.assertEqual(len(self.srv.calls), 1)
        self.srv.response = dict(completion("STOLZ_OK"), model="writer")
        self.api("run", **args)
        self.assertEqual(self.finish()["probe"]["code"], "effortUnverified")
        with self.assertRaises(Block):
            self.api("run", **args)
        path, body, auth = self.srv.calls[-1]
        self.assertEqual(auth, "Bearer " + self.secret)
        self.assertTrue(path.endswith("/chat/completions"))
        self.assertEqual(body, dict(model="writer", reasoning_effort="high", messages=[
            dict(role="system", content=probes.INSTRUCTION), dict(role="user", content=probes.PROMPT),
        ]))
        self.assertEqual(token["request"], "\n".join(x["content"] for x in body["messages"]))
        self.srv.response["reasoning_effort"] = "high"
        self.assertEqual(self.probe(), "answered")
        self.srv.response.pop("model")
        self.assertEqual(self.probe(), "modelUnverified")
        report = json.dumps(self.api("report"))
        for secret in (self.secret, "writer", str(self.base), "Private Profile", "127.0.0.1",
                       self.key, "STOLZ_OK"):
            self.assertNotIn(secret, report)

    def test_confirmed_message_probe_cannot_move_to_replaced_key(self):
        name = "STOLZ_API_KEY_TRIAL"
        self.profiles.variables[name] = self.secret
        self.profiles.save(dict(self.cfg, profile=self.key, revision=1, protocol="messages",
                                variable=name, auth="env", credential=""))
        ticket = self.preview()["ticket"]
        self.profiles.variables[name] = uuid.uuid4().hex
        with self.assertRaises(Block):
            self.api("run", ticket=ticket, confirmed=True)
        self.assertFalse(self.srv.calls)

    def test_lost_probe_is_held_across_days_until_owner_reconciles_once(self):
        self.profiles.save(dict(self.cfg, profile=self.key, revision=1, billing=dict(group="one", daily=1)))
        self.srv.disappear = True
        self.assertEqual(self.probe(), "unknown")
        api_call = self.app.api_steps.handle
        info = api_call("api-profiles", {})
        receipt, = info["reviews"]
        self.assertEqual(receipt["kind"], "probe")
        self.assertNotIn(self.secret, str(receipt))
        self.assertEqual(info["profiles"][0]["balance"]["held"], 1)
        self.app.close()
        self.app = Engine(self.base / "state")
        api_call = self.app.api_steps.handle
        next_day = time.time() + 86401
        with patch("workbench.provider_budget.time.time", return_value=next_day):
            self.assertEqual(api_call("api-profiles", {})["profiles"][0]["balance"]["left"], 0)
            command = dict(receipt=receipt["receipt"])
            with self.assertRaises(Block):
                api_call("api-review-charge", command)
            api_call("api-review-charge", dict(command, reviewed=True))
            with self.assertRaises(Block):
                api_call("api-review-charge", dict(command, reviewed=True))
            info = api_call("api-profiles", {})
            self.assertFalse(info["reviews"])
            self.assertEqual(info["profiles"][0]["balance"]["left"], 1)
        self.assertEqual(api_call("api-profiles", {})["profiles"][0]["balance"]["spent"], 1)
        self.assertEqual(len(self.srv.calls), 1)

    def test_rejected_probe_counts_for_one_day_and_needs_no_review(self):
        self.profiles.save(dict(self.cfg, profile=self.key, revision=1, billing=dict(group="one", daily=1)))
        self.srv.code = 429
        self.assertEqual(self.probe(), "quota")
        info = self.app.api_steps.handle("api-profiles", {})
        self.assertFalse(info["reviews"])
        self.assertEqual(info["profiles"][0]["balance"]["spent"], 1)
        self.assertEqual(self.probe(), "quota")
        self.assertEqual(len(self.srv.calls), 1)

    def test_unknown_after_disconnect_requires_fresh_confirmation(self):
        self.srv.disappear = True
        self.assertEqual(self.probe(), "unknown")
        token = self.preview()
        self.assertTrue(token["uncertain"])
        self.app.close()
        self.app = Engine(self.base / "state")
        with self.assertRaises(Block):
            self.api("run", ticket=token["ticket"], confirmed=True)
        self.assertTrue(self.preview()["uncertain"])
        self.assertEqual(len(self.srv.calls), 1)

    def test_profile_changed_while_waiting_and_during_response(self):
        token = self.preview()
        row = self.profiles.save(dict(self.cfg, profile=self.key, revision=1))
        with self.assertRaises(Block):
            self.api("run", ticket=token["ticket"], confirmed=True)
        self.assertEqual(self.srv.calls, [])
        self.srv.delay = True
        self.api("check", **self.target())
        self.assertTrue(self.srv.entered.wait(3))
        self.profiles.save(dict(self.cfg, profile=self.key, revision=row["revision"]))
        self.srv.release.set()
        self.assertNotIn("catalog", self.finish())
        self.assertEqual(self.catalog(), "catalog")
        with patch("workbench.readiness.time.time", return_value=time.time() + readiness.TTL + 1):
            self.assertEqual(self.entry()["catalog"]["stale"], "expired")
        self.assertNotIn("stale", self.entry()["catalog"])

    def test_actual_child_catalog_giga_probe_and_login_generation(self):
        key = "gigacode"
        self.assertEqual(self.catalog(key), "catalog")
        self.assertEqual(self.probe(key, role="primary", model="fast", effort="low"), "answered")
        self.app.providers.adapters[key].auth.set_pending(True)
        self.assertEqual(self.entry(key)["probe"]["stale"], "changed")
        self.app.argv = executable("no-catalog")
        self.assertEqual(self.catalog(key), "version")

    def test_hung_cli_cannot_block_other_connections(self):
        self.app.argv = [sys.executable, "-IB", "-c", "import time;time.sleep(20)"]
        with patch.object(readiness, "TIMEOUT", 1.5):
            token = self.api("check", **self.target("gigacode"))
            with self.assertRaises(Block):
                self.api("check", **self.target("gigacode"))
            self.assertEqual(self.catalog(), "catalog")
            with self.assertRaises(Block):
                self.app.idle()
            self.assertEqual(self.finish("gigacode")["catalog"]["code"], "timeout")
            self.assertFalse(self.api("stop", **token)["stopped"])
            token = self.api("check", **self.target("gigacode"))
            self.assertTrue(self.api("stop", **token)["stopped"])
            self.assertEqual(self.finish("gigacode")["catalog"]["code"], "cancelled")

    def test_generation_changes_cannot_approve_new_launcher(self):
        self.assertEqual(self.catalog("gigacode"), "catalog")
        token = self.preview("gigacode", role="primary", model="fast", effort="low")
        self.app.argv = executable("wrong")
        with self.assertRaises(Block):
            self.api("run", ticket=token["ticket"], confirmed=True)
        self.assertEqual(self.entry("gigacode")["catalog"]["stale"], "changed")

    def test_same_fixed_path_changed_after_probe(self):
        launcher = self.base / clients.names("gigacode")[0]
        launcher.write_bytes(b"fixture")
        self.app.argv = [str(launcher)]
        with patch("workbench.probes.run", return_value="catalog"):
            self.assertEqual(self.catalog("gigacode"), "catalog")
        launcher.write_bytes(b"replacement")
        self.assertEqual(self.entry("gigacode")["catalog"]["stale"], "changed")

    def test_catalog_and_isolated_probe_managed_clients(self):
        for peer in (Peer(), QwenPeer()):
            key = peer.key
            launcher = self.base / clients.names(key)[0]
            launcher.write_text("test launcher")
            launcher.chmod(0o700)
            with self.subTest(key), peer.installed(), patch(
                "workbench.clients.directories", return_value=[(self.base, "PATH 1")]
            ), patch("workbench.providers.executable", new=clients.default):
                peer.mode = "login"
                self.assertEqual(self.catalog(key), "signin")
                peer.mode = ""
                self.assertEqual(self.catalog(key), "catalog")
                self.assertEqual(self.probe(key), "answered")
                self.assertEqual(peer.sent[-1][1], probes.preview(key) if key == "qwen" else probes.TEST)
                peer.mode = "account"
                self.assertEqual(self.probe(key), "changed")
                self.assertEqual(len(peer.sent), 1)
