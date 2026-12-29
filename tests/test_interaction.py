import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

from tests.fixture import Workspace
from workbench.engine import Engine
from workbench.runner import Block
from workbench.server import details
from workbench import questions
from workbench.paths import digest

REPLIES = [dict(choices=[1]), dict(choices=[0, 1]), dict(text="Свой вариант")]


def peer(scenario):
    return [
        sys.executable,
        "-IB",
        str(Path(__file__).with_name("interactive_peer.py").resolve()),
        scenario,
    ]


class Interactive(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "workbench"
        self.app = Engine(self.home, peer("ask"))
        self.addCleanup(lambda: self.app.close())
        self.job = dict(
            root=str(self.root), goal="Цвет и платформы", mode="agent", route="auto"
        )

    def start(self, scenario="ask", **kw):
        self.app.argv = peer(scenario)
        key = self.app.submit(dict(self.job, **kw))
        self.app.drive(key)
        return self.app.store.get(key)

    def settle(self, task):
        """Each scenario owns the same directory until the simulated owner releases it."""
        if task.get("nativePending") or task.get("packageIntent"):
            self.app.control(
                task["id"],
                "reconcile",
                "No external changes in the synthetic workspace",
                task["revision"],
                task["generation"],
            )
        self.app.control(task["id"], "cancel")

    def answer(self, task, replies=REPLIES):
        self.app.control(
            task["id"], "answer", replies, task["revision"], task["question"]["id"]
        )

    def test_explicit_and_policy(self):
        with self.assertRaises(Block):
            self.app.submit(dict(self.request, route="auto"))
        for dis in ("auto", "steps", "cli", "write", "code"):
            (self.home / "policy.json").write_text(json.dumps({"disabled": [dis]}))
            with self.assertRaises(Block):
                self.app.submit(self.job)

    def test_controlled_old_question(self):
        k = self.app.submit(dict(self.request, route="manual"))
        self.app.drive(k, dict(op="ask", text="Свободный вопрос"))
        t = self.app.store.get(k)
        self.answer(t, [dict(text="Новый ответ")])
        self.assertIn("Новый ответ", self.app.store.get(k)["decisions"][0])
        self.assertEqual(self.app.store.get(k)["state"], "manual")

    def test_questions_parameter_is_not_a_user_question(self):
        t = self.start("survey")
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertIsNone(t.get("question"))

    def test_interruption_during_verification_is_not_replayed(self):
        with patch("workbench.native.verify", side_effect=KeyboardInterrupt()):
            with self.assertRaises(KeyboardInterrupt):
                self.start("normal")
        self.app.close()
        self.app = Engine(self.home, peer("normal"))
        row = self.app.store.all()[0]
        self.assertEqual(row["nativePending"]["stage"], "verifying")
        self.assertEqual(row["state"], "blocked")
        with self.assertRaises(Block):
            self.app.control(row["id"], "resume")

    def test_manual_choices_resume_and_review(self):
        t = self.start()
        self.assertEqual(t["state"], "blocked", t["reason"])
        self.assertEqual(
            t["question"]["items"][0]["options"][0]["description"], "яркий"
        )
        self.assertNotIn("IGNORE", t["result"])
        self.app.close()
        self.app = Engine(self.home, peer("ask"))
        k = t["id"]
        with self.assertRaises(Block):
            self.app.control(k, "resume")
        for answers in (
            [],
            [{}, *REPLIES[1:]],
            [dict(choices=[0, 1]), *REPLIES[1:]],
            [dict(choices=[True]), *REPLIES[1:]],
        ):
            with self.assertRaises(Block):
                self.answer(t, answers)
        self.answer(t)
        with self.assertRaises(Block):
            self.answer(t)
        self.app.drive(k)
        final = self.app.store.get(k)
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(final["session"], t["session"])
        self.assertEqual(
            len([v for v in self.app.store.history(k) if v["kind"] == "allow"]), 2
        )
        self.assertNotIn("SYNTHETIC_DO_NOT_LOG", str(details(self.app, k)))
        self.app.control(
            k, "accept", revision=1, expected=final["proofs"][0]["snapshot"]
        )
        self.assertEqual(self.app.store.get(k)["state"], "done")

    def test_one_worker_delegate(self):
        k = self.app.submit(dict(self.job, answerBy="agent"))
        self.app.start()
        until = time.monotonic() + 9
        while time.monotonic() < until:
            t = self.app.store.get(k)
            if t["state"] not in ("queued", "running"):
                break
            time.sleep(0.025)
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertIn("Субагент Stolz AI", t["decisions"][0])
        self.assertIn("требованиям", t["decisions"][0])
        self.assertEqual(len(t["used_sessions"]), 1)
        self.assertEqual(t["steps"], 3)

    def test_from_question_to_checked_result(self):
        executable = Path(sys.executable).resolve()
        script = "import json,sys;from pathlib import Path;r=json.load(sys.stdin.buffer);sys.exit(0 if (Path(r['root'])/'fees.py').is_file() and r['snapshot'] else 2)"
        rule = dict(
            argv=[str(executable), "-I", "-c", script],
            sha256=digest(executable.read_bytes()),
        )
        (self.home / "policy.json").write_text(
            json.dumps({"checks": {"fixture": rule}})
        )
        t = self.start(answerBy="agent", check="fixture")
        self.app.drive(t["id"])
        end = self.app.store.get(t["id"])
        self.assertEqual(end["state"], "done", end["reason"])
        self.assertIn("Проверка · fixture", end["proofs"][0]["checks"])

    def test_short_decision_and_changed_policy(self):
        t = self.start(answerBy="agent")
        reply = '{"answers":[1,[0,1],"Свой вариант"],"reason":"Цель задачи"}'
        with patch("workbench.questions.giga.single", return_value=reply):
            self.app.drive(t["id"])
        self.assertEqual(self.app.store.get(t["id"])["state"], "review")
        old = self.start()
        (self.home / "policy.json").write_text('{"disabled":["auto"]}')
        with self.assertRaises(Block):
            self.answer(old)

    def test_stopped_before_send(self):
        from workbench.runner import Child

        send = Child.send

        def disconnected(child, data, *a, **kw):
            if b'"behavior":"allow"' in data:
                raise OSError("disconnect")
            return send(child, data, *a, **kw)

        with patch.object(Child, "send", disconnected):
            t = self.start("lost")
        self.assertTrue(t["nativePending"]["calls"])
        self.assertEqual(t["state"], "blocked")
        self.assertEqual(t["restarts"], 0)

    def test_delegate_failure_and_loop(self):
        for mode in ("invalid", "repeat", "swap"):
            t = self.start(mode, answerBy="agent")
            self.app.drive(t["id"])
            end = self.app.store.get(t["id"])
            self.assertEqual(end["state"], "blocked")
            if mode == "swap":
                self.assertIn("диалог", end["reason"])
            else:
                self.assertFalse(end["question"]["auto"])
            self.settle(end)

    def test_revoke_delegate_during_call(self):
        import threading

        t = self.start("slow", answerBy="agent")
        started = threading.Event()
        from workbench.runner import Child

        read = Child.read

        def watch(child, *args, **kwargs):
            started.set()
            return read(child, *args, **kwargs)

        with patch.object(Child, "read", watch):
            worker = threading.Thread(target=self.app.drive, args=(t["id"],))
            worker.start()
            self.assertTrue(started.wait(5))
            (self.home / "policy.json").write_text('{"disabled":["subagent"]}')
            worker.join(4)
            self.assertFalse(worker.is_alive())
        end = self.app.store.get(t["id"])
        self.assertEqual(end["state"], "blocked")
        self.assertFalse(end["decisions"])

    def test_loss_never_replayed(self):
        for mode in ("lost", "duplicate"):
            t = self.start(mode)
            self.assertEqual(t["state"], "blocked")
            self.assertTrue(t["nativePending"])
            self.assertEqual(t["restarts"], 0)
            with self.assertRaises(Block):
                self.app.control(t["id"], "resume")
            t.update(state="running")
            self.app.store.save(t, "test", "прерван")
            self.app.close()
            self.app = Engine(self.home, peer(mode))
            self.assertEqual(self.app.store.get(t["id"])["state"], "blocked")
            self.settle(self.app.store.get(t["id"]))

    def test_no_secret_and_stale_question(self):
        t = self.start("secret")
        self.assertNotIn("not-for-history", str(details(self.app, t["id"])))
        self.assertFalse(t.get("question"))
        self.settle(t)
        t = self.start()
        (self.root / "fees.py").write_text("changed")
        with self.assertRaises(Block):
            self.answer(t)
        self.app.control(t["id"], "refresh")
        with self.assertRaises(Block):
            self.answer(t)
        self.app.control(t["id"], "cancel")
        self.assertFalse(self.app.store.get(t["id"])["question"])

    def test_normalize_and_validate(self):
        for items in (
            [],
            [{"question": ""}],
            [{"question": "Q", "options": ["A", "A"]}],
        ):
            with self.assertRaises(Block):
                questions.normalized(items)

    def test_trusted_question_includes_hidden_binary_and_metadata_collisions(self):
        path = self.root / ".gitlab-ci.yml"
        path.write_text("before")
        st = path.stat()
        t = self.start()
        path.write_text("after!")
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
        with self.assertRaises(Block):
            self.answer(t)
        self.settle(t)
        t = self.start("normal")
        (self.root / "data.bin").write_bytes(b"\0fixture")
        with self.assertRaises(Block):
            self.app.control(
                t["id"], "accept", revision=1, expected=t["proofs"][0]["snapshot"]
            )
