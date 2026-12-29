"""Interactive client, synthetic profiles only. No provider, real user or foreground terminal."""

import json
import os
import signal
import sys
import unittest
from unittest.mock import patch

from workbench import preferences, questions
from workbench.server import api
from workbench.terminal import Client
from workbench.terminal_io import END_PASTE, START_PASTE, Keys
from workbench.terminal_layout import fit, paint, transcript, width, wrap
from workbench.terminal_protocol import Fault
from workbench.terminal_ui import Workspace

from . import test_terminal as cli_tests
from .terminal_console import Console


class Input(unittest.TestCase):
    def test_fragmented_paste_is_data_only(self):
        keys = Keys()
        text = "Пример\r\ne\u0301横😃 и 👩\u200d💻\x1b[17~\x1b]52;c;x\a"
        self.assertEqual(keys.feed(START_PASTE[:3], 1), [])
        self.assertEqual(keys.feed(START_PASTE[3:] + text + END_PASTE[:2], 1.01), [])
        self.assertEqual(keys.feed("", 4.0), [])
        self.assertEqual(
            keys.feed(END_PASTE[2:] + "\x1b[17~\t\r", 5),
            [("paste", "Пример\ne\u0301横😃 и 👩\u200d💻")],
        )
        self.assertEqual(keys.feed("\x1b[17~", 6), [("send", "")])
        self.assertEqual(keys.feed("\x1b[17~" + START_PASTE + "fragment", 7), [])
        self.assertEqual(keys.feed("\x03", 7.5), [("interrupt", "")])
        self.assertFalse(keys.pasting)
        self.assertEqual(keys.feed(START_PASTE + "x" * 65537, 8), [])
        self.assertEqual(keys.feed(END_PASTE, 9), [("overflow", "")])
        self.assertEqual(keys.feed("ok", 10), [("text", "ok")])

    def test_no_send_for_batched_input_or_unknown_escape(self):
        keys = Keys()
        for value in (
            "hello\t\r",
            "\t\r",
            "\x1b[17~\r",
            "\x1b[Z\x1b[17~",
            "\x1b[999~\x1b[17~",
            "ok\x1b[17~",
            "\r\r",
        ):
            with self.subTest(value=value):
                self.assertFalse(
                    {"enter", "send", "discard"}.intersection(e[0] for e in keys.feed(value, 2))
                )
        self.assertEqual(keys.feed("\x1b", 3), [])
        self.assertEqual(keys.feed("[A", 3.02), [("up", "")])
        self.assertEqual(keys.feed("\x1b", 4), [])
        self.assertEqual(keys.feed("", 4.2), [("escape", "")])

    def test_unicode_cells_and_output_control_sequences(self):
        self.assertEqual(wrap("жe\u0301横\n新\n", 4, 6), (["жe\u0301横", "新", ""], (1, 2)))
        self.assertEqual(wrap("a横b", 4, 3), (["a横b", ""], (1, 0)))
        self.assertEqual(wrap("a横b", 2)[0], ["a", "横", "b"])
        for n in range(1, 16):
            clipped = fit("План e\u0301横っ。🔥", n)
            self.assertEqual(sum(map(width, clipped)), n)
        untrusted = "\x1b]52;c;fake\x07\x1b[2J\x9b31m\u202elabel\0"
        self.assertEqual(fit(untrusted, 8).strip(), "label")
        self.assertNotIn("\x1b", "".join(wrap(untrusted, 8)[0]))

    def test_redirected_and_plain_client_dont_consult_profile(self):
        for args in (["tui"], ["tui", "--plain"], ["tui", "--no-color", "--lang", "en"]):
            code, out, err = cli_tests.cli(*args, location=lambda: self.fail("opened profile"))
            self.assertEqual((code, out), (3, ""))
            self.assertIn("stolz task list --plain", err)


