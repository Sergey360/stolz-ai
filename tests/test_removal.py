"""Deletion affects only the addressed local record. Use synthetic projects throughout."""

import json
import sqlite3
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests import test_stages
from workbench import planning, preferences, removal, resources, workspace
from workbench.engine import Engine
from workbench.paths import Block


def ticket(app, key, node="", history="delete"):
    view = workspace.api(app, "remove-preview", {"id": key, "node": node})
    if view["reason"]:
        raise AssertionError(view["reason"])
    return {"id": key, "node": node, "token": view["token"], "history": history}


def draft(store, key, node="", request=None, rev=0, body="notes"):
    return preferences.draft(
        store,
        {
            "address": f"task:{key}:{node}:chat",
            "revision": rev,
            "request": request or uuid.uuid4().hex,
            "body": body,
        },
    )


class LocalRemoval(unittest.TestCase):
    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch("workbench.resources.DIRECTORY", base / "locks"))
        self.home = base / "profile"
        self.project = base / "Analysis"
        self.project.mkdir()
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())
        self.store = self.app.store
        self.job = {
            "root": str(self.project),
            "route": "manual",
            "mode": "analysis",
            "goal": "Unique subject",
            "request": uuid.uuid4().hex,
        }
        self.key = self.app.submit(self.job)
        self.other = self.app.submit(
            dict(self.job, request=uuid.uuid4().hex, goal="Additional work")
        )

    def change(self, **kwargs):
        task = self.store.get(self.key)
        task.update(**kwargs)
        self.store.save(task)
        return task

    def test_finished_analysis_confirmation_navigation_and_replay_after_restart(self):
        task = self.change(state="done", result="Final", session="former")
        self.store.archive(task)
        self.store.save(task)
        preferences.navigate(
            self.store, {"action": "open", "revision": 0, "id": self.key}
        )
        draft(self.store, self.key)
        draft(self.store, self.other)
        self.store.setting("notice:" + self.key, "event")
        self.assertRaises(Block, self.app.control, self.key, "cancel")
        req = ticket(self.app, self.key)
        self.assertRaises(Block, removal.confirm, self.app, dict(req, id=self.other))
        self.assertRaises(Block, removal.confirm, self.app, dict(req, history="keep"))
        cursor = self.store.cursor()
        self.assertTrue(workspace.api(self.app, "remove", req)["removed"])
        delta = workspace.snapshot(self.app, {"cursor": cursor, "id": self.key})
        self.assertEqual(delta["removed"], [self.key])
        self.assertIsNone(delta["current"])
        self.assertEqual(delta["navigation"]["last"], "")
        self.assertRaises(Block, self.store.save, task)
        self.assertFalse(self.store.cards(search="Unique subject"))
        self.assertFalse(self.store.setting("notice:" + self.key))
        self.assertEqual(self.store.history(self.key), [])
        self.assertEqual(
            len(preferences.drafts(self.store, {"id": self.other})["items"]), 1
        )
        self.assertIsNone(
            self.store.db.execute(
                "SELECT id FROM results WHERE id=?", (self.key,)
            ).fetchone()
        )
        self.app.close()
        self.app = Engine(self.home)
        self.assertRaises(Block, removal.confirm, self.app, req)
        self.assertRaises(Block, self.app.submit, self.job)
        self.assertRaises(Block, self.app.submitted, self.job["request"])
        self.assertRaises(
            Block, self.app.store.check_owner, self.app.store.get(self.other), "former"
        )
        self.assertRaises(Block, draft, self.app.store, self.key)
        self.assertRaises(Block, self.app.store.get, self.key)

    def test_project_missing_and_no_spec(self):
        self.change(state="planning")
        self.project.rename(self.project.with_name("Moved"))
        req = ticket(self.app, self.key)
        self.assertTrue(removal.confirm(self.app, req)["removed"])
        self.assertFalse(self.project.exists())
        self.assertTrue(self.store.get(self.other))

    def test_old_confirmation_never_covers_a_new_draft_or_state(self):
        req = ticket(self.app, self.key)
        draft(self.store, self.key)
        self.assertRaises(Block, removal.confirm, self.app, req)
        req = ticket(self.app, self.key)
        self.change(state="paused")
        self.assertRaises(Block, removal.confirm, self.app, req)
        self.assertRaises(Block, self.app.control, self.key, "delete")
        self.assertRaises(Block, removal.preview, self.app, {"id": ".."})
        self.assertRaises(
            Block, removal.preview, self.app, {"id": self.key, "node": ["bad"]}
        )
        self.assertTrue(self.store.get(self.key))

    def test_inflight_or_unknown_action_review_draft_and_tree_are_protected(self):
        original = self.store.get(self.key)
        req = ticket(self.app, self.key)
        for fields, code in (
            ({"state": "running"}, "removeBusy"),
            ({"state": "queued"}, "removeBusy"),
            ({"checkRunning": True}, "removeUnknown"),
            ({"syncIntent": {"nonce": "mark"}}, "removeUnknown"),
            ({"turnUnknown": True}, "removeUnknown"),
            ({"inflight": {"op": "write"}}, "removeUnknown"),
            ({"reviewStep": {"state": "sending"}}, "removeReview"),
            ({"nativePending": True}, "removeUnknown"),
            ({"packageIntent": {"attempt": 1}}, "removeUnknown"),
            (
                {"feature": {"source": str(self.project), "branch": "work/report"}},
                "removeTree",
            ),
            ({"delivery": {"phase": "prepared"}}, "removePending"),
        ):
            with self.subTest(fields=fields):
                self.store.save(dict(original, **fields))
                result = removal.preview(self.app, req)
                self.assertEqual(result["reason"], code)
                self.assertNotIn("token", result)
                self.assertRaises(Block, removal.confirm, self.app, req)
        self.store.save(original)
        self.app.active[self.key] = "busy"
        self.assertEqual(removal.preview(self.app, req)["reason"], "removeBusy")
        self.app.active.clear()
        draft(self.store, self.key, request="pending-send-edited-" + uuid.uuid4().hex)
        self.assertEqual(removal.preview(self.app, req)["reason"], "removeReceipt")

    def test_lost_reply_to_question_only_blocks_while_question_is_current(self):
        self.app.drive(self.key, {"op": "ask", "text": "Какой период проверить?"})
        current = self.store.get(self.key)
        question = current["question"]["id"]
        preferences.draft(
            self.store,
            {
                "address": f"task:{self.key}::{question}",
                "revision": 0,
                "request": "pending-send-" + uuid.uuid4().hex,
                "body": '[{"choices":[0],"text":""}]',
            },
        )
        self.assertEqual(
            removal.preview(self.app, {"id": self.key})["reason"], "removeReceipt"
        )
        self.app.control(
            self.key, "answer", [{"text": "Неделя"}], current["revision"], question
        )
        req = ticket(self.app, self.key)
        with self.assertRaises(Block):
            self.app.control(
                self.key, "answer", [{"text": "Месяц"}], current["revision"], question
            )
        removal.confirm(self.app, req)
        self.assertIsNotNone(self.store.get(self.other))

    def test_transaction_error_preserves_dialog_and_request_key(self):
        draft(self.store, self.key)
        self.store.db.execute(
            "CREATE TRIGGER stop_delete BEFORE DELETE ON history BEGIN SELECT RAISE(ABORT,'hold'); END"
        )
        req = ticket(self.app, self.key)
        with self.assertRaises(sqlite3.IntegrityError):
            removal.confirm(self.app, req)
        self.assertEqual(self.app.submit(self.job), self.key)
        self.assertTrue(self.store.get(self.key))
        self.assertEqual(
            len(preferences.drafts(self.store, {"id": self.key})["items"]), 1
        )
        self.assertTrue(self.store.history(self.key))

    def test_owner_cleanup_after_commit_is_recovered_without_a_second_removal(self):
        locks = resources.acquire(self.store.get(self.key), self.home, hold=True)
        self.assertTrue(locks)
        resources.release(locks)
        req = ticket(self.app, self.key)
        with patch.object(resources, "release_owner", side_effect=sqlite3.OperationalError("busy")):
            response = removal.confirm(self.app, req)
        self.assertTrue(response["removed"] and response["cleanupWarning"])
        self.assertRaises(Block, self.store.get, self.key)
        self.assertIsNone(resources.acquire(self.store.get(self.other), self.home))
        self.app.close()
        self.app = Engine(self.home)
        self.assertRaises(Block, removal.confirm, self.app, req)
        lease = resources.acquire(self.app.store.get(self.other), self.home)
        self.assertTrue(lease)
        resources.release(lease)

    def test_cleanup_never_follows_a_swapped_session_directory(self):
        root = self.home / "sessions"
        root.mkdir()
        content = self.project / "work.md"
        content.write_text("Notes")
        try:
            (root / self.key).symlink_to(self.project, target_is_directory=True)
        except OSError:
            # Even without a privilege to create symlinks, reject an unexpected file.
            (root / self.key).write_text("Not a directory")
        response = removal.confirm(self.app, ticket(self.app, self.key))
        self.assertTrue(response["cleanupWarning"])
        self.assertTrue(content.is_file())
        self.assertTrue((root / self.key).exists())

    def test_api_step_participates_in_confirmation(self):
        req = ticket(self.app, self.key)
        with self.store.db as db:
            db.execute(
                "INSERT INTO api_steps VALUES(?,?,?,?,?,?)",
                ("step", self.key, "profile", 1, "sending", json.dumps({"node": ""})),
            )
        self.assertEqual(removal.preview(self.app, req)["reason"], "removeBusy")
        with self.store.db as db:
            db.execute("UPDATE api_steps SET state='complete'")
        self.assertRaises(Block, removal.confirm, self.app, req)
        removal.confirm(self.app, ticket(self.app, self.key))
        self.assertEqual(self.app.api_steps.activity(self.key)["total"], 0)


