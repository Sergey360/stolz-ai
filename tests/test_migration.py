"""Exercise the previous (1.5.0) schema on a disposable two-worktree project."""

import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench import features, preferences, questions, scope
from workbench.engine import Engine
from workbench.features import git
from workbench.giga import wire
from workbench.paths import Block, digest
from workbench.profile import create, spec_text
from workbench.store import Store

LEGACY_SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=FULL;
PRAGMA secure_delete=ON;
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, created REAL NOT NULL, modified REAL NOT NULL,
  state TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS history (
  n INTEGER PRIMARY KEY, id TEXT NOT NULL, at REAL NOT NULL,
  kind TEXT NOT NULL, message TEXT NOT NULL, rev INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS history_job ON history(id, n);
CREATE TABLE IF NOT EXISTS feature_trees(id TEXT PRIMARY KEY, phase TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


class OldProfile:
    def __init__(self, home):
        self.home = home
        home.mkdir()
        self.path = home / "workbench.sqlite"
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript(LEGACY_SCHEMA)
            db.execute("INSERT INTO settings VALUES ('capacity','2')")

    def feature(self, info, phase):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO feature_trees VALUES(?,?,?)",
                (info["key"], phase, json.dumps(info)),
            )

    def put(self, t):
        t.pop("scopeChoice", None)
        t.pop("withoutSpec", None)
        t.update(updated=101.0)
        if t.get("feature"):
            self.feature(t["feature"], "ready")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO jobs VALUES(?,?,?,?,?)",
                (t["id"], t["created"], t["updated"], t["state"], wire(t)),
            )
            db.execute(
                "INSERT INTO history(id,at,kind,message,rev) VALUES(?,?,?,?,?)",
                (t["id"], t["updated"], "user", t["goal"], 1),
            )


class Migration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "state"
        self.root = self.base / "project"
        self.profile = OldProfile(self.home)
        for mock in (
            structured_gate(),
            verify_gate(),
            patch("workbench.resources.DIRECTORY", self.base / "claims"),
        ):
            mock.start()
            self.addCleanup(mock.stop)

    def test_question_and_13th_turn_after_two_branch_upgrade(self):
        change = fixture(self.root, 2)
        checklist = change / "tasks.md"
        checklist.write_text(
            checklist.read_text("utf-8").replace("[ ]", "[x]", 1), "utf-8"
        )
        git(self.root, "init", "--initial-branch=dev", "--template=")
        git(self.root, "add", "--", "fees.py", "openspec")
        git(
            self.root,
            "-c",
            "user.name=Training",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-m",
            "Training",
        )
        sha = git(self.root, "rev-parse", "HEAD").decode().strip()

        def branch(name, route="cli"):
            t = features.prepare(
                self.profile,
                dict(
                    root=str(self.root),
                    goal="Check prices",
                    mode="agent" if route == "auto" else "analysis",
                    route=route,
                    change="add-prices",
                    feature=dict(name=name, sha=sha),
                ),
            )
            texts = spec_text(t)
            link = scope.task_label(t)
            sid = str(uuid.uuid4())
            binding = digest(
                wire(
                    [
                        str(self.home),
                        t["root"],
                        t["root_id"],
                        t["id"],
                        t["revision"],
                        t["policy"],
                        route,
                        t["feature"],
                    ]
                )
            )
            t.update(
                session=sid,
                session_turns=12,
                used_sessions=[digest(sid)],
                steps=12,
                workspace=binding,
                spec_version=digest(wire(texts)),
                reads={link: digest(texts[link])},
            )
            peer = self.home / "sessions" / t["id"]
            peer.mkdir(parents=True)
            (peer / ("conversation-" + sid)).touch()
            return t

        one, two = branch("one"), branch("two", "auto")
        questions.pending(one, questions.normalized([dict(question="Continue?")]))
        two.update(state="running", nativePending={"call": "pending"})
        self.profile.put(one)
        self.profile.put(two)
        archive = create(
            self.home,
            dict(root=str(self.root), mode="analysis", route="cli", goal="Archived"),
        )
        archive.update(state="done", result="Historical result")
        self.profile.put(archive)
        app = Engine(self.home, agent("analysis"))
        self.addCleanup(app.close)
        self.assertEqual(preferences.get(app.store)["split"], "manual")
        self.assertEqual(app.limits(), (2, 2))
        self.assertEqual(app.store.get(archive["id"])["result"], "Historical result")
        self.assertEqual(
            {row["branch"] for row in app.store.cards() if row.get("branch")},
            {"aw/one", "aw/two"},
        )
        self.assertEqual(app.store.get(two["id"])["state"], "blocked")
        with self.assertRaises(Block):
            app.control(two["id"], "resume")
        key = one["id"]
        self.assertEqual(app.store.get(key)["question"], one["question"])
        app.control(
            key,
            "answer",
            [{"text": "Read only"}],
            one["revision"],
            one["question"]["id"],
        )
        app.drive(key)
        result = app.store.get(key)
        self.assertEqual(result["state"], "review", result["reason"])
        self.assertGreater(result["session_turns"], 12)
        self.assertEqual(result["session"], one["session"])
        self.assertEqual(result["used_sessions"], one["used_sessions"])
        self.assertEqual(len(result["proofs"][-1]["conditions"]), 1)
        self.assertTrue(result["semanticSpec"])
        self.assertEqual(app.store.get(two["id"])["steps"], 12)
        with closing(sqlite3.connect(self.profile.path)) as old:
            with self.assertRaises(sqlite3.OperationalError):
                old.execute("SELECT body FROM jobs ORDER BY modified DESC")
            with self.assertRaises(sqlite3.OperationalError):
                old.execute(
                    "INSERT INTO jobs VALUES(?,?,?,?,?)", ("x", 0, 0, "queued", "{}")
                )

    def test_unbound_and_obsolete_review_do_not_execute(self):
        fixture(self.root)
        for change, state in [("", "queued"), ("add-prices", "review")]:
            task = create(
                self.home,
                dict(
                    root=str(self.root),
                    goal="Old task",
                    mode="analysis",
                    route="cli",
                    change=change,
                ),
            )
            task.update(state=state, result="Prior conclusion")
            self.profile.put(task)
        app = Engine(self.home, agent("analysis"))
        self.addCleanup(app.close)
        self.assertEqual({t["state"] for t in app.store.all()}, {"planning", "paused"})
        self.assertEqual(app.store.all("queued"), [])
        self.assertEqual(app.store.get(task["id"])["result"], "Prior conclusion")

    def test_failed_upgrade_rolls_back_no_partial_dispatch(self):
        with closing(sqlite3.connect(self.profile.path)) as db, db:
            db.execute("INSERT INTO jobs VALUES('incomplete',0,0,'queued','{')")
        with self.assertRaises(ValueError):
            Store(self.home)
        with closing(sqlite3.connect(self.profile.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(
                db.execute("SELECT id FROM jobs").fetchall(), [("incomplete",)]
            )