class Session(cli_tests.ServiceCase):
    def setUp(self):
        super().setUp()
        self.group = preferences.navigate(
            self.store, {"revision": 0, "action": "add", "root": str(self.project)}
        )["added"]
        self.store.setting("workspace", {"route": "manual", "connectionId": "manual"})

    def workspace(self, lang="en"):
        return Workspace(Client(str(self.home), None), lang)

    def opened(self, lang="en"):
        app = self.workspace(lang)
        app.key("enter")
        app.key("enter")
        self.assertIsNotNone(app.detail)
        return app

    def question(self, items=None):
        key = self.create()
        task = self.store.get(key)
        questions.pending(
            task,
            questions.normalized(
                items
                or [
                    {"question": "Which?", "options": ["Alpha", "Beta"], "multiSelect": True},
                    {"question": "Explain?"},
                ]
            ),
        )
        self.store.save(task, "question", task["reason"])
        return key

    def draft(self, name):
        return preferences.draft(self.store, {"address": name})

    def saved(self, name, body, request="from-browser", version=0):
        return preferences.draft(
            self.store, {"address": name, "body": body, "request": request, "revision": version}
        )

    def sent(self):
        return self.store.db.execute("SELECT id,node,payload FROM inbox ORDER BY seq").fetchall()

    def disable(self, *flags):
        (self.home / "policy.json").write_text(json.dumps({"disabled": list(flags)}), "utf-8")


