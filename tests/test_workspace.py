"""Independent compatibility and optimistic concurrency checks for the local workspace."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workbench import preferences, providers
from workbench.profile import create
from workbench.runner import Block
from workbench.store import Store


class Storage(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "profile"
        self.home.mkdir()
        self.source = self.root / "Пример"
        self.source.mkdir()
        self.data = dict(
            root=str(self.source), route="cli", mode="analysis", goal="Review"
        )

    def open(self):
        store = Store(self.home)
        self.addCleanup(lambda: store.close() if not store.lock.f.closed else None)
        return store

    def test_existing_profile_migration(self):
        t = create(self.home, self.data)
        t.update(
            session="abc",
            state="blocked",
            question=dict(id="id", auto=False),
            updated=5.0,
        )
        old = sqlite3.connect(self.home / "workbench.sqlite")
        old.executescript("""
            CREATE TABLE jobs(id TEXT PRIMARY KEY, created REAL, modified REAL, state TEXT, body TEXT);
            CREATE TABLE history(n INTEGER PRIMARY KEY, id TEXT, at REAL, kind TEXT, message TEXT, rev INTEGER);
        """)
        old.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?)",
            (t["id"], 1.0, 5.0, t["state"], json.dumps(t)),
        )
        old.execute(
            "INSERT INTO history VALUES(?,?,?,?,?,?)",
            (1, t["id"], 1.0, "user", "Review", 1),
        )
        old.commit()
        old.close()
        db = self.open()
        self.assertEqual(preferences.get(db)["window"]["mode"], "cli")
        self.assertEqual(preferences.get(db)["split"], "manual")
        self.assertEqual(db.get(t["id"]), t)
        self.assertEqual(db.history(t["id"])[0]["text"], "Review")
        self.assertEqual(db.cards()[0]["questionId"], "id")
        with self.assertRaises(sqlite3.OperationalError):
            db.db.execute("SELECT body FROM jobs ORDER BY modified DESC")
        db.close()
        again = self.open()
        self.assertEqual(again.get(t["id"])["session"], "abc")

    def test_revisions_and_recipient(self):
        db = self.open()
        settings = preferences.get(db)
        self.assertEqual(
            (settings["window"]["mode"], settings["language"]), ("suggest", "ru")
        )
        info = preferences.describe(db.home, str(self.source))
        data = dict(
            self.data,
            projectKey=info["key"],
            policyVersion=info["policy"],
            settingsRevision=0,
        )
        explicit = preferences.prepare(db, data)
        new = preferences.update(
            db,
            dict(
                revision=0,
                values=dict(
                    language="en",
                    answerBy="agent",
                    models=dict(primary=dict(id="model"), delegate="inherit"),
                ),
            ),
        )
        self.assertEqual(explicit["answerBy"], "user")
        self.assertEqual(new["language"], "en")
        with self.assertRaises(Block):
            preferences.update(db, dict(revision=0, values=dict(width=242)))
        with self.assertRaises(Block):
            preferences.prepare(db, data)
        for override in (
            dict(projectKey="other"),
            dict(route="auto"),
            dict(connectionId="codex"),
            dict(models=dict(primary=dict(effort="high"))),
        ):
            with self.assertRaises(Block):
                preferences.prepare(db, dict(data, settingsRevision=1, **override))
        for window in (
            dict(mode="auto", auto=99, suggest=99),
            dict(mode="cli", auto=90, suggest=True),
        ):
            with self.assertRaises(Block):
                preferences.update(
                    db, dict(revision=1, values=dict(language="ru", window=window))
                )
        self.assertEqual(preferences.get(db), new)
        self.assertEqual(providers.connection(explicit), providers.GIGACODE)
        with patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "private", "AWS_SECRET_ACCESS_KEY": "private"},
        ):
            self.assertNotIn("private", providers.environment().values())

    def test_draft_conflict_and_clear(self):
        db = self.open()
        change = dict(address="new:blank", body="Text\nA", revision=0, request="first")
        self.assertEqual(preferences.draft(db, change)["revision"], 1)
        self.assertEqual(preferences.draft(db, change)["revision"], 1)
        with self.assertRaises(Block):
            preferences.draft(db, dict(change, request="second", body="B"))
        preferences.draft(db, dict(change, revision=1, body="", request="clear"))
        with self.assertRaises(Block):
            preferences.draft(db, dict(change, request="lost-send"))
        self.assertEqual(preferences.draft(db, {"address": "new:blank"})["body"], "")

    def test_attention_outside_first_page_and_idle_response(self):
        from types import SimpleNamespace
        from workbench.workspace import api, snapshot

        db = self.open()
        app = SimpleNamespace(
            store=db, active={}, login=False, waiting={}, fault=None, busy=False
        )
        task = create(db.home, self.data)
        task.update(state="blocked", question=dict(id="id1", auto=False))
        db.save(task, "question", "Choose")
        with db.mutex, db.db:
            for n in range(999):
                item = dict(
                    task,
                    id=f"{n + 10:032x}",
                    updated=task["updated"] + n + 1,
                    question=None,
                    state="done" if n < 250 else "manual",
                )
                db.db.execute(
                    "INSERT INTO tasks_v2 VALUES(?,?,?,?,?)",
                    (
                        item["id"],
                        item["created"],
                        item["updated"],
                        item["state"],
                        json.dumps(item),
                    ),
                )
                db._card(item)
            db.notify()
        self.assertNotIn(task["id"], [t["id"] for t in db.cards()])
        result = api(app, "tasks", dict(offset=0, search="ПРИМЕР", pending=True))
        self.assertEqual([item["id"] for item in result["items"]], [task["id"]])
        self.assertFalse(api(app, "tasks", dict(offset=0, search="x%_"))["items"])
        page = api(app, "attention", {})
        self.assertTrue(page["more"])
        self.assertEqual(len(page["items"]), 120)
        self.assertEqual(page["counts"], dict(pending=1, unread=251))
        event = page["items"][0]
        self.assertEqual(event["id"], task["id"])
        db.mark_read(task["id"], event["attention"])
        self.assertEqual(
            api(app, "attention", dict(offset=120, cursor=page["cursor"])),
            dict(reset=True),
        )
        db.save(task, "step", "Progress")
        page = api(app, "attention", {})
        self.assertTrue(page["items"][0]["seen"])
        self.assertEqual(page["counts"], dict(pending=1, unread=250))
        ids = set()
        while True:
            ids.update(row["id"] for row in page["items"])
            if not page["more"]:
                break
            page = api(app, "attention", dict(offset=len(ids), cursor=page["cursor"]))
        self.assertEqual(len(ids), 251)
        with (
            patch.object(db, "cards", side_effect=AssertionError),
            patch.object(db, "all", side_effect=AssertionError),
            patch.object(db, "attention_counts", side_effect=AssertionError),
        ):
            idle = snapshot(app, dict(cursor=db.cursor()))
            self.assertNotIn("tasks", idle)
            self.assertNotIn("current", idle)
        task["question"]["id"] = "id2"
        db.save(task, "question", "Choose again")
        with self.assertRaises(Block):
            db.mark_read(task["id"], event["attention"])
        self.assertFalse(db.attention()[0]["seen"])
        task.update(question=None, state="manual")
        db.save(task)
        self.assertEqual(db.attention_counts(), dict(pending=0, unread=250))

    def test_cursor_events_and_attention(self):
        db = self.open()
        t = create(db.home, self.data)
        cursor = db.cursor()
        db.save(t, "user", t["goal"])
        self.assertEqual(db.changes(cursor), {t["id"]})
        for i in range(1200):
            db.save(t, "step", str(i))
        self.assertIsNone(db.changes(cursor))
        before, seen = None, []
        while True:
            page = db.page(t["id"], before)
            seen.extend(item["n"] for item in reversed(page["items"]))
            if not before:
                db.save(t, "question", "new")
            before = seen[-1]
            if not page["more"]:
                break
        self.assertEqual(seen, list(range(1201, 0, -1)))
        self.assertEqual(db.page(t["id"], after=1201)["items"][0]["text"], "new")
        t.update(state="review", result="A")
        db.save(t, "question", "review")
        event = db.cards()[0]["attention"]
        db.mark_read(t["id"], event)
        self.assertTrue(db.cards()[0]["seen"])
        db.archive(t)
        t.update(state="done", revision=2, result="B")
        db.save(t, "done", "done")
        self.assertEqual(db.result_page(t["id"])["items"][0]["text"], "A")
        with self.assertRaises(Block):
            db.mark_read(t["id"], event)
        self.assertFalse(db.cards()[0]["seen"])
