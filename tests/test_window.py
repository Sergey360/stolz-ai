"""CT01–CT05. The mock control channel never certifies a real GigaCode command."""

import time
from unittest.mock import patch

from tests.fixture import Workspace
from tests.test_interaction import peer
from workbench import window
from workbench.engine import Engine
from workbench.paths import Block


def observation(used):
    return dict(
        subtype="get_context_usage",
        modelName="controlled",
        totalTokens=used,
        contextWindowSize=100000,
        isEstimated=False,
        breakdown=dict(thresholds={"auto": 85000}),
    )


class TestChannel:
    __test__ = False
    version = "1.2.3"
    channel = "stream-json"
    model = "controlled"

    def __init__(self, t):
        self.binding = window.binding(t)
        self.sent = []
        self.free = True
        self.outcome = "ok"
        self.after = 75000

    def idle(self):
        return self.free

    def count_input(self, prompt):
        return len(prompt)

    def send_control(self, key, deadline):
        assert time.monotonic() < deadline
        self.sent.append(key)

    def result(self, key, deadline, guard):
        guard()
        if self.outcome == "timeout":
            raise TimeoutError()
        session = "other" if self.outcome == "other" else "testid"
        return dict(
            id=key,
            status="ok" if self.outcome == "other" else self.outcome,
            session=session,
            usage=observation(self.after),
        )


class Window(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())

    def running(self, used=80000):
        key = self.app.submit(
            dict(
                root=str(self.root),
                goal="Check",
                mode="analysis",
                route="cli",
                window=dict(mode="auto", suggest=70, auto=80),
            )
        )
        t = self.app.store.get(key)
        t.update(state="running", session="testid", generation=2)
        caps = window.capabilities(
            t,
            dict(version="1.2.3", capabilities={"can_get_context_usage": True}),
            "stream-json",
        )
        self.assertFalse(caps["compress"])
        self.assertTrue(caps["usage"])
        caps["compress"] = True
        self.measure(t, used)
        self.app.store.save(t)
        return t, TestChannel(t)

    def measure(self, t, used):
        self.assertTrue(
            window.measure(t, observation(used), sid=t["session"], model="controlled")
        )

    def test_budget_not_percentage(self):
        t, c = self.running()
        self.assertEqual(window.assessment(t, 3000, reserve=0), "room")
        self.assertEqual(window.assessment(t, 5000, reserve=0), "risk")
        self.assertEqual(
            window.assessment(t, 5000, reserve=0, continuing=False), "finished"
        )
        self.measure(t, 67000)
        self.assertEqual(window.assessment(t, 20000, reserve=0), "split")
        prompt = window.prepare(
            self.app, t, lambda: "short" if t.get("reduceInput") else "a" * 20000, c
        )
        self.assertEqual(prompt, "short")
        self.assertFalse(c.sent)
        self.measure(t, 84000)
        with self.assertRaisesRegex(Block, "резерв"):
            window.prepare(self.app, t, lambda: "keep all rules")
        self.assertFalse(c.sent)
        self.assertEqual(t["windowForecast"], "split")

    def test_separate_prompt_and_action_episodes(self):
        t, c = self.running(95000)
        token = window.view(t)["notice"]
        window.prepare(self.app, t, lambda: "next", c)
        self.assertEqual(len(c.sent), 1)
        self.assertEqual(t["compaction"]["state"], "reduced")
        self.assertEqual(t["compaction"]["after"], 75000)
        self.assertEqual(window.view(t)["notice"], token)
        t["window"].pop("notice")
        # The Windows clock may return the same instant for both events.
        # Check both sides of the freshness guard without sleeping.
        sample = t["compaction"]["at"]
        with patch("workbench.window.time.time", return_value=sample):
            self.measure(t, 85000)
            t["usefulSteps"] = 1
            with self.assertRaisesRegex(Block, "Повтор"):
                window.compact(self.app, t, c, 2000)
        with patch("workbench.window.time.time", return_value=sample + 1):
            self.measure(t, 85000)
            t["usefulSteps"] = 0
            with self.assertRaisesRegex(Block, "Повтор"):
                window.compact(self.app, t, c, 2000)
            t["usefulSteps"] = 1
            self.assertNotIn("notice", window.view(t))
            self.assertEqual(window.compact(self.app, t, c, 2000), "reduced")
        self.assertEqual(len(set(c.sent)), 2)
        self.assertEqual(t["session"], "testid")

    def test_noop_id_and_revocation(self):
        t, c = self.running(40000)
        self.assertNotIn("notice", window.view(t))
        c.free = False
        with self.assertRaises(Block):
            window.compact(self.app, t, c, 1, explicit=True)
        c.free = True
        c.version = "1.2.4"
        with self.assertRaises(Block):
            window.compact(self.app, t, c, 1, explicit=True)
        self.assertFalse(c.sent)
        c.version = "1.2.3"
        self.assertEqual(window.compact(self.app, t, c, 1, explicit=True), "noop")
        self.measure(t, 90000)
        t["usefulSteps"] = 2
        with self.assertRaises(Block):
            window.compact(self.app, t, c, 2400)
        self.assertEqual(len(c.sent), 1)

    def test_unknown_survives_restart(self):
        for result in ("other", "timeout"):
            t, c = self.running(91000)
            c.outcome = result
            with self.assertRaises(Block):
                window.compact(self.app, t, c, 2)
            self.assertEqual(t["compaction"]["state"], "unknown")
            self.app.close()
            self.app = Engine(self.home)
            current = self.app.store.get(t["id"])
            self.assertEqual(current["state"], "blocked")
            with self.assertRaises(Block):
                self.app.control(t["id"], "resume")
            self.assertEqual(len(c.sent), 1)
            self.app.control(
                t["id"],
                "reconcile",
                "Session checked",
                current["revision"],
                current["generation"],
            )
            self.app.control(t["id"], "cancel")

    def test_contradictory_sample_and_wrong_role(self):
        t, c = self.running(69000)
        self.assertFalse(
            window.measure(
                t,
                observation(98000),
                sid=t["session"],
                role="delegate",
                model="controlled",
            )
        )
        self.assertEqual(window.view(t)["used"], 69000)
        sample = dict(
            observation(0),
            breakdown=dict(systemPrompt=4808, skills=1469),
            isEstimated=True,
        )
        self.assertFalse(
            window.measure(t, sample, sid=t["session"], model="controlled")
        )
        self.assertNotIn("percent", window.view(t))
        self.assertFalse(c.sent)

    def test_live_channel_multiplex_simulated(self):
        for mode, expected in (
            ("estimate", "estimated"),
            ("bad", "incompatible"),
            ("error", "unavailable"),
            ("timeout", "unavailable"),
            ("exact", "exact"),
        ):
            self.app.argv = peer("usage-" + mode)
            key = self.app.submit(
                dict(
                    root=str(self.root),
                    goal="No actions",
                    route="auto",
                    mode="agent",
                    window=dict(mode="auto", suggest=70, auto=80),
                )
            )
            self.app.drive(key)
            t = self.app.store.get(key)
            self.assertEqual(t["state"], "review", t["reason"])
            reading = window.view(t)
            self.assertEqual(reading["status"], expected)
            if expected in ("estimated", "exact"):
                self.assertEqual(reading["percent"], 82)
                self.assertTrue(reading["notice"])
            else:
                self.assertNotIn("percent", reading)
            self.assertFalse(t["capabilities"]["primary"]["compress"])
            self.assertFalse(t.get("compaction"))
            self.assertTrue(
                any(row["kind"] == "allow" for row in self.app.store.history(key))
            )
            self.app.control(key, "cancel")
