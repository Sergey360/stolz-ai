"""Review steps use synthetic projects, sessions and observations only."""

import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from workbench import (
    conversation,
    models,
    operations,
    pipeline,
    planning,
    preferences,
    resources,
    review_inputs,
    scope,
    stages,
)
from workbench.engine import Engine
from workbench.paths import Block
from workbench.review_protocol import Evaluation


class ReviewCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "state"
        self.src = self.root / "sample"
        self.spec = fixture(self.src)
        for mock in (
            patch("workbench.resources.DIRECTORY", self.root / "claims"),
            structured_gate(),
            verify_gate(),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.app = Engine(self.home)
        self.addCleanup(lambda: self.app.close())
        self.job = dict(
            root=str(self.src),
            change="add-prices",
            mode="code",
            route="cli",
            goal="Correct the rounding",
            write=["fees.py"],
            split="manual",
        )

    def peer(self, mode="normal"):
        self.trace = self.root / "trace.jsonl"
        self.app.argv = [
            sys.executable,
            "-IB",
            str(Path(__file__).with_name("review_peer.py").resolve()),
            mode,
            str(self.trace),
        ]
        return self.app.argv

    def calls(self):
        if not self.trace.exists():
            return []
        return [json.loads(row) for row in self.trace.read_text("utf-8").splitlines()]

    def get(self):
        return self.app.store.get(self.key)

    def restart(self):
        command = self.app.argv
        self.app.close()
        self.app = Engine(self.home, command)


class Settings(ReviewCase):
    def test_explicit_revisioned_scope_and_legacy(self):
        db = self.app.store
        a = self.app.submit(self.job)
        info = preferences.describe(self.home, str(self.src))
        cfg = dict(enabled=True, model=dict(id="second", effort="high"), rounds=2)
        preferences.update(db, dict(revision=0, values=dict(reviewer=cfg)))
        task = dict(
            self.job,
            settingsRevision=1,
            projectKey=info["key"],
            policyVersion=info["policy"],
        )
        self.key = self.app.submit(task)
        self.assertEqual(self.get()["reviewer"], cfg)
        self.assertEqual(self.get()["answerBy"], "user")
        self.assertEqual(models.chosen(self.get(), "reviewer"), cfg["model"])
        for request in (
            self.job,
            dict(task, reviewer=dict(enabled=False)),
            dict(task, mode="analysis", write=[]),
        ):
            self.assertFalse(db.get(self.app.submit(request))["reviewer"]["enabled"])
        preferences.update(
            db, dict(revision=1, values=dict(reviewer=dict(enabled=False)))
        )
        self.assertEqual(db.db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.restart()
        self.assertFalse(self.app.store.get(a)["reviewer"]["enabled"])
        self.assertEqual(self.get()["reviewer"], cfg)

    def test_separate_model_and_constraints(self):
        data = dict(
            self.job, reviewer=dict(enabled=True), models=dict(primary=dict(id="first"))
        )
        t = self.app.store.get(self.app.submit(data))
        self.assertEqual(models.chosen(t, "reviewer"), {"id": "first"})
        t["reviewer"]["model"] = {}
        self.assertEqual(models.chosen(t, "reviewer"), {})
        for bad in (
            False,
            {"enabled": 1},
            {"enabled": True, "unknown": 5},
            {"enabled": True, "model": {"effort": "high"}},
            *[dict(enabled=True, rounds=x) for x in (0, 6, True, 1.1)],
        ):
            with self.assertRaises(Block):
                self.app.submit(dict(self.job, reviewer=bad))
        for route in ("manual", "acp", "steps"):
            with self.assertRaises(Block):
                self.app.submit(dict(data, route=route))
        for denied in ("review", "subagent", "steps", "cli", "models"):
            (self.home / "policy.json").write_text(
                json.dumps({"disabled": [denied]}), "utf-8"
            )
            with self.assertRaises(Block):
                self.app.submit(
                    dict(self.job, reviewer=dict(enabled=True, model={"id": "pro"}))
                )


class Steps(unittest.TestCase):
    def test_address_snapshot_and_terminal_transition(self):
        t = dict(id="job", revision=7, focus="first")
        step = pipeline.create(t, "review", {"role": "reader"}, "v", "content")
        for changed in ({"focus": "other"}, {"revision": 8}, {"id": "another"}):
            with self.assertRaises(Block):
                pipeline.current(
                    step, {**t, **changed}, "v", expected=step["id"], state="ready"
                )
        with self.assertRaises(Block):
            pipeline.current(step, t, "other", expected=step["id"], state="ready")
        pipeline.move(step, "sending")
        pipeline.move(step, "accepted")
        with self.assertRaises(Block):
            pipeline.move(step, "sending")
        with self.assertRaises(Block):
            pipeline.move(step, "manual")

    def test_repeat_and_budget_do_not_use_candidate_numbers(self):
        t = dict(id="job", revision=1)
        first = pipeline.create(t, "review", {}, "s1", "same")
        pipeline.move(first, "sending")
        pipeline.move(first, "returned", output={"finding": "needs work"})
        again = pipeline.create(t, "review", {}, "s2", "same", first)
        self.assertEqual(pipeline.stop_reason(again, 1, 3), "unchanged")
        changed = pipeline.create(t, "review", {}, "s3", "new", first)
        self.assertEqual(pipeline.stop_reason(changed, 1, 3), "")
        self.assertEqual(pipeline.stop_reason(changed, 0, 3), "budget")
        self.assertEqual(pipeline.stop_reason(changed, 1, 1), "budget")
        sibling = pipeline.create(dict(t, focus="b"), "review", {}, "s", "same", first)
        self.assertEqual(sibling["round"], 1)


class Inputs(ReviewCase):
    def create(self):
        self.key = self.app.submit(
            dict(
                self.job,
                reviewer=dict(enabled=True),
                mode="agent",
                route="auto",
                write=[],
            )
        )
        task = self.get()
        scope.begin(task, lambda: None)
        task.update(result="AUTHOR-PRIVATE", decisions=["DECISION-PRIVATE"])
        return task

    def change(self, task, edits):
        before = review_inputs.before_turn(task)
        for label, content in edits.items():
            (self.src / label).write_text(content, "utf-8")
        review_inputs.after_turn(task, before)
        task["nativeVersion"] = None
        return operations.verify(self.home, task, lambda: None)

    def test_auto_includes_cumulative_changes_without_other_files_or_author(self):
        (self.src / "other.py").write_text("UNRELATED", "utf-8")
        t = self.create()
        self.change(t, {"fees.py": "# A", "second.py": "# B"})
        proof = self.change(t, {"fees.py": "# A fixed"})
        paths = review_inputs.materials(t)
        raw = review_inputs.build(t, proof, paths)
        for text in ("UNRELATED", "AUTHOR-PRIVATE", "DECISION-PRIVATE", str(self.src)):
            self.assertNotIn(text, raw)
        data = json.loads(raw)
        self.assertEqual({row["text"] for row in data["files"]}, {"# B", "# A fixed"})
        self.assertIn("Price for region 1", raw)
        (self.src / "fees.py").write_text("other", "utf-8")
        with self.assertRaises(Block):
            review_inputs.build(t, proof, paths)

    def test_secret_large_or_excluded_does_not_create_partial_evaluation(self):
        for file, text in (
            ("config.txt", "password = abcdefgh"),
            ("huge.py", "X" * 64001),
            ("binary.bin", "test"),
            ("DECISION_POLICY.personal.md", "notes"),
            (".env", "hidden"),
        ):
            with self.subTest(file=file):
                t = self.create()
                proof = self.change(t, {file: text})
                with self.assertRaises(Block):
                    review_inputs.build(t, proof, review_inputs.materials(t))

    def test_unknown_direct_changes_survive_restart_as_unsafe(self):
        task = self.create()
        review_inputs.before_turn(task)
        self.app.store.save(task)
        self.restart()
        task = self.get()
        self.change(task, {"fees.py": "# fixed"})
        with self.assertRaises(Block):
            review_inputs.materials(task)

    def test_deletion_never_looks_like_partial_success(self):
        t = self.create()
        self.change(t, {"fees.py": "# A", "second.py": "# B"})
        before = review_inputs.before_turn(t)
        (self.src / "second.py").unlink()
        review_inputs.after_turn(t, before)
        t["nativeVersion"] = t["reviewFiles"]["last"]
        with self.assertRaises(Block):
            review_inputs.materials(t)

    def test_controlled_receipts_preserve_base_and_restrict_the_projection(self):
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        task = self.get()
        scope.begin(task, lambda: None)
        task.update(result="AUTHOR-PRIVATE", decisions=["DECISION-PRIVATE"])

        def write(body):
            op = operations.inspect_action(
                self.home,
                task,
                dict(op="write", path="fees.py", text=body),
                lambda: None,
            )
            task["inflight"] = op.receipt
            op.apply()
            operations.recover(task)

        old = operations.fetch(task, "fees.py")
        write(old.replace("int", "round"))
        proof = operations.verify(self.home, task, lambda: None)
        paths = review_inputs.materials(task)
        raw = review_inputs.build(task, proof, paths)
        self.assertNotIn("AUTHOR-PRIVATE", raw)
        self.assertNotIn("DECISION-PRIVATE", raw)
        self.assertEqual(json.loads(raw)["files"][0]["path"], "fees.py")
        self.assertIn("round(x)", raw)
        self.assertTrue(json.loads(raw)["files"][0]["lastEdit"])
        task["diffs"] = []
        write(old)
        self.assertEqual(review_inputs.materials(task), {})
        with self.assertRaises(Block):
            review_inputs.build(task, proof, paths)


class Protocol(ReviewCase):
    def test_workspace_retries_only_transient_windows_cleanup(self):
        error = PermissionError("Synthetic Windows sharing violation")
        error.winerror = 32
        with patch("workbench.models.tempfile.TemporaryDirectory") as directory:
            cleanup = directory.return_value.cleanup
            cleanup.side_effect = [error, error, None]
            with self.assertRaisesRegex(Block, "fixture"):
                with models.review_workspace():
                    raise Block("fixture")
            self.assertEqual(cleanup.call_count, 3)
            cleanup.side_effect = PermissionError("Other failure")
            with self.assertRaisesRegex(PermissionError, "Other failure"):
                with models.review_workspace():
                    pass
            self.assertEqual(cleanup.call_count, 4)

    def setUp(self):
        super().setUp()
        self.eval = Evaluation(
            json.dumps(
                dict(
                    scenarios=[],
                    conditions=[dict(id="exact-condition")],
                    checks=[],
                    files=[
                        dict(path="fees.py", text="def price(x):\n    return int(x)")
                    ],
                )
            )
        )
        self.claimed = []

    def evaluate(self, mode, choice=None, claim=None):
        return models.read_only(
            self.peer(mode),
            choice or {},
            self.eval.prompt,
            lambda: None,
            10,
            claim or self.claimed.append,
        )

    def test_strict_decisions(self):
        finding = dict(
            condition="C1", path="fees.py", line=2, problem="1", expected="2"
        )
        correct = dict(decision="revise", findings=[finding])
        result = self.eval.decode(json.dumps(correct))
        self.assertEqual(result["findings"][0]["condition"], "exact-condition")
        fenced = "```json\n" + json.dumps(correct) + "\n```"
        self.assertEqual(self.eval.decode(fenced), result)
        for bad in [
            "see " + fenced,
            fenced + " extra",
            fenced + "\n" + fenced,
            json.dumps(correct) + json.dumps(correct),
            fenced.replace('"C1"', '"unrelated"'),
            fenced.replace('"revise"', '"accept"'),
            "[]",
            "true",
            "extra\n{}",
            '{"decision":"accept","decision":"accept","findings":[]}',
            *[
                json.dumps(v)
                for v in [
                    dict(correct, decision="accept"),
                    dict(correct, op="write"),
                    dict(correct, findings=[]),
                    dict(correct, findings=[finding] * 2),
                    dict(decision="abstain", findings=[]),
                    dict(correct, decision="accept", findings=None),
                    *[
                        dict(correct, findings=[dict(finding, **edits)])
                        for edits in (
                            dict(path="other.py"),
                            dict(condition="other"),
                            dict(line=False),
                            dict(line=3),
                            dict(problem=" "),
                            dict(expected="password=notarealpassword"),
                            dict(operation="write"),
                            dict(problem="bad\nline"),
                        )
                    ],
                ]
            ],
        ]:
            with self.subTest(bad=bad), self.assertRaises(Block):
                self.eval.decode(bad)

    def test_default_and_explicit_session(self):
        raw, confirmed = self.evaluate("legacy")
        self.assertEqual(confirmed, {"id": "builtin"})
        self.assertEqual(self.eval.decode(raw)["decision"], "revise")
        choice = dict(id="pro", effort="high")
        raw, confirmed = self.evaluate("accept", choice)
        self.assertEqual(confirmed, choice)
        self.assertEqual(self.eval.decode(raw)["decision"], "accept")
        self.assertEqual(len(set(self.claimed)), 2)
        self.assertEqual(self.claimed, [row["id"] for row in self.calls()])

    def test_failed_controls_and_claim_do_not_send(self):
        for mode, choice in (
            ("normal", dict(id="missing")),
            ("no-effort", dict(id="pro", effort="high")),
            ("normal", dict(id="pro", effort="low")),
            ("legacy", dict(id="pro")),
        ):
            with self.assertRaises(Block):
                self.evaluate(mode, choice)
        self.assertFalse(self.claimed)

        def reject(_):
            raise Block("occupied")

        with self.assertRaisesRegex(Block, "occupied"):
            self.evaluate("normal", claim=reject)
        self.assertFalse(self.calls())

    def test_forbidden_tool_wrong_model_or_disconnect(self):
        for mode in ("tool", "unsafe", "swap", "disconnect"):
            with self.subTest(mode=mode), self.assertRaises(Block):
                self.evaluate(mode, dict(id="pro"))


class RunCase(ReviewCase):
    def start(self, mode="normal", *, auto=False, rounds=3, model="inherit", **fields):
        self.peer(mode)
        job = dict(self.job, reviewer=dict(enabled=True, rounds=rounds, model=model))
        if auto:
            job.update(mode="agent", route="auto", write=[])
        self.key = self.app.submit({**job, **fields})
        return self.step("ready")

    def step(self, phase):
        self.app.drive(self.key)
        task = self.get()
        self.assertEqual(
            (task.get("reviewStep") or {}).get("state"),
            phase,
            (task["state"], task["reason"], task["steps"]),
        )
        return task

    def edit(self, op, **kwargs):
        task = self.get()
        return stages.edit(
            self.app,
            dict(
                id=self.key,
                op=op,
                planRevision=planning.plan(task)["revision"],
                revision=task["revision"],
                generation=task["generation"],
                request=uuid.uuid4().hex,
                **kwargs,
            ),
        )

    def manual(self, **kwargs):
        task = self.get()
        data = dict(
            revision=task["revision"],
            expected=task["reviewStep"]["id"],
            generation=task["generation"],
            node=task.get("focus", ""),
            text="I checked the staged file against the selected condition.",
        )
        self.app.control(self.key, "reviewManually", **{**data, **kwargs})


class Dispatch(RunCase):
    def loop(self, **args):
        t = self.start(**args)
        self.assertEqual(self.app.capacity, 1)
        self.assertEqual(t["proofs"], [])
        original = t["session"]
        old = t["reviewStep"]["snapshot"]
        t = self.step("returned")
        self.assertEqual(t["session"], original)
        self.assertNotIn("reviewFeedback", t["decisions"])
        self.assertEqual(
            t["reviewStep"]["output"]["findings"][0]["condition"],
            t["reviewStep"]["proof"]["conditions"][0]["id"],
        )
        t = self.step("ready")
        self.assertEqual(t["reviewStep"]["round"], 2)
        self.assertNotEqual(t["reviewStep"]["snapshot"], old)
        self.assertEqual(t["proofs"], [])
        t = self.step("accepted")
        self.assertEqual(t["session"], original)
        self.assertEqual(t["state"], "review")
        self.assertEqual(t["proofs"][0]["criteria"], {})
        self.assertEqual(t["proofs"][0]["review"]["state"], "accepted")
        self.assertEqual(t["reviewStep"]["attempts"][0]["state"], "returned")
        calls = self.calls()
        authors = [r for r in calls if r["role"] == "author"]
        readers = [r for r in calls if r["role"] == "review"]
        self.assertEqual({r["id"] for r in authors}, {original})
        self.assertTrue(authors[-1]["feedback"])
        self.assertTrue(all(r["resume"] for r in authors[1:]))
        self.assertEqual(len(readers), 2)
        self.assertEqual(len({original, *[r["id"] for r in readers]}), 3)
        self.assertEqual(t["steps"], len(calls))
        self.assertFalse(any(r["resume"] for r in readers))
        self.assertIn("return round(x)", operations.fetch(t, "fees.py"))
        with self.assertRaises(Block):
            self.app.control(self.key, "accept", revision=t["revision"], expected=old)
        self.app.control(
            self.key,
            "accept",
            revision=t["revision"],
            expected=t["proofs"][0]["snapshot"],
        )
        self.assertEqual(self.get()["state"], "done")
        return readers

    def test_cli_loop(self):
        readers = self.loop(model=dict(id="pro", effort="high"))
        self.assertEqual(
            {(r["model"], r["effort"]) for r in readers}, {("pro", "high")}
        )

    def test_auto_loop(self):
        readers = self.loop(auto=True)
        for row in readers:
            self.assertEqual(row["paths"], ["fees.py", "second.py"])

    def test_same_id_is_refused_before_sending(self):
        self.start("collision")
        t = self.step("held")
        self.assertIn("ID", t["reason"])
        self.assertFalse(any(c["role"] == "review" for c in self.calls()))

    def test_independent_stage_remains_open_then_root_integrates(self):
        self.peer()
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        task = self.get()
        cid = next(iter(planning.obligations(task, scope.index(task))))
        self.edit(
            "add",
            item=dict(
                goal="Correct the pricing formula",
                write=["fees.py"],
                outcomes=[cid],
                method="independent",
            ),
            start=True,
        )
        for phase in ("ready", "returned", "ready", "accepted"):
            t = self.step(phase)
        entry = planning.current(t)
        self.assertEqual(t["state"], "review")
        self.assertEqual(entry["evidence"], {})
        self.assertEqual(t["reviewStep"]["address"]["node"], entry["id"])
        self.assertEqual(entry["candidate"]["review"]["state"], "accepted")
        evidence = dict(
            node=entry["id"],
            snapshot=entry["candidate"]["snapshot"],
            condition=cid,
            note="Example now yields two",
            reference="review-1",
        )
        with self.assertRaises(Block):
            self.edit("evidence", reviewer="GigaCode", **evidence)
        self.edit("evidence", reviewer="Reviewer B", **evidence)
        root = self.get()
        self.assertNotIn("reviewStep", root)
        self.assertFalse(root.get("session"))
        self.assertEqual(root["plan"]["status"], "integrating")
        integrated = self.step(None)
        self.assertEqual(integrated["plan"]["status"], "integrated")
        self.assertEqual(integrated["state"], "review")
        self.assertEqual(len([c for c in self.calls() if c["role"] == "review"]), 2)

    def test_machine_evidence_is_collected_again_after_repair(self):
        exe = Path(sys.executable).resolve()
        script = (
            "import json,sys,pathlib;request=json.load(sys.stdin.buffer);"
            "content=(pathlib.Path(request['root'])/'fees.py').read_text('utf-8');"
            "passed=[c['id'] for c in request['criteria'] if 'return round(x)' in content];"
            "print(json.dumps(dict(snapshot=request['snapshot'],passed=passed)))"
        )
        rule = dict(
            argv=[str(exe), "-IB", "-c", script],
            sha256=operations.digest(exe.read_bytes()),
        )
        (self.home / "policy.json").write_text(
            json.dumps({"checks": {"proof": rule}}), "utf-8"
        )
        first = self.start(check="proof")
        self.assertEqual(first["reviewStep"]["proof"]["criteria"], {})
        self.step("returned")
        second = self.step("ready")
        self.assertTrue(second["reviewStep"]["proof"]["criteria"])
        self.assertFalse(second["proofs"])
        final = self.step("accepted")
        self.assertEqual(final["state"], "done")
        receipt = final["proofs"][-1]
        self.assertTrue(stages.passed(receipt))
        self.assertEqual(receipt["snapshot"], second["reviewStep"]["snapshot"])
        self.assertEqual(len([c for c in self.calls() if c["role"] == "review"]), 2)

    def test_retry_machine_check_requires_a_new_review(self):
        exe = Path(sys.executable).resolve()
        rule = dict(
            argv=[str(exe), "-I", "-c", "print('OK')"],
            sha256=operations.digest(exe.read_bytes()),
        )
        (self.home / "policy.json").write_text(
            json.dumps({"checks": {"proof": rule}}), "utf-8"
        )
        self.start("accept", check="proof")
        first = self.step("accepted")
        self.assertEqual(first["state"], "review")
        self.edit("retryCheck")
        second = self.step("ready")
        self.assertEqual(second["proofs"], [])
        self.assertNotEqual(second["reviewStep"]["id"], first["reviewStep"]["id"])
        self.assertEqual(second["session"], first["session"])
        final = self.step("accepted")
        self.assertEqual(final["state"], "review")
        self.assertEqual(final["proofs"][0]["criteria"], {})
        self.assertEqual(len([c for c in self.calls() if c["role"] == "review"]), 2)


class Recovery(RunCase):
    def intercept(self, callback, verdict="accept"):
        def evaluate(assignment, prompt, check, timeout, claim):
            claim(str(uuid.uuid4()))
            self.assertEqual(self.get()["reviewStep"]["state"], "sending")
            callback()
            return json.dumps(dict(decision=verdict, findings=[])), {"id": "test"}

        return patch.object(
            self.app.providers.resolve(self.get()), "evaluate", evaluate
        )

    def test_limit_no_silent_replay_and_manual_receipt(self):
        self.start(rounds=1)
        task = self.step("held")
        self.assertEqual(task["reviewStep"]["output"]["decision"], "revise")
        self.assertEqual(task["proofs"], [])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        for stale in (
            {"node": "wrong"},
            {"expected": "stale"},
            {"revision": -1},
            {"generation": -1},
            {"text": " "},
        ):
            with self.assertRaises(Block):
                self.manual(**stale)
        self.manual()
        t = self.get()
        self.assertEqual(t["state"], "review")
        self.assertFalse(t["proofs"][0]["criteria"])
        decision = t["proofs"][0]["review"]
        self.assertEqual(decision["state"], "manual")
        self.assertEqual(decision["manual"]["by"], "owner")
        self.assertIn("staged", decision["manual"]["note"])
        with self.assertRaises(Block):
            self.manual()

    def test_repeated_contents_with_a_new_report_do_not_use_a_call(self):
        self.start("unchanged")
        previous = self.step("returned")
        self.restart()
        after = self.step("held")
        self.assertIn("повторно", after["reason"])
        self.assertNotEqual(after["result"], previous["result"])
        self.assertEqual(
            after["reviewStep"]["version"], previous["reviewStep"]["version"]
        )
        self.assertEqual(len([c for c in self.calls() if c["role"] == "review"]), 1)

    def test_root_budget_blocks_next_call(self):
        (self.home / "policy.json").write_text(json.dumps({"maxSteps": 3}), "utf-8")
        self.start()
        t = self.step("held")
        self.assertEqual((t["state"], t["steps"]), ("blocked", 3))
        self.assertIn("бюджет", t["reason"])
        self.assertEqual(len(self.calls()), 3)

    def test_failed_author_resume_never_creates_a_fresh_dialog(self):
        self.start("lost")
        t = self.step("returned")
        blocked = self.step("returned")
        self.assertEqual(blocked["session"], t["session"])
        self.assertEqual(blocked["state"], "blocked")
        self.assertEqual(blocked["restarts"], 0)
        self.assertTrue(self.calls()[-1]["resume"])

    def test_recover_before_and_after_intent_and_preserve_resource(self):
        t = self.start()
        owner = Engine(self.root / "other", self.app.argv)
        self.addCleanup(owner.close)
        other = owner.submit(self.job)
        with self.assertRaises(Block):
            owner.drive(other)
        t.update(state="running", generation=t["generation"] + 1)
        self.app.store.save(t)
        self.restart()
        self.assertEqual(self.get()["state"], "queued")
        with self.assertRaises(Block):
            owner.drive(other)
        returned = self.step("returned")
        self.assertEqual(returned["session"], t["session"])
        with self.assertRaises(Block):
            owner.drive(other)
        self.step("ready")

        def crash():
            raise SystemExit(4)

        with self.intercept(crash), self.assertRaises(SystemExit):
            self.app.drive(self.key)
        self.restart()
        self.assertEqual(self.get()["reviewStep"]["state"], "held")
        self.assertEqual(self.get()["state"], "blocked")
        with self.assertRaises(Block):
            owner.drive(other)
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.manual()
        with self.assertRaises(Block):
            owner.drive(other)
        t = self.get()
        self.app.control(
            self.key,
            "accept",
            revision=t["revision"],
            expected=t["proofs"][0]["snapshot"],
        )
        owner.drive(other)
        # The competing root can acquire the tree now, but its earlier snapshot is stale.
        contender = owner.store.get(other)
        self.assertEqual(contender["state"], "blocked")
        self.assertIn("изменено извне", contender["reason"])

    def test_pause_fences_late_answer(self):
        self.start()
        with self.intercept(lambda: self.app.control(self.key, "pause")):
            t = self.step("held")
        self.assertEqual(t["state"], "paused")
        self.assertNotIn("output", t["reviewStep"])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.manual()
        self.assertEqual(self.get()["state"], "review")

    def test_cancel_releases_tree_after_late_reply(self):
        self.start()
        with self.intercept(lambda: self.app.control(self.key, "cancel")):
            t = self.step("held")
        self.assertEqual(t["state"], "cancelled")
        self.assertFalse(t["proofs"])
        with self.assertRaises(Block):
            self.manual()
        contender = self.app.store.get(self.app.submit(self.job))
        locks = resources.acquire(contender, self.home)
        self.assertTrue(locks)
        resources.release(locks)

    def test_new_message_retires_old_answer_in_the_same_author_session(self):
        initial = self.start()
        data = dict(
            id=self.key,
            node="",
            revision=initial["revision"],
            token=uuid.uuid4().hex,
            text="Revisit this calculation.",
        )
        with self.intercept(lambda: conversation.enqueue(self.app, data)):
            stale = self.step("held")
        self.assertEqual(stale["state"], "queued")
        self.assertFalse(stale["proofs"])
        t = self.step("ready")
        self.assertIn(data["text"], t["decisions"])
        self.assertEqual(t["session"], initial["session"])
        self.assertNotEqual(t["reviewStep"]["id"], initial["reviewStep"]["id"])
        self.assertEqual(t["reviewStep"]["round"], 1)
        self.assertEqual(t["reviewStep"]["attempts"], [])

    def test_external_change_between_request_and_reply(self):
        self.start()
        with self.intercept(
            lambda: (self.src / "fees.py").write_text("# changed", "utf-8")
        ):
            t = self.step("held")
        self.assertEqual(t["proofs"], [])
        with self.assertRaises(Block):
            self.manual()

    def test_edited_spec_stops_before_transmitting(self):
        self.start()
        with (self.spec / "tasks.md").open("a", encoding="utf-8") as file:
            file.write("\nNew condition\n")
        self.assertEqual(self.step("held")["state"], "blocked")
        self.assertFalse(any(c["role"] == "review" for c in self.calls()))
        with self.assertRaises(Block):
            self.manual()

    def test_policy_revocation_invalidates_manual_and_machine(self):
        self.start()
        with self.intercept(
            lambda: (self.home / "policy.json").write_text(
                json.dumps({"disabled": ["review"]}), "utf-8"
            )
        ):
            t = self.step("held")
        self.assertFalse(t["proofs"])
        with self.assertRaises(Block):
            self.manual()

    def test_invalid_finding_never_creates_an_author_turn(self):
        self.start("foreign")
        t = self.step("held")
        self.assertEqual(t["state"], "blocked")
        self.assertNotIn("output", t["reviewStep"])
        self.assertFalse([c for c in self.calls() if c["feedback"]])

    def test_reworded_reports_do_not_restart_or_invoke_the_reviewer(self):
        self.peer("empty-finish")
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        t = self.step(None)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("Три отчёта", t["reason"])
        self.assertFalse(t["modified"] or t["proofs"])
        self.assertEqual((t["steps"], t["restarts"]), (3, 0))
        self.assertEqual(
            [(call["role"], call["id"]) for call in self.calls()],
            [("author", t["session"])] * 3,
        )

    def test_empty_finish_streak_is_reset_by_read_and_new_message(self):
        self.peer("reset-finish")
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        save = self.app.save

        def clarify(task, kind, message):
            save(task, kind, message)
            # Two reports, read, two more reports, clarification, then three.
            if kind == "operation" and task["steps"] == 5:
                conversation.enqueue(
                    self.app,
                    dict(
                        id=self.key,
                        node="",
                        revision=task["revision"],
                        token=uuid.uuid4().hex,
                        text="Please revise fees.py",
                    ),
                )

        with patch.object(self.app, "save", clarify):
            t = self.step(None)
        self.assertIn("Три отчёта", t["reason"])
        self.assertIn("Please revise fees.py", t["decisions"])
        self.assertEqual((t["steps"], t["restarts"], t["repeat"]), (8, 0, 3))
        self.assertEqual({row["id"] for row in self.calls()}, {t["session"]})

    def test_first_empty_finish_allows_a_real_edit_and_review(self):
        t = self.start("recover-finish")
        self.assertEqual((t["steps"], len(t["diffs"])), (3, 1))
        self.assertEqual({row["id"] for row in self.calls()}, {t["session"]})
        self.assertEqual(t["reviewStep"]["round"], 1)
        self.step("returned")

    def test_without_review_the_original_finish_failure_is_preserved(self):
        self.peer("legacy-finish")
        self.key = self.app.submit(self.job)
        t = self.step(None)
        self.assertEqual((t["state"], len(t["diffs"])), ("review", 1))
        self.assertEqual(len(self.calls()), 3)

    def test_incomplete_action_gets_one_same_session_format_hint(self):
        t = self.start("missing")
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        self.assertEqual({row["id"] for row in calls}, {t["session"]})
        self.assertEqual(len(t["diffs"]), 1)

    def test_repeated_incomplete_action_never_writes(self):
        self.peer("always-missing")
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        t = self.step(None)
        self.assertEqual(t["state"], "blocked")
        self.assertIn("text", t["reason"])
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(t["modified"])


class FormatCorrection(RunCase):
    def begin_hint(self, callback, *, mode="missing", kind="format"):
        self.peer(mode)
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        save = self.app.save

        def interpose(task, action, message):
            save(task, action, message)
            if action == kind and task.get("formatCorrection"):
                callback()

        with patch.object(self.app, "save", interpose):
            self.app.drive(self.key)

    def test_before_send_restart_preserves_only_one_attempt(self):
        def crash():
            raise SystemExit(4)

        with self.assertRaises(SystemExit):
            self.begin_hint(crash, mode="always-missing")
        self.restart()
        task = self.step(None)
        self.assertEqual(task["state"], "blocked")
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(task["steps"], 2)
        self.assertTrue(self.calls()[-1]["hint"])
        self.assertFalse(task["modified"])

    def test_after_send_restart_cannot_repeat(self):
        def crash():
            raise SystemExit(4)

        with self.assertRaises(SystemExit):
            self.begin_hint(crash, kind="intent")
        self.restart()
        self.assertEqual(self.get()["state"], "blocked")
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.assertEqual(len(self.calls()), 1)
        self.assertFalse(self.get()["modified"])

    def test_message_removes_old_hint(self):
        def clarify():
            conversation.enqueue(
                self.app,
                dict(
                    id=self.key,
                    node="",
                    revision=1,
                    token=uuid.uuid4().hex,
                    text="Fresh direction",
                ),
            )

        self.begin_hint(clarify)
        task = self.get()
        self.assertEqual(task["reviewStep"]["state"], "ready")
        self.assertIn("Fresh direction", task["decisions"])
        self.assertFalse(any(c["hint"] for c in self.calls()))

    def test_pause_retains_pending_hint_before_a_single_resume(self):
        self.begin_hint(lambda: self.app.control(self.key, "pause"), mode="extra")
        self.assertEqual(self.get()["state"], "paused")
        self.assertFalse(self.get()["modified"])
        self.assertEqual(len(self.calls()), 1)
        self.app.control(self.key, "resume")
        new = self.step("ready")
        self.assertEqual(len(new["diffs"]), 1)
        self.assertEqual([x["hint"] for x in self.calls()], [False, True, False])

    def test_cancel_before_resend(self):
        self.begin_hint(lambda: self.app.control(self.key, "cancel"))
        self.assertEqual(self.get()["state"], "cancelled")
        self.assertFalse(self.get()["modified"])
        self.assertEqual(len(self.calls()), 1)

    def test_unknown_action_does_not_get_a_hint(self):
        self.peer("unknown")
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        self.assertEqual(self.step(None)["state"], "blocked")
        self.assertEqual(len(self.calls()), 1)

    def test_disabled_operation_is_not_retried_for_invalid_fields(self):
        (self.home / "policy.json").write_text(
            json.dumps({"disabled": ["status"]}), "utf-8"
        )
        self.peer("denied")
        self.key = self.app.submit(dict(self.job, reviewer=dict(enabled=True)))
        self.assertEqual(self.step(None)["state"], "blocked")
        self.assertEqual(len(self.calls()), 1)
