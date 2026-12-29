import json
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tests.fixture import Example as Example
from tests.fixture import Workspace
from workbench.engine import Engine
from workbench.operations import Mutation, context, inspect_action, snapshot
from workbench.paths import Block, commit, digest, read
from workbench.profile import validate
from workbench.runner import Retry, run


def agent(mode):
    return [
        sys.executable,
        "-IB",
        str(Path(__file__).with_name("peer.py").resolve()),
        mode,
    ]


class Runtime(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("normal"))
        self.request["check"] = "price"
        self.rules = {
            "checks": {
                "price": {
                    "argv": [
                        sys.executable,
                        "-IB",
                        str(Path(__file__).with_name("check_price.py").resolve()),
                    ],
                    "sha256": digest(Path(sys.executable).read_bytes()),
                }
            }
        }
        (self.home / "policy.json").write_text(json.dumps(self.rules))
        self.addCleanup(lambda: self.app.close())
        self.db = self.app.store

    def restart(self):
        self.app.close()
        self.app = Engine(self.home, agent("normal"))
        self.db = self.app.store

    def new(self, **kw):
        return self.app.submit({**self.request, **kw})

    def run_job(self, mode="normal", **kw):
        self.app.argv = agent(mode)
        k = self.new(**kw)
        self.app.drive(k)
        return self.db.get(k)

    def test_acp(self):
        t = self.run_job()
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertIn("round(x)", (self.root / "fees.py").read_text())
        self.assertEqual(t["proofs"][0]["snapshot"], snapshot(t))
        self.assertEqual((self.root / "моя правка.txt").read_text("utf8"), "Не менять")
        self.assertEqual(
            self.marker, (self.notes / "личное" / "дневник.md").read_text()
        )

    def test_headless(self):
        self.assertEqual(self.run_job(route="steps")["state"], "done")

    def test_document(self):
        t = self.new(mode="document", write=[], check="")
        self.app.drive(t)
        self.assertEqual(self.db.get(t)["state"], "done")
        self.assertIn("int(x)", (self.root / "fees.py").read_text())

    def test_analysis(self):
        self.app.argv = agent("analysis")
        k = self.new(mode="analysis", write=[], note="", check="")
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "done")
        self.assertEqual(self.db.get(k)["modified"], {})

    def test_user_change(self):
        t = self.run_job("ask")
        self.assertEqual(t["state"], "blocked")
        self.app.control(t["id"], "amend", "API unchanged", 1)
        self.app.drive(t["id"])
        self.assertEqual(self.db.get(t["id"])["state"], "done")
        self.assertIn("API unchanged", Path(t["note"]).read_text("utf8"))

    def test_persist_references_only(self):
        k = self.new(mode="analysis", route="manual", write=[], note="", check="")
        self.app.drive(k, {"op": "read", "path": "fees.py"})
        self.restart()
        t = self.db.get(k)
        self.assertNotIn("def price(x)", str(t))
        self.assertIn("def price(x)", context(self.home, t))

    def test_unavailable_session(self):
        k = self.new()
        t = self.db.get(k)
        t.update(session="missing", state="running")
        from workbench.giga import wire

        t["workspace"] = digest(
            wire(
                [
                    str(self.home),
                    t["root"],
                    t["root_id"],
                    t["id"],
                    t["revision"],
                    t["policy"],
                    t["route"],
                ]
            )
        )
        self.db.save(t)
        self.restart()
        self.app.argv = agent("lost")
        self.app.drive(k)
        self.assertNotEqual(self.db.get(k)["session"], "missing")
        self.assertTrue(any("недоступна" in h["text"] for h in self.db.history(k)))

    def test_interruption(self):
        t = self.run_job("die")
        self.assertEqual(t["state"], "done")
        self.assertEqual(t["restarts"], 1)

    def test_session_owner_is_scoped_to_stage_without_scanning_other_tasks(self):
        one, two = self.new(), self.new()
        t = self.db.get(one)
        sid = "temporary-session"
        t.update(session=sid, focus="one")
        self.db.save(t)
        t.update(session=None, focus="two")
        self.db.save(t)
        self.restart()
        with patch.object(self.db, "all", side_effect=AssertionError):
            for other in (self.db.get(one), self.db.get(two)):
                with self.assertRaisesRegex(Block, "принадлежит"):
                    self.app.check_owner(other, sid)
            self.app.check_owner(dict(self.db.get(one), focus="one"), sid)
            with self.assertRaisesRegex(Block, "ожидаемому"):
                self.app.bind(self.db.get(two), "another", "resume")

    def test_existing_dialog_requires_one_owner_even_across_threads(self):
        items = [self.db.get(self.new()) for _ in range(2)]
        for index, task in enumerate(items):
            sid = "managed-" + str(index)
            self.db.check_owner(task, sid)
            with self.assertRaisesRegex(Block, "владелец"):
                self.db.check_owner(task, sid, required=True)
            task["session"] = sid
            self.db.save(task)

        gate = threading.Barrier(2, timeout=15)

        def check(task):
            gate.wait()
            for _ in range(600):
                self.db.check_owner(task, task["session"], required=True)

        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(check, items))
        # A legacy, ambiguous index must fail even if one of its rows matches.
        items[1]["session"] = items[0]["session"]
        self.db.save(items[1])
        for item in items:
            with self.assertRaisesRegex(Block, "принадлежит"):
                self.db.check_owner(item, item["session"], required=True)

    def test_bindings(self):
        one, two = self.new(), self.new()
        t = self.db.get(two)
        t.update(session="not-mine", workspace="foreign")
        self.db.save(t)
        self.app.argv = agent("mismatch")
        self.app.drive(two)
        self.assertNotEqual(self.db.get(two)["session"], "not-mine")
        self.assertIsNone(self.db.get(one)["session"])
        self.assertEqual(self.db.get(two)["state"], "done")

    def test_pause_resume_cancel(self):
        self.app.argv = agent("slow")
        k = self.new()
        thread = threading.Thread(target=self.app.drive, args=(k,))
        thread.start()
        for _ in range(150):
            if self.db.get(k)["session"]:
                break
            time.sleep(0.02)
        before = self.db.get(k)
        self.assertTrue(before["session"])
        self.app.control(k, "pause")
        thread.join(4)
        self.assertFalse(thread.is_alive())
        self.restart()
        self.assertEqual(self.db.get(k)["state"], "paused")
        self.app.control(k, "resume")
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["session"], before["session"])
        self.assertEqual(self.db.get(k)["state"], "done")
        second = self.new()
        stale = self.db.get(second)
        self.app.control(second, "cancel")
        self.restart()
        self.assertEqual(self.db.get(second)["state"], "cancelled")
        from workbench.runner import Stop

        with self.assertRaises(Stop):
            self.app.guard(stale)
        with self.assertRaises(Block):
            self.app.control(second, "resume")

    def test_cancelled_write_can_be_reconciled_without_running_a_step(self):
        from workbench.server import details

        key = self.new()
        t = self.db.get(key)
        path = self.root / "fees.py"
        change = Mutation(
            "fees.py", path, read(path), "def price(x):\n    return round(x)\n"
        )
        t.update(inflight=change.receipt, state="blocked")
        self.db.save(t)
        change.apply()
        self.app.control(key, "cancel")
        self.restart()
        t = self.db.get(key)
        self.assertTrue(details(self.app, key)["uncertain"])
        with self.assertRaises(Block):
            self.app.idle()
        self.app.control(
            key, "reconcile", "Documented local change", t["revision"], t["generation"]
        )
        t = self.db.get(key)
        self.assertEqual(t["state"], "cancelled")
        self.assertIsNone(t["inflight"])
        self.assertEqual(t["steps"], 0)
        self.assertEqual(len(t["diffs"]), 1)
        self.app.idle()

    def test_control_rejects_stale_generation(self):
        key = self.new()
        t = self.db.get(key)
        self.app.control(
            key, "pause", revision=t["revision"], generation=t["generation"]
        )
        with self.assertRaises(Block):
            self.app.control(
                key, "cancel", revision=t["revision"], generation=t["generation"]
            )
        self.assertEqual(self.db.get(key)["state"], "paused")

    def test_lost_receipt(self):
        k = self.new()
        t = self.db.get(k)
        path = self.root / "fees.py"
        m = Mutation(
            "fees.py", path, read(path), "def price(x):\n    return round(x)\n"
        )
        t.update(inflight=m.receipt, state="running", restarts=1)
        self.db.save(t)
        m.apply()
        self.restart()
        self.app.drive(k)
        t = self.db.get(k)
        self.assertEqual(t["restarts"], 2)
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertEqual(sum(d["path"] == "fees.py" for d in t["diffs"]), 1)

    def test_external_change(self):
        k = self.new()
        path = self.root / "fees.py"
        path.write_text("external")
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "blocked")
        self.assertEqual(path.read_text(), "external")
        self.app.control(k, "refresh")
        self.assertEqual(self.db.get(k)["reads"]["fees.py"], digest("external"))

    def test_external_change_at_publish(self):
        path = self.root / "fees.py"
        move = os.rename

        def intervene(source, dest, **kwargs):
            if str(dest).endswith("-original"):
                path.write_text("external")
            return move(source, dest, **kwargs)

        with patch("workbench.paths.os.rename", intervene), self.assertRaises(Block):
            commit(path, digest(read(path)), "new")
        self.assertEqual(path.read_text(), "external")

    def test_interruption_after_claim(self):
        k = self.new()
        t = self.db.get(k)
        path = self.root / "fees.py"
        op = Mutation("fees.py", path, read(path), "unused").receipt
        t.update(inflight=op, state="running")
        self.db.save(t)
        path.rename(self.root / ("aw-tmp-" + op["nonce"] + "-original"))
        self.restart()
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "done")

    def test_non_progress(self):
        t = self.run_job("loop")
        self.assertEqual(t["state"], "blocked")
        self.assertEqual(t["restarts"], 1)
        self.assertLessEqual(t["steps"], 6)

    def test_write_ahead(self):
        k = self.new()
        orig = self.db.save

        def fail(t, kind=None, msg=None):
            if kind == "intent":
                raise sqlite3.OperationalError()
            return orig(t, kind, msg)

        with patch.object(self.db, "save", fail):
            self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "blocked")
        self.assertIn("int(x)", (self.root / "fees.py").read_text())

    def test_revocation(self):
        k = self.new()
        (self.home / "policy.json").write_text('{"disabled":["write"]}')
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "blocked")

    def test_reject_unsafe(self):
        for mode in ("bad", "permissions", "extra"):
            t = self.run_job(mode)
            self.assertEqual(t["state"], "blocked", mode)
        self.assertEqual(
            (self.notes / "личное" / "дневник.md").read_text(), self.marker
        )
        with self.assertRaises(Block):
            self.new(mode="analysis")
        with self.assertRaises(Block):
            self.new(write=[".git/config"])
        with self.assertRaises(Block):
            self.new(write=["C:/other.txt"])
        with self.assertRaises(Block):
            self.new(write=["../other.txt"])

    def test_skill_tampering(self):
        s = self.root / ".agents" / "skills" / "test" / "SKILL.md"
        s.parent.mkdir(parents=True)
        s.write_text("version 1")
        k = self.new(skills=["test"])
        s.write_text("version 2")
        self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "blocked")
        s.unlink()
        with self.assertRaises(Block):
            self.new(skills=["test"])

    def test_protected(self):
        (self.home / "policy.json").write_text('{"strict":true}')
        with self.assertRaises(Block):
            self.new()

    def test_no_sensitive_values(self):
        with self.assertRaises(Block):
            self.new(goal="Authorization: Bearer " + self.marker)
        (self.root / "private.txt").write_text("password=" + self.marker)
        k = self.new(route="manual")
        self.assertNotIn(self.marker, context(self.home, self.db.get(k)))
        with self.assertRaises(Block):
            self.app.drive(k, {"op": "read", "path": "private.txt"})
        self.assertNotIn(self.marker, str(self.db.history(k)))
        self.assertNotIn(self.marker, str(self.db.get(k)))

    def test_check_output_and_deletion(self):
        from workbench.giga import ACP
        from workbench.server import details

        captured = []
        ask = ACP.ask

        def watch(client, text):
            captured.append(text)
            return ask(client, text)

        cmd = self.rules["checks"]["price"]
        cmd["argv"] = [
            sys.executable,
            "-IB",
            "-c",
            "import os; print(os.environ['AW_TEST_DIAGNOSTIC'])",
        ]
        (self.home / "policy.json").write_text(json.dumps(self.rules))
        value = "password=" + self.marker + " /other-project/" + self.marker
        with (
            patch.dict(os.environ, {"AW_TEST_DIAGNOSTIC": value}),
            patch.object(ACP, "ask", watch),
        ):
            t = self.run_job("verify-first")
        k = t["id"]
        self.assertEqual(t["state"], "done", t["reason"])
        self.assertGreaterEqual(len(captured), 4)
        for surface in (
            captured,
            details(self.app, k),
            self.db.history(k),
            self.db.get(k),
            (self.root / "fees.py").read_text(),
            Path(t["note"]).read_text("utf8"),
        ):
            self.assertNotIn(self.marker, str(surface))
        from workbench.removal import preview

        with self.assertRaises(Block):
            self.app.control(k, "delete")
        ticket = preview(self.app, {"id": k})
        self.app.control(k, "delete", expected=ticket["token"])
        self.assertEqual(self.db.history(k), [])
        with self.assertRaises(Block):
            self.db.get(k)
        self.assertFalse((self.home / "sessions" / k).exists())
        self.assertTrue(Path(t["note"]).is_file())

    def test_wrong_spec(self):
        k = self.new(change="bad")
        with (
            patch("workbench.profile.executable", return_value="openspec"),
            patch("workbench.profile.run", return_value=(0, b'{"state":"blocked"}')),
        ):
            self.app.drive(k)
        self.assertEqual(self.db.get(k)["state"], "blocked")

    def test_invalid_code(self):
        k = self.new(route="manual", note="")
        self.app.drive(k, {"op": "write", "path": "fees.py", "text": "def incomplete("})
        self.assertIn("failed", self.app.drive(k, {"op": "finish", "text": "success"}))
        self.assertNotEqual(self.db.get(k)["state"], "done")

    def test_functional_test_refuses_wrong_answer(self):
        for cmd in ("", "price"):
            k = self.new(route="manual", note="", check=cmd)
            self.app.drive(
                k, {"op": "write", "path": "fees.py", "text": "def price(x): return 0"}
            )
            self.app.drive(k, {"op": "finish", "text": "success"})
            self.assertEqual(self.db.get(k)["state"], "manual" if cmd else "review")
            (self.root / "fees.py").write_text("external")
            with self.assertRaises(Block):
                self.app.control(k, "accept", revision=1)

    def test_rule_files(self):
        path = self.root / "AGENTS.md"
        path.write_text("KEEP CONTRACT")
        t = self.db.get(self.new())
        self.assertIn("KEEP CONTRACT", context(self.home, t))
        path.write_text("discard old contract")
        with self.assertRaises(Block):
            validate(self.home, t)

    def test_exact_manual_acceptance(self):
        k = self.new(route="manual", check="", note="")
        self.app.drive(
            k,
            {"op": "write", "path": "fees.py", "text": "def price(x): return round(x)"},
        )
        self.app.drive(k, {"op": "finish", "text": "review me"})
        first = self.db.get(k)["proofs"][-1]["snapshot"]
        self.app.control(k, "amend", "Add a comment")
        self.app.drive(
            k,
            {
                "op": "write",
                "path": "fees.py",
                "text": "def price(x): return round(x) # v2",
            },
        )
        self.app.drive(k, {"op": "finish", "text": "revised"})
        latest = self.db.get(k)["proofs"][-1]["snapshot"]
        for rev, expected in [(1, first), (2, first), (2, None)]:
            with self.assertRaises(Block):
                self.app.control(k, "accept", revision=rev, expected=expected)
        self.app.control(k, "accept", revision=2, expected=latest)
        self.assertEqual(self.db.get(k)["state"], "done")

    def test_diagnostic_reconnect(self):
        from workbench.giga import check_dialog

        self.assertTrue(
            check_dialog(agent("dialog"), self.home, lambda: None)["resumed"]
        )

    def test_read_cannot_rebind(self):
        for op in (
            {"op": "read", "path": "fees.py"},
            {"op": "search", "query": "external"},
        ):
            (self.root / "fees.py").write_text("v1")
            t = self.db.get(self.new())
            t["modified"]["fees.py"] = t["reads"]["fees.py"]
            t["proofs"] = [{"snapshot": snapshot(t)}]
            (self.root / "fees.py").write_text("external")
            with self.assertRaises(Block):
                inspect_action(self.home, t, op, lambda: None)
            self.assertFalse(t["modified"])
            self.assertFalse(t["proofs"])

    def test_lock(self):
        with self.assertRaises(Block):
            Engine(self.home)

    def test_no_hardlinks(self):
        os.link(self.root / "fees.py", self.root / "copy.py")
        with self.assertRaises(Block):
            self.new()

    def test_time_limit(self):
        with self.assertRaises(Retry):
            run(
                [sys.executable, "-c", "import time;time.sleep(10)"],
                self.root,
                timeout=0.2,
            )