class Screens(Session):
    def test_project_to_new_goal_and_back_without_mouse(self):
        app = self.workspace("ru")
        self.assertIn("Проекты", paint(app, 80, 24, False))
        app.key("text", "?")
        self.assertIn("Ctrl+C", paint(app, 80, 24, False))
        app.key("escape")
        app.key("text", "/")
        app.key("text", "пАП")
        app.key("enter")
        self.assertEqual(app.current("projects")["id"], self.group)
        app.key("tab")
        self.assertIn("Здесь пока пусто", paint(app, 80, 24, False))
        app.key("text", "т")
        self.assertEqual(app.focus, "editor")
        self.assertIn("Анализ", paint(app, 80, 24, False))
        app.key("paste", "Строка один\n二")
        app.key("send")
        self.assertFalse(self.store.all())
        for size in [(80, 24), (140, 32), (36, 10), (120, 17), (80, 24)]:
            frame = paint(app, *size, False)
            self.assertNotIn("\x1b[36m", frame)
            if size == (36, 10):
                self.assertIn("54×17", frame)
            else:
                self.assertIn("Строка один", frame)
        app.key("enter")
        app.key("text", "Три")
        app.key("escape")
        self.assertEqual(app.focus, "tasks")
        goal = "Строка один\n二\nТри"
        self.assertEqual(self.draft("new:" + self.group)["body"], goal)
        app.key("new")
        self.assertEqual(app.editor.text, goal)
        app.paste_until = 0
        app.key("tab")
        self.assertEqual(app.focus, "submit")
        app.key("enter")
        key = app.detail["id"]
        self.assertEqual(self.store.get(key)["goal"], goal)
        self.assertEqual(app.current("tasks")["id"], key)
        self.assertEqual(self.draft("new:" + self.group)["body"], "")
        self.assertEqual(app.client.call("receipt", request=app.last)["operation"], "new")
        wide = paint(app, 150, 33, True)
        for word in (
            "Проекты",
            "Задачи",
            "Сообщение",
            "Профиль",
            "контекст",
            "очередь",
            "\x1b[1;96m",
        ):
            self.assertIn(word, wide)
        app.key("escape")
        app.key("backtab")
        app.key("escape")
        self.assertEqual(app.exit_code, 0)

    def test_search_waiting_and_answer_form_survive_restart(self):
        key = self.question()
        self.create(goal="Other")
        app = self.workspace()
        app.key("right")
        app.key("text", "w")
        self.assertEqual([item["id"] for item in app.tasks], [key])
        app.key("search")
        app.key("text", "wrong")
        self.assertFalse(app.visible("tasks"))
        app.key("escape")
        app.key("enter")
        self.assertEqual(app.focus, "options")
        self.assertIn("Which?", paint(app, 80, 24, False))
        app.key("text", " ")
        app.key("down")
        app.key("enter")
        app.key("next_part")
        self.assertEqual(app.focus, "editor")
        app.key("text", "Два")
        app.key("enter")
        app.key("text", "слова")
        app.key("previous_part")
        app.key("interrupt")
        self.assertEqual(app.exit_code, 130)
        self.assertIsNotNone(self.store.get(key)["question"])
        self.restart()
        app = self.workspace()
        app.key("enter")
        app.key("text", "w")
        app.key("enter")
        self.assertEqual(app.editor.choices, [0, 1])
        app.key("next_part")
        self.assertEqual(app.editor.text, "Два\nслова")
        app.key("send")
        self.assertFalse(self.store.get(key).get("question"))
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)
        self.assertEqual(app.client.call("receipt", request=app.last)["operation"], "answer")
        self.assertFalse(app.tasks)
        self.assertEqual(app.detail["id"], key)
        app.key("escape")
        app.key("text", "ц")
        self.assertEqual(len(app.tasks), 2)

    def test_long_form_view_and_history_paging(self):
        key = self.question(
            [
                {
                    "question": "Begin " + "Q" * 1250 + " Last",
                    "options": [{"label": "A", "description": "Details " + "D" * 900 + " Tail"}],
                }
            ]
        )
        app = self.opened()
        self.assertIn("PgUp", paint(app, 80, 24, False))
        app.key("page_up")
        self.assertIn("Tail", paint(app, 80, 24, False))
        for _ in range(8):
            app.key("page_up")
        self.assertEqual(app.scroll, 0)
        app.key("page_down")
        self.assertIsNotNone(app.scroll)
        app.key("options")
        self.assertIsNone(app.scroll)
        with self.assertRaisesRegex(Fault, "answer"):
            app.key("send")
        self.assertIsNotNone(self.store.get(key)["question"])

    def test_subtask_keyboard_and_exact_recipient(self):
        key, node = cli_tests.Writing.subtree(self)
        app = self.opened()
        app.key("text", "s")
        app.key("send")
        self.assertIn("Enter", app.notice)
        self.assertFalse(self.sent())
        self.assertIn("Subtasks", paint(app, 80, 24, False))
        app.key("down")
        app.key("enter")
        self.assertIsNone(app.editor)
        self.assertIn("Read only", paint(app, 80, 24, False))
        app.key("escape")
        app.key("tab")
        app.key("enter")
        self.assertEqual(app.detail["node"], node)
        app.key("enter")
        app.key("text", "subtask")
        app.key("send")
        self.assertEqual(self.sent(), [(key, node, "subtask")])
        app.key("escape")
        self.assertEqual(app.detail["node"], "")
        self.assertNotIn("subtask", transcript(app, 79))
        app.key("backtab")
        self.assertEqual(app.focus, "submit")
        app.key("backtab")
        app.key("text", "root")
        app.key("send")
        self.assertEqual(self.store.get(key)["parent"]["decisions"][-1], "root")

    def test_scroll_does_not_follow_new_data_until_end(self):
        key = self.create()
        task = self.store.get(key)
        for i in range(67):
            self.store.save(task, "user", f"Row-{i:02}")
        app = self.opened()
        paint(app, 80, 24, False)
        app.key("page_up")
        old = paint(app, 80, 24, False)
        self.store.save(task, "user", "Fresh row")
        app.refresh(force=True)
        self.assertEqual(old, paint(app, 80, 24, False))
        for _ in range(2):
            app.key("home")
            app.key("page_up")
            paint(app, 80, 24, False)
        app.key("home")
        self.assertIn("Row-00", paint(app, 80, 24, False))
        self.assertEqual(
            [row["text"] for row in app.detail["history"] if row["text"].startswith("Row-")],
            [f"Row-{i:02}" for i in range(67)],
        )
        app.key("end")
        self.assertIn("Fresh row", paint(app, 80, 24, False))
        self.assertIn("Row-66", paint(app, 80, 24, False))

    def test_editor_navigation_long_input_and_saved_body(self):
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "abc")
        app.key("enter")
        app.key("text", "de")
        app.key("up")
        app.key("delete")
        app.key("home")
        app.key("text", "f")
        app.key("end")
        app.key("down")
        app.key("backspace")
        self.assertEqual(app.editor.text, "fab\nd")
        self.assertTrue(app.tick(app.editor.due + 0.01))
        self.assertEqual(self.draft(f"task:{key}::chat")["body"], "fab\nd")
        app.key("text", "z")
        app.key("backspace")
        self.assertFalse(app.editor.dirty)
        app.key("text", "x" * 12000)
        with self.assertRaisesRegex(Fault, "limit"):
            app.key("send")
        self.assertFalse(self.sent())
        app.key("discard")
        self.assertTrue(app.editor.dirty)
        app.key("discard")
        self.assertEqual(app.editor.text, "fab\nd")
        self.assertFalse(app.editor.dirty)

    def test_escaped_title_answer_and_footer(self):
        key = self.create()
        task = self.store.get(key)
        task.update(
            state="done", result="\x1b]52;c;secret\x07\x1b[2Jplain\x9b32m\n\x1b]0;title\x07"
        )
        self.store.save(task, "finish", "finished")
        app = self.opened()
        app.tasks[0]["title"] = "\x1b]0;trick\x07"
        frame = paint(app, 140, 24, False)
        for unsafe in ("trick", "\x1b]", "secret", "\x1b[2J", "\x9b"):
            self.assertNotIn(unsafe, frame)
        self.assertIn("plain", frame)


