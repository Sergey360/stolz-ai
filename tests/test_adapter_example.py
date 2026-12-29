"""Exercise the public adapter recipe without changing production defaults."""

from contextlib import ExitStack
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from examples.adapter import EXAMPLE, Lesson
from workbench import providers
from workbench.runner import Block


class AdapterExample(unittest.TestCase):
    def setUp(self):
        store = Mock()
        store.setting.return_value = False
        self.registry = providers.Registry(SimpleNamespace(store=store))
        self.task = dict(
            route="cli", connectionId=EXAMPLE.id, connection=EXAMPLE.snapshot()
        )
        with self.assertRaises(Block):
            self.registry.resolve(self.task)
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict(providers.PROFILES, {EXAMPLE.id: EXAMPLE}))
        stack.enter_context(patch.dict(providers.EXTERNAL, {EXAMPLE.id: EXAMPLE}))
        self.registry.adapters[EXAMPLE.id] = Lesson()
        self.adapter = self.registry.resolve(self.task)

    def test_catalog(self):
        self.assertEqual(self.adapter.catalog()["models"], [{"id": "fixture-small"}])
        self.assertFalse(self.registry.waiting(self.task))
        with self.assertRaises(Block):
            self.adapter.command()
        with self.assertRaises(Block):
            self.adapter.evaluate({}, "", None, 1, None)

    def test_dispatch_and_close(self):
        calls = []
        dialog = self.adapter.conversation(self.task, None, lambda: calls.append("check"), 1)
        reply = dialog.ask("sample", lambda: calls.append("send"))
        self.assertEqual(reply, "Local example completed")
        self.assertEqual(calls, ["check", "send"])
        dialog.close()
        with self.assertRaises(Block):
            dialog.ask("sample", lambda: self.fail("closed dialog dispatched"))

    def test_changed_recipient(self):
        dialog = self.adapter.conversation(self.task, None, lambda: None, 1)
        self.task["connection"]["recipient"] = "other"
        with self.assertRaises(Block):
            dialog.ask("sample", lambda: self.fail("wrong recipient"))
        with self.assertRaises(Block):
            self.registry.resolve(self.task)

    def test_stopped_before_send(self):
        check = Mock(side_effect=Block("stopped"))
        dialog = self.adapter.conversation(self.task, None, check, 1)
        with self.assertRaises(Block):
            dialog.ask("sample", lambda: self.fail("stopped operation dispatched"))