class StageRemoval(unittest.TestCase):
    setUp = test_stages.Stages.setUp
    start = test_stages.Stages.start
    step = test_stages.Stages.step
    get = test_stages.Stages.get
    op = test_stages.Stages.op
    confirm = test_stages.Stages.confirm

    def test_dependency_draft_and_last_stage_without_relaunch(self):
        task = self.start(2, "suggest")
        first, second = task["plan"]["items"]
        second["after"] = [first["id"]]
        self.app.store.save(task)
        refused = removal.preview(self.app, {"id": self.key, "node": first["id"]})
        self.assertEqual(refused["reason"], "removeConsumers")
        self.assertEqual(refused["consumers"], [second["title"]])
        self.assertNotIn("token", refused)
        req = ticket(self.app, self.key, second["id"])
        draft(self.app.store, self.key, second["id"])
        self.assertRaises(Block, removal.confirm, self.app, req)
        draft(self.app.store, self.key, first["id"])
        req = ticket(self.app, self.key, second["id"])
        self.assertRaises(Block, removal.confirm, self.app, dict(req, history="keep"))
        removal.confirm(self.app, req)
        self.assertRaises(Block, draft, self.app.store, self.key, second["id"])
        self.assertEqual(
            len(preferences.drafts(self.app.store, {"id": self.key})["items"]), 1
        )
        self.assertEqual([x["id"] for x in self.get()["plan"]["items"]], [first["id"]])
        removal.confirm(self.app, ticket(self.app, self.key, first["id"]))
        current = self.get()
        self.assertEqual(current["state"], "paused")
        self.assertEqual(current["plan"]["items"], [])
        self.assertEqual(current["plan"]["status"], "declined")
        self.assertTrue(current["plan"]["examined"])
        self.assertEqual(current["steps"], 0)
        self.app.control(self.key, "resume")
        resumed = self.step()
        self.assertFalse(resumed.get("focus"))
        self.assertEqual(resumed["plan"]["items"], [])

    def test_started_stage_readonly_retirement_preserves_original_dialog(self):
        self.start()
        task = self.step()
        focus = task["focus"]
        req = ticket(self.app, self.key, focus, "keep")
        self.assertEqual(removal.preview(self.app, req)["obligations"], 1)
        removal.confirm(self.app, req)
        retained = self.get()
        self.assertEqual(retained["state"], "paused")
        self.assertFalse(retained.get("focus"))
        self.assertEqual(retained["plan"]["status"], "draft")
        self.assertEqual(planning.detail(retained, focus)["result"], task["result"])
        self.assertRaises(Block, planning.item, retained, focus)
        self.assertRaises(Block, self.app.store.check_owner, retained, task["session"])
        self.assertRaises(Block, removal.confirm, self.app, req)

    def test_verified_leaf_can_be_purged_without_editing_the_work(self):
        self.start()
        self.step()
        self.confirm()
        self.step()
        self.confirm()
        parent = self.step()
        first, second = parent["plan"]["items"]
        node = second["id"]
        self.assertTrue(parent["proofs"])
        material = self.project / "work.md"
        material.write_text("Keep the deliverable")
        req = ticket(self.app, self.key, node)
        self.project.rename(self.root / "unavailable")
        removal.confirm(self.app, req)
        task = self.get()
        self.assertEqual(task["proofs"], [])
        self.assertEqual(task["state"], "paused")
        self.assertEqual(task["plan"]["items"][0]["id"], first["id"])
        self.assertEqual(task["plan"]["items"][0]["state"], "verified")
        self.assertRaises(Block, planning.detail, task, node)
        self.assertEqual(planning.public(task)["complete"], 1)
        for table in ("history", "results", "inbox"):
            self.assertFalse(
                self.app.store.db.execute(
                    "SELECT 1 FROM " + table + " WHERE id=? AND node=?",
                    (self.key, node),
                ).fetchone()
            )
        self.assertTrue((self.root / "unavailable" / "work.md").exists())
        self.assertTrue(
            (
                self.root
                / "unavailable"
                / "openspec"
                / "changes"
                / "add-prices"
                / "tasks.md"
            ).exists()
        )

    def test_plan_and_own_history_roll_back_together(self):
        self.start()
        task = self.step()
        node = task["focus"]
        draft(self.app.store, self.key, node)
        req = ticket(self.app, self.key, node)
        self.app.store.db.execute(
            "CREATE TRIGGER fail_plan BEFORE UPDATE ON tasks_v2 BEGIN SELECT RAISE(ABORT,'hold'); END"
        )
        self.assertRaises(sqlite3.IntegrityError, removal.confirm, self.app, req)
        self.assertEqual(self.get()["focus"], node)
        self.assertEqual(
            len(preferences.drafts(self.app.store, {"id": self.key})["items"]), 1
        )
        self.assertTrue(planning.detail(self.get(), node)["result"])
