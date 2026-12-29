import json
import sys
from pathlib import Path
from unittest.mock import patch

from tests.fixture import Workspace
from tests.test_interaction import peer
from workbench import models
from workbench.engine import Engine
from workbench.runner import Block
from workbench.server import Server, api

FAST = dict(id="fast", effort="low")
PRO = dict(id="pro", effort="high")


def executable(mode):
    return [
        sys.executable,
        "-IB",
        str(Path(__file__).with_name("model_peer.py").resolve()),
        mode,
    ]


class TaskModels(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, executable("models"))
        self.addCleanup(lambda: self.app.close())
        self.job = dict(
            root=str(self.root),
            goal="Pick B",
            mode="agent",
            route="auto",
            answerBy="agent",
            models=dict(primary=FAST, delegate=PRO),
        )

    def submit(self, scenario="models", **kw):
        self.app.argv = executable(scenario)
        key = self.app.submit(dict(self.job, **kw))
        self.app.drive(key)
        return self.app.store.get(key)

    def test_native_and_delegate_after_restart(self):
        t = self.submit()
        self.assertEqual(t["state"], "queued", t["reason"])
        self.app.close()
        self.app = Engine(self.home, executable("models"))
        self.app.drive(t["id"])
        end = self.app.store.get(t["id"])
        self.assertEqual(end["state"], "review", end["reason"])
        self.assertEqual(end["appliedModels"], {"primary": FAST, "delegate": PRO})
        self.assertEqual(t["session"], end["session"])

    def test_controlled_and_steps(self):
        for route in ("cli", "steps"):
            end = self.submit(
                mode="analysis", route=route, answerBy="user", models=dict(primary=FAST)
            )
            self.assertEqual(end["state"], "done", end["reason"])
            self.assertEqual(end["appliedModels"], {"primary": FAST})
            self.assertEqual(bool(end["session"]), route == "cli")
            if route == "cli":
                self.assertEqual(len(end["used_sessions"]), 1)

    def test_no_effort_inherit_and_legacy(self):
        for scenario, config in [
            ("no-effort", dict(primary={"id": "fast"}, delegate={"id": "pro"})),
            ("inherit", dict(primary=FAST)),
        ]:
            t = self.submit(scenario, models=config)
            self.assertEqual(t["state"], "queued", t["reason"])
            self.app.drive(t["id"])
            end = self.app.store.get(t["id"])
            self.assertEqual(end["state"], "review", end["reason"])
            self.assertEqual(
                end["appliedModels"]["delegate"], config.get("delegate", FAST)
            )
        self.app.argv = peer("ask")
        key = self.app.submit(dict(self.job, models={}))
        t = self.app.store.get(key)
        for k in ("models", "progress", "consultation"):
            t.pop(k, None)
        self.app.store.save(t)
        with patch(
            "workbench.models.Session", side_effect=AssertionError("unexpected picker")
        ):
            self.app.drive(key)
            self.app.drive(key)
        self.assertEqual(self.app.store.get(key)["state"], "review")

    def test_catalog_without_http_service(self):
        with Server(self.app) as server:
            self.assertEqual(
                api(server, "models", {}),
                dict(
                    models=[
                        dict(id="fast", efforts=["low"]),
                        dict(id="pro", efforts=["medium", "high"]),
                    ]
                ),
            )
            self.app.argv = executable("no-effort")
            self.assertFalse(models.catalog(self.app)["models"][0]["efforts"])
            self.app.argv = executable("no-catalog")
            with self.assertRaisesRegex(Block, "не поддерживает"):
                models.catalog(self.app)
            self.assertFalse(self.app.store.all())

    def test_incompatible_before_prompt(self):
        for mode, choice in (
            ("wrong", FAST),
            ("no-effort", FAST),
            ("no-catalog", FAST),
            ("models", dict(id="fast", effort="high")),
            ("models", dict(id="missing")),
        ):
            end = self.submit(mode, models={"primary": choice})
            self.assertEqual(end["state"], "blocked")
            self.assertFalse(end.get("nativePending"), end["reason"])
            self.assertFalse(end.get("session"))
            self.assertFalse(end.get("appliedModels"))

    def test_delegate_failure_falls_back_to_owner(self):
        t = self.submit(
            models={"primary": FAST, "delegate": dict(id="pro", effort="max")}
        )
        self.app.drive(t["id"])
        end = self.app.store.get(t["id"])
        self.assertEqual(end["state"], "blocked")
        self.assertIn("reasoning", end["reason"])
        self.assertFalse(end["decisions"])
        self.assertFalse(end["question"]["auto"])

    def test_model_drift_denies_tools(self):
        t = self.submit("swap")
        self.assertEqual(t["state"], "blocked")
        self.assertIn("модель", t["reason"])
        self.assertFalse(
            any(x["kind"] == "allow" for x in self.app.store.history(t["id"]))
        )

    def test_policy_revoked_during_selection(self):
        from workbench.runner import Child

        sent = []
        send = Child.send

        def record(child, data, *a, **kw):
            payload = json.loads(data)
            if payload.get("request", {}).get("subtype") == "set_model":
                (self.home / "policy.json").write_text(
                    json.dumps({"disabled": ["cli"]})
                )
            sent.append(payload["type"])
            return send(child, data, *a, **kw)

        with patch.object(Child, "send", record):
            row = self.submit(mode="analysis", route="cli")
        self.assertIn("разрешения", row["reason"])
        self.assertNotIn("user", sent)
        self.assertEqual(row["state"], "blocked")

    def test_model_policy_and_validation(self):
        for value in (
            True,
            ["bad"],
            {},
            {"id": "a", "effort": "auto"},
            {"id": "a", "other": 1},
            {"id": "x\nbad"},
            {"effort": "high"},
        ):
            with self.assertRaises(Block):
                if value == {}:
                    self.app.submit(dict(self.request, models=dict(primary=FAST)))
                else:
                    self.app.submit(dict(self.job, models=dict(delegate=value)))
        (self.home / "policy.json").write_text(json.dumps({"disabled": ["models"]}))
        with self.assertRaises(Block):
            self.app.submit(self.job)
        with self.assertRaises(Block):
            models.catalog(self.app)
        self.assertTrue(self.app.submit(dict(self.job, models={})))
