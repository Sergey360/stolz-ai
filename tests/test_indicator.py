"""The system menu is separate from task execution and the user's prompt."""

import json
import tempfile
import unittest
from pathlib import Path

from desktop import trial
from desktop.session import Indicator, Session
from workbench import questions
from workbench.desktop_link import Local, Offline, Refused


class IndicatorTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home, self.key, server = self.enterContext(trial.laboratory(folder, count=2))
        self.store = server.app.store
        self.client = Local(home)
        self.shell = Indicator(self.client)
        self.first = self.shell.act({"op": "pulse", "allow": True})

    def pulse(self, available=True):
        return self.shell.act({"op": "pulse", "allow": available})

    def enable(self):
        return self.shell.act(
            {"op": "set", "key": "notifications", "value": True, "revision": 0}
        )

    def question(self, key=None, auto=False):
        item = self.store.get(key or self.key)
        questions.pending(item, questions.normalized([{"question": trial.QUESTION}]))
        item["question"]["auto"] = auto
        self.store.save(item, "question", trial.QUESTION)
        return item

    def test_denial_no_replay_no_user_content(self):
        self.assertFalse(self.first["options"]["notifications"])
        self.assertNotIn("notice", self.first)
        self.assertNotIn(trial.GOAL, json.dumps(self.first, ensure_ascii=False))
        self.question()
        self.assertNotIn("notice", self.pulse())
        self.assertNotIn("notice", self.enable())
        self.assertTrue(self.pulse()["idle"])
        with self.assertRaises(Refused):
            self.enable()
        with self.assertRaises(Refused):
            self.shell.act({"op": "send", "body": "No"})
        self.question()
        status = self.pulse(False)
        self.assertNotIn("notice", status)
        self.assertEqual(status["counts"]["questions"], 1)
        self.assertTrue(self.pulse()["idle"])

    def test_delivery_attempt_is_stable_even_if_response_is_lost(self):
        self.enable()
        form = self.question()["question"]
        before = self.shell.cursor
        reply = self.pulse()
        self.assertEqual(reply["notice"]["kind"], "question")
        for value in (trial.QUESTION, trial.GOAL, form["id"], str(self.store.home)):
            self.assertNotIn(value, json.dumps(reply, ensure_ascii=False))
        self.shell.cursor = before
        self.assertFalse(self.pulse().get("notice"))
        self.store.notify(self.key)
        self.assertFalse(self.pulse().get("notice"))
        event = reply["notice"]["event"]
        self.store.mark_read(self.key, event)
        self.assertEqual(self.pulse()["counts"]["questions"], 1)
        self.assertEqual(self.store.get(self.key)["question"]["id"], form["id"])
        self.question()
        self.assertNotEqual(self.pulse()["notice"]["event"], event)

    def test_open_only_current_event_and_profile(self):
        self.enable()
        self.question()
        notice = self.pulse()["notice"]
        tab = Session(self.client)
        tab.act({"op": "sync"})
        data = dict(notice, op="notification", profile=self.first["profile"])
        self.assertEqual(tab.act(data)["current"]["id"], self.key)
        self.assertIn("inbox", tab.act(dict(data, profile="foreign")))
        self.assertIn("inbox", tab.act(dict(data, event="https://example.invalid/event")))
        self.question()
        self.assertIn("inbox", tab.act(data))
        self.assertTrue(self.store.get(self.key)["question"])
        self.assertFalse(self.store.cards([self.key])[0]["seen"])

    def test_reconnect_cannot_switch_profile_or_set_preferences(self):
        tab = Session(self.client)
        with self.assertRaises(Offline):
            tab.act({"op": "sync", "expectedProfile": "different"})
        with self.assertRaises(Refused):
            Indicator(self.client).act({"op": "pulse", "expectedProfile": "different"})
        self.shell.profile = "different"
        with self.assertRaises(Refused):
            self.pulse()
        with self.assertRaises(Refused):
            self.enable()
        self.assertFalse(
            Indicator(self.client).act({"op": "pulse"})["options"]["notifications"]
        )

    def test_a_superseded_event_cannot_redirect_the_next_answer(self):
        other = next(c["id"] for c in self.store.cards() if c["id"] != self.key)
        self.enable()
        self.question(other)
        notice = self.pulse()["notice"]
        tab = Session(self.client)
        tab.act({"op": "sync"})

        def interrupted(method, **data):
            value = self.client.call(method, **data)
            if method == "desktop-target":
                self.question(other)
            return value

        tab.call = interrupted
        reply = tab.act(dict(notice, op="notification", profile=self.first["profile"]))
        self.assertIn("inbox", reply)
        self.assertEqual(tab.id, self.key)
        self.assertEqual(tab.task["id"], self.key)

    def test_automation_gap_burst_and_language(self):
        self.enable()
        self.question(auto=True)
        self.assertFalse(self.pulse().get("notice"))
        self.question()
        other = next(c["id"] for c in self.store.cards() if c["id"] != self.key)
        self.question(other)
        self.assertEqual(self.pulse()["notice"], {"kind": "batch"})
        for _ in range(1030):
            self.store.notify(self.key)
        status = self.pulse()
        self.assertTrue(status["gap"])
        self.assertEqual(status["counts"]["questions"], 2)
        self.assertFalse(status.get("notice"))
        self.client.call("settings", values={"language": "en"}, revision=0)
        self.assertIn("words", self.pulse())
        self.assertEqual(
            self.store.get(self.key)["question"]["items"][0]["question"], trial.QUESTION
        )