class SharedState(Session):
    def test_browser_answer_does_not_turn_stale_reply_into_chat(self):
        key = self.question()
        app = self.opened()
        task = self.store.get(key)
        app.key("text", " ")
        app.key("next_part")
        app.key("text", "Local notes")
        api(
            self.srv,
            "control",
            {
                "op": "answer",
                "id": key,
                "revision": task["revision"],
                "expected": task["question"]["id"],
                "text": [{"choices": [1]}, {"text": "Browser"}],
                "node": "",
                "generation": task["generation"],
                "answerToken": "b" * 32,
            },
        )
        app.refresh(force=True)
        self.assertTrue(app.editor.stale)
        self.assertIn("Question or draft changed", paint(app, 80, 24, False))
        with self.assertRaisesRegex(Fault, "conflict"):
            app.key("send")
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)
        self.assertFalse(self.sent())
        app.key("interrupt")
        self.assertIsNone(app.exit_code)
        self.assertEqual(app.editor.text, "Local notes")
        app.key("interrupt")
        self.assertEqual(app.exit_code, 130)

    def test_web_draft_changes_and_pending_send(self):
        key = self.create()
        address = f"task:{key}::chat"
        app = self.opened()
        app.key("enter")
        app.key("text", "Here")
        self.saved(address, "Browser")
        with self.assertRaisesRegex(Fault, "conflict"):
            app.tick(app.editor.due + 0.01)
        self.assertTrue(app.editor.stale)
        self.assertEqual(app.editor.text, "Here")
        self.assertEqual(self.draft(address)["body"], "Browser")
        app.key("discard")
        app.key("discard")
        self.assertEqual(app.editor.text, "Browser")
        self.saved(address, "Sending elsewhere", "pending-send-" + "b" * 32, version=1)
        with self.assertRaisesRegex(Fault, "conflict"):
            app.key("send")
        app.key("discard")
        app.key("discard")
        self.assertTrue(app.editor.pending)
        with self.assertRaisesRegex(Fault, "conflict"):
            app.key("send")
        self.assertFalse(self.sent())

    def test_question_draft_from_browser_retains_options_and_unicode(self):
        key = self.question()
        q = self.store.get(key)["question"]["id"]
        address = f"task:{key}::{q}"
        self.saved(
            address,
            json.dumps(
                [{"text": "", "choices": [1]}, {"text": "Пояснение", "choices": []}],
                separators=(",", ":"),
                ensure_ascii=False,
            ),
        )
        app = self.opened()
        self.assertEqual(app.editor.choices, [1])
        app.key("next_part")
        self.assertEqual(app.editor.text, "Пояснение")
        app.key("send")
        self.assertEqual(self.draft(address)["body"], "")
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)

    def test_conflict_after_reserving_preserves_other_editor(self):
        key = self.create()
        address = f"task:{key}::chat"
        app = self.opened()
        app.key("enter")
        app.key("text", "Terminal")
        original = app.client.call

        def intervening(op, **data):
            if op == "ui-submit":
                self.saved(address, "Changed in browser", version=1)
            return original(op, **data)

        with (
            patch.object(app.client, "call", side_effect=intervening),
            self.assertRaisesRegex(Fault, "conflict"),
        ):
            app.key("send")
        self.assertEqual(self.draft(address)["body"], "Changed in browser")
        self.assertEqual(app.editor.text, "Terminal")
        self.assertTrue(app.editor.stale)
        self.assertFalse(self.sent())

    def test_answer_loss_after_commit_and_receipt_after_restart(self):
        key = self.question([{"question": "Explain?"}])
        app = self.opened()
        app.key("enter")
        app.key("text", "Answer")
        call = app.client.call
        requests = []

        def missing_response(op, **kwargs):
            result = call(op, **kwargs)
            if op == "ui-submit":
                requests.append(kwargs)
                raise Fault("unknown")
            return result

        with (
            patch.object(app.client, "call", side_effect=missing_response),
            self.assertRaisesRegex(Fault, "unknown"),
        ):
            app.key("send")
        self.assertTrue(app.editor.unknown)
        ticket = app.editor.ticket
        self.assertEqual(requests[0]["request"], ticket)
        self.assertIn("F4", paint(app, 80, 24, False))
        with self.assertRaisesRegex(Fault, "conflict"):
            app.key("text", "edit")
        self.restart()
        fresh = self.workspace()
        self.assertEqual(fresh.last, ticket)
        fresh.key("receipt")
        self.assertIn(key, fresh.notice)
        self.assertEqual(self.data("receipt", ticket)["operation"], "answer")
        replay = fresh.client.call("ui-submit", **requests[0])
        self.assertEqual(replay["id"], key)
        with self.assertRaisesRegex(Fault, "conflict"):
            fresh.client.call("ui-submit", **dict(requests[0], body="changed"))
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)

    def test_uncertain_send_is_never_reissued_by_f6(self):
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "Send once")
        call = app.client.call
        operations = []

        def uncertain(op, **data):
            operations.append(op)
            if op == "ui-submit":
                raise Fault("unknown")
            return call(op, **data)

        with patch.object(app.client, "call", side_effect=uncertain):
            for name in ("send", "send", "receipt"):
                with self.assertRaisesRegex(Fault, "unknown"):
                    app.key(name)
        self.assertEqual(operations.count("ui-submit"), 1)
        self.assertEqual(operations.count("receipt"), 2)
        self.assertEqual(self.draft(f"task:{key}::chat")["body"], "Send once")
        self.assertFalse(self.sent())
        app.key("interrupt")
        self.assertIsNone(app.exit_code)
        self.assertIn(app.editor.ticket, app.notice)
        app.key("interrupt")
        self.assertEqual(app.exit_code, 130)

    def test_invalid_reservation_and_atomic_clear_on_rollback(self):
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "Keep draft")
        app.editor.flush(app.client)
        data = {
            "binding": app.editor.binding,
            "request": "b" * 32,
            "body": "Keep draft",
            "revision": 1,
        }
        with self.assertRaisesRegex(Fault, "conflict"):
            app.client.call("ui-submit", **data)
        app.client.call("ui-reserve", **data)
        self.assertEqual(
            self.data(
                "send", key, "--stdin", "--request-id", data["request"], body=b"Other", code=5
            ),
            "conflict",
        )
        self.store.db.execute("""CREATE TRIGGER reject_update BEFORE UPDATE ON drafts
          BEGIN SELECT RAISE(ABORT, 'no clearing'); END;""")
        with self.assertRaisesRegex(Fault, "unknown"):
            app.client.call("ui-submit", **data)
        self.assertFalse(self.sent())
        self.assertEqual(self.data("receipt", data["request"], code=5), "unknown")
        self.assertEqual(self.draft(f"task:{key}::chat")["body"], "Keep draft")

    def test_memory_only_prompt_is_neither_persisted_nor_silently_discarded(self):
        self.disable("drafts")
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "Private example")
        self.assertIn("memory only", paint(app, 80, 24, False))
        app.key("interrupt")
        self.assertIn("Unsaved text", app.notice)
        self.assertIn("Unsaved text", paint(app, 35, 13, False))
        self.assertIsNone(app.exit_code)
        self.assertEqual(self.store.db.execute("SELECT * FROM drafts").fetchall(), [])
        app.key("send")
        self.assertEqual(self.sent(), [(key, "", "Private example")])
        self.assertEqual(self.store.db.execute("SELECT * FROM drafts").fetchall(), [])
        self.assertNotIn(
            "Private example", str(self.store.db.execute("SELECT * FROM terminal_slots").fetchall())
        )

    def test_profile_and_settings_cannot_be_substituted(self):
        app = self.workspace()
        app.key("new")
        app.key("text", "An idea")
        self.store.setting(
            "workspace", {"route": "auto", "connectionId": "gigacode", "revision": 1}
        )
        with self.assertRaisesRegex(Fault, "conflict"):
            app.key("send")
        self.assertFalse(self.store.all())
        with self.assertRaisesRegex(Fault, "manual"):
            self.workspace().key("new")
        app.offline = True
        other = self.workspace()
        with (
            patch.object(app.client, "reconnect", return_value=other.client),
            patch.object(other.client, "call", return_value=dict(other.status, profile="a" * 32)),
            self.assertRaisesRegex(Fault, "profile"),
        ):
            app.key("refresh")
        self.assertTrue(app.offline)
        self.assertEqual(app.editor.text, "An idea")

    def test_reconnect_after_service_restart_retains_only_the_same_profile(self):
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "Not sent")
        self.restart()
        try:
            app.refresh()
        except Fault as problem:
            self.assertEqual(problem.code, "unavailable")
            app.report(problem)
        self.assertTrue(app.offline)
        self.assertIn("Disconnected", paint(app, 80, 24, False))
        app.key("refresh")
        self.assertFalse(app.offline)
        self.assertEqual(app.editor.text, "Not sent")
        self.assertFalse(self.sent())
        app.key("send")
        self.assertEqual(self.sent(), [(key, "", "Not sent")])

    def test_required_openspec_has_no_terminal_override(self):
        (self.home / "policy.json").write_text(
            json.dumps({"projects": {str(self.project): {"requireSpec": True}}}), "utf-8"
        )
        app = self.workspace()
        app.key("new")
        app.key("text", "Analysis")
        with self.assertRaisesRegex(Fault, "spec"):
            app.key("send")
        self.assertFalse(self.store.all())
        self.assertEqual(self.draft("new:" + self.group)["body"], "Analysis")

    def test_receipt_is_local_to_window_then_cycles_across_terminals(self):
        first = self.workspace()
        first.key("new")
        first.key("text", "First")
        first.key("send")
        second = self.workspace()
        second.key("new")
        second.key("text", "Second")
        second.key("send")
        self.assertNotEqual(first.last, second.last)
        first.refresh(force=True)
        for ticket in (first.last, second.last, first.last):
            first.key("receipt")
            self.assertIn(ticket, first.notice)
        self.restart()
        restored = self.workspace()
        for ticket in (second.last, first.last):
            restored.key("receipt")
            self.assertIn(ticket, restored.notice)
        self.assertEqual(len(self.store.all()), 2)

    def test_waiting_filter_routes_directly_to_answering_subtask(self):
        key, node = cli_tests.Writing.subtree(self)
        task = self.store.get(key)
        questions.pending(
            task, questions.normalized([{"question": "Continue?", "options": ["Yes", "No"]}])
        )
        self.store.save(task, "question", task["reason"])
        app = self.workspace()
        app.key("enter")
        app.key("text", "w")
        app.key("enter")
        self.assertEqual((app.detail["id"], app.detail["node"], app.focus), (key, node, "options"))
        app.key("text", " ")
        app.key("page_up")
        app.key("send")
        self.assertEqual(app.focus, "options")
        self.assertIsNotNone(self.store.get(key).get("question"))
        app.key("send")
        self.assertEqual(app.client.call("receipt", request=app.last)["node"], node)
        self.assertFalse(self.store.get(key).get("question"))

    def test_new_question_while_editing_cannot_take_the_chat_input(self):
        key = self.create()
        app = self.opened()
        app.key("enter")
        app.key("text", "Not an answer")
        task = self.store.get(key)
        questions.pending(task, questions.normalized([{"question": "Continue?"}]))
        self.store.save(task, "question", task["reason"])
        with self.assertRaisesRegex(Fault, "question"):
            app.key("send")
        self.assertTrue(app.editor.stale)
        self.assertEqual(app.editor.text, "Not an answer")
        self.assertFalse(self.sent())
        self.assertFalse(self.store.get(key)["decisions"])


class NativeConsole(Session):
    def shell(self, language="en", **options):
        return Console(
            [
                sys.executable,
                "-IB",
                "run.py",
                "--home",
                str(self.home),
                "tui",
                "--lang",
                language,
                *(["--no-color"] if language == "en" else []),
            ],
            **options,
        )

    def test_paste_resize_save_and_resume(self):
        key = self.create()
        body = "Первая\n横😃 e\u0301"
        with self.shell() as t:
            t.expect("Projects")
            t.send("\r")
            t.expect("Tasks")
            t.send("\r")
            t.expect("Message")
            t.send("\r")
            t.expect("New line")
            t.send(START_PASTE + body.replace("\n", "\r\n") + END_PASTE)
            t.expect("Первая")
            t.expect("draft saved")
            self.assertFalse(self.sent())
            t.resize(40, 13)
            t.expect("Resize to 54")
            t.resize(140, 32)
            t.expect("Projects")
            t.expect("Первая")
            self.assertNotIn(b"\x1b[36m", t.transcript)
            t.send("\x03")
            self.assertEqual(t.wait(), 130)
            self.assertTrue(t.restored())
        self.assertEqual(self.draft(f"task:{key}::chat")["body"], body)
        self.assertEqual(self.store.get(key)["state"], "manual")
        with self.shell("ru", env={"NO_COLOR": "1"}) as t:
            t.expect("Проекты")
            t.send("\r")
            t.expect("Задачи")
            t.send("\r")
            t.expect("Первая")
            self.assertNotIn(b"\x1b[36m", t.transcript)
            t.send("\x1b[17~")
            t.expect("Служба приняла")
            t.send("\x03")
            self.assertEqual(t.wait(), 130)
            self.assertTrue(t.restored())
        self.assertEqual(self.sent(), [(key, "", body)])

    def test_keyboard_answer_and_return_to_shell(self):
        key = self.question()
        with self.shell() as t:
            t.expect("Projects")
            t.send("\r")
            t.expect("Tasks")
            t.send("\r")
            t.expect("Which?")
            t.send(" ")
            t.expect("[x]")
            t.send("\x1bOQ")
            t.expect("Explain?")
            t.send("Mercury")
            t.expect("Mercury")
            t.send("\t")
            t.expect("> [ F6")
            t.send("\r")
            t.expect("Request accepted")
            t.send("\x1b")
            t.expect("> Tasks")
            t.send("\x1b")
            t.expect("> Projects")
            t.send("\x1b")
            self.assertEqual(t.wait(), 0)
            self.assertTrue(t.restored())
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)
        self.assertFalse(self.store.get(key).get("question"))

    def test_dumb_terminal_does_not_change_console(self):
        with self.shell(env={"TERM": "dumb"}) as t:
            t.expect("stolz task list --plain")
            self.assertEqual(t.wait(), 3)
            self.assertTrue(t.restored())
            self.assertNotIn(b"\x1b[?1049h", t.transcript)

    @unittest.skipIf(os.name == "nt", "POSIX termios")
    def test_hangup_handlers_restore_terminal_and_keep_task(self):
        key = self.create()
        with self.shell() as t:
            t.expect("Projects")
            os.kill(t.process.pid, signal.SIGTERM)
            t.expect("\x1b[?25h\x1b[?1049l")
            self.assertEqual(t.wait(), 130)
            self.assertTrue(t.restored())
        self.assertEqual(self.store.get(key)["state"], "manual")

    def test_failure_after_entry_restores_console(self):
        demo = """from workbench.terminal_io import screen
try:
    with screen():
        print('opened',flush=True)
        raise RuntimeError('test')
except RuntimeError:
    print('restored',flush=True)
"""
        with Console([sys.executable, "-B", "-c", demo]) as t:
            t.expect("opened")
            t.expect("restored")
            self.assertEqual(t.wait(), 0)
            self.assertTrue(t.restored())


if __name__ == "__main__":
    unittest.main()
