"""Root ownership, stage sessions, evidence, coverage and bounded handoff regressions."""

import json
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench import conversation, packets, planning, scope, stages
from workbench.engine import Engine
from workbench.paths import Block, digest


class Stages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        registry = patch("workbench.resources.DIRECTORY", self.root / "test-claims")
        registry.start()
        self.addCleanup(registry.stop)
        self.home = self.root / "profile"
        self.project = self.root / "prices"
        self.project.mkdir()
        self.app = Engine(self.home, agent("analysis"))
        self.addCleanup(lambda: self.app.close())
        for mock in (structured_gate(), verify_gate()):
            mock.start()
            self.addCleanup(mock.stop)

    def start(self, count=2, split="auto", **kw):
        self.base = fixture(self.project, count)
        self.key = self.app.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                goal="Review all prices",
                change="add-prices",
                split=split,
                **kw,
            )
        )
        return self.step()

    def step(self):
        self.app.drive(self.key)
        return self.get()

    def get(self):
        return self.app.store.get(self.key)

    def op(self, op, **fields):
        task = self.get()
        return dict(
            id=self.key,
            planRevision=task["plan"]["revision"],
            revision=task["revision"],
            generation=task["generation"],
            request=uuid.uuid4().hex,
            op=op,
            **fields,
        )

    def confirm(self):
        t = self.get()
        entry = planning.current(t)
        request = self.op(
            "evidence",
            node=entry["id"],
            condition=entry["dod"][0]["id"],
            snapshot=entry["candidate"]["snapshot"],
            note="Confirmed two units",
        )
        stages.edit(self.app, request)
        return request

    def test_one_slot_two_sessions(self):
        t = self.start()
        self.assertEqual(t["state"], "queued", t["reason"])
        self.assertEqual(t["steps"], 0)
        self.assertTrue(t.get("focus"), str(t.get("plan")))
        self.assertIsNone(self.app.busy)
        first = self.step()
        self.assertEqual(first["state"], "review", first["reason"])
        self.assertTrue(first["session"])
        self.assertFalse(first.get("packageIntent"))
        self.assertEqual(
            planning.current(first)["packageAttempts"][0]["phase"], "delivered"
        )
        with self.assertRaises(Block):
            self.app.control(
                self.key,
                "accept",
                revision=first["revision"],
                expected=first["proofs"][-1]["snapshot"],
            )
        req = self.confirm()
        self.assertEqual(stages.edit(self.app, req)["complete"], 1)
        second = self.step()
        self.assertEqual(second["state"], "review", second["reason"])
        self.assertNotEqual(first["session"], second["session"])
        self.confirm()
        self.assertEqual(self.get()["plan"]["status"], "integrating")
        final = self.step()
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(final["plan"]["status"], "integrated")
        self.assertIsNone(final.get("focus"))
        self.assertEqual(final["steps"], 5)
        self.assertEqual(len(final["used_sessions"]), 2)
        self.assertEqual(self.app.limits()[0], 1)
        self.app.control(
            self.key,
            "accept",
            revision=final["revision"],
            expected=final["proofs"][0]["snapshot"],
        )
        self.assertEqual(self.get()["state"], "done")

    def test_api_material_is_bound_to_child_and_never_resolves_a_condition(self):
        from tests.api_endpoint import endpoint

        self.start()
        first = self.step()
        api = self.app.api_steps.handle
        with endpoint() as server:
            row = api("api-save", dict(name="Reader", model="writer", base=server.base,
                                       protocol="chat", roots=[str(self.project)], auth="none"))

            def material(t):
                preview = api("api-preview", dict(
                    id=self.key, profile=row["id"], profileRevision=row["revision"],
                    revision=t["revision"], generation=t["generation"], node=t["focus"],
                    instruction="Read a price", fragment="A small test",
                ))
                payload = dict(step=preview["step"], confirmed=True)
                self.assertTrue(api("api-send", payload)["returnable"])
                return payload

            previous = material(first)
            api("api-return", previous)
            again = self.step()
            self.assertEqual(again["state"], "review", again["reason"])
            self.assertEqual((again["focus"], again["session"]), (first["focus"], first["session"]))
            self.assertEqual(planning.public(again)["complete"], 0)
            self.assertEqual(api("api-return", previous)["delivery"], "delivered")
            outdated = material(again)
            self.confirm()
            second = self.step()
            self.assertNotEqual(second["focus"], first["focus"])
            with self.assertRaises(Block):
                api("api-return", outdated)
            self.assertEqual(len(server.calls), 2)
            self.assertFalse(conversation.pending(self.app.store, second))

    def test_thirty_no_recursion_or_duplicate_work(self):
        t = self.start(30, "suggest")
        self.assertEqual(t["state"], "paused", t["reason"])
        p = t["plan"]
        self.assertEqual(len(p["items"]), 30)
        self.assertEqual(t["steps"], 0)
        earlier = p["items"][0]
        self.assertTrue(earlier["dor"]["terms"])
        self.assertIn("region 1 ", earlier["dod"][0]["then"])
        preview = packets.preview(self.app, t, earlier)
        self.assertIn("region 1 ", json.dumps(preview, ensure_ascii=False))
        self.assertNotIn("region 30", json.dumps(preview, ensure_ascii=False))
        with self.assertRaises(Block):
            stages.edit(
                self.app,
                self.op(
                    "add",
                    item=dict(goal="Same result", outcomes=[earlier["dod"][0]["id"]]),
                ),
            )
        planning.propose(t, scope.index(t))
        self.assertEqual(len(t["plan"]["items"]), 30)
        self.assertEqual(self.get()["plan"]["revision"], p["revision"])
        stages.edit(self.app, self.op("single"))
        single = self.step()
        self.assertEqual(single["state"], "review")
        self.assertEqual(len(single["proofs"][-1]["conditions"]), 30)

    def test_single_session_and_graph(self):
        t = self.start(1)
        self.assertFalse(t.get("focus"))
        self.assertEqual(t["state"], "review", t["reason"])
        self.app.control(
            self.key,
            "accept",
            revision=t["revision"],
            expected=t["proofs"][-1]["snapshot"],
        )
        book = scope.index(t)
        cid = next(iter(planning.obligations(t, book)))
        for patch_data in (
            dict(after=["alien"]),
            dict(write=["wrong.py"]),
            dict(parent="child"),
        ):
            with self.assertRaises(Block):
                stages.edit(
                    self.app,
                    self.op(
                        "add", item=dict(goal="price", outcomes=[cid], **patch_data)
                    ),
                )
        with self.assertRaises(Block):
            planning.graph([dict(id="a", after=["b"]), dict(id="b", after=["a"])])
        self.assertEqual(self.get()["state"], "done")
        cmd = self.op("add", item=dict(goal="Analysis", outcomes=[cid]), start=True)
        self.assertEqual(len(stages.edit(self.app, cmd)["items"]), 1)
        self.assertEqual(len(stages.edit(self.app, cmd)["items"]), 1)
        next_turn = self.step()
        self.assertNotEqual(next_turn["session"], t["session"])
        self.assertEqual(next_turn["parent"]["session"], t["session"])

    def test_check_result_must_identify_exact_criteria(self):
        executable = Path(sys.executable).resolve()
        script = (
            "import json,sys;r=json.load(sys.stdin.buffer);"
            "print(json.dumps(dict(snapshot=r['snapshot'],passed=[k['id'] for k in r.get('criteria',[])])))"
        )
        rule = dict(
            argv=[str(executable), "-I", "-c", script],
            sha256=digest(executable.read_bytes()),
        )
        (self.home / "policy.json").write_text(json.dumps({"checks": {"proof": rule}}))
        self.start(check="proof")
        self.assertEqual(self.step()["state"], "queued")
        self.assertEqual(self.step()["state"], "queued")
        final = self.step()
        self.assertEqual(final["state"], "done", final["reason"])
        self.assertEqual(planning.public(final)["complete"], 2)

    def test_interrupted_aggregate_command_requires_owner(self):
        executable = Path(sys.executable).resolve()
        script = (
            "import json,sys;r=json.load(sys.stdin.buffer);"
            "print(json.dumps(dict(snapshot=r['snapshot'],passed=[k['id'] for k in r['criteria']])))"
        )
        rule = dict(argv=[str(executable), "-I", "-c", script],
                    sha256=digest(executable.read_bytes()))
        (self.home / "policy.json").write_text(json.dumps(dict(checks=dict(proof=rule))))
        self.start(check="proof")
        self.step()
        self.step()
        with patch("workbench.operations.run", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.step()
        self.app.close()
        self.app = Engine(self.home, agent("analysis"))
        current = self.get()
        self.assertEqual(current["state"], "blocked")
        self.assertEqual(current["pendingCheck"]["op"], "integrate")
        self.assertTrue(current["checkRunning"])
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")

    def test_missing_aggregate_observation_never_reuses_stage_receipt(self):
        executable = Path(sys.executable).resolve()
        gate = self.root / "missing"
        gate.touch()
        script = (
            "import json,sys,pathlib;r=json.load(sys.stdin.buffer);"
            "all_ids=[k['id'] for k in r.get('criteria',[])];"
            "subset=all_ids[:1] if pathlib.Path(sys.argv[1]).exists() else all_ids;"
            "print(json.dumps(dict(snapshot=r['snapshot'],passed=subset)))"
        )
        rule = dict(
            argv=[str(executable), "-I", "-c", script, str(gate)],
            sha256=digest(executable.read_bytes()),
        )
        (self.home / "policy.json").write_text(json.dumps({"checks": {"proof": rule}}))
        self.start(check="proof")
        self.step()
        self.step()
        t = self.step()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["plan"]["status"], "integrating")
        proof = t["proofs"][-1]
        self.assertEqual(len(proof["criteria"]), 1)
        self.assertEqual(len(proof["conditions"]), 2)
        with self.assertRaises(Block):
            self.app.control(
                self.key, "accept", revision=t["revision"], expected=proof["snapshot"]
            )
        gate.unlink()
        stages.edit(self.app, self.op("retryCheck"))
        second = self.step()
        self.assertEqual(second["state"], "done", second["reason"])
        self.assertEqual(second["plan"]["status"], "integrated")
        self.assertEqual(len(second["proofs"][-1]["criteria"]), 2)
        self.assertEqual(second["used_sessions"], t["used_sessions"])
        self.assertEqual(second["steps"], t["steps"] + 1)
        self.assertFalse(second.get("verifyOnly"))
        owner = Engine(self.root / "another", agent("analysis"))
        self.addCleanup(owner.close)
        other = owner.submit(
            dict(
                root=str(self.project),
                route="cli",
                mode="analysis",
                change="add-prices",
                goal="Independent later task without the previous owner's lock",
            )
        )
        owner.drive(other)
        self.assertEqual(owner.store.get(other)["state"], "review")

    def test_stage_receipt_already_includes_the_pending_check(self):
        self.start()
        original = self.app.action

        def interrupt(t, action):
            if action["op"] == "finish":
                raise KeyboardInterrupt
            return original(t, action)

        with patch.object(self.app, "action", interrupt), self.assertRaises(KeyboardInterrupt):
            self.step()
        row = self.get()
        self.assertNotIn("packageIntent", row)
        self.assertEqual(row["pendingCheck"]["op"], "finish")
        self.assertEqual(planning.current(row)["packageAttempts"][-1]["phase"], "delivered")
        self.app.close()
        self.app = Engine(self.home, agent("analysis"))
        with patch("workbench.giga.cli_turn", side_effect=AssertionError) as call:
            row = self.step()
        self.assertFalse(call.called)
        self.assertEqual(row["state"], "review", row["reason"])
        self.assertEqual(row["result"], "int truncates the value")
        self.assertEqual(planning.public(row)["complete"], 0)
        self.confirm()
        self.assertEqual(planning.public(self.get())["complete"], 1)

    def test_unknown_first_request_stops_after_restart(self):
        self.start()
        with patch("workbench.giga.cli_turn", side_effect=OSError()) as call:
            row = self.step()
        self.assertEqual(call.call_count, 1)
        self.assertEqual(row["state"], "blocked")
        self.assertTrue(row["packageIntent"])
        self.app.close()
        self.app = Engine(self.home, agent("analysis"))
        with self.assertRaises(Block):
            self.app.control(self.key, "resume")
        self.assertEqual(
            planning.current(self.get())["packageAttempts"][-1]["phase"], "uncertain"
        )

    def notify(self, t, text, node=""):
        return conversation.enqueue(
            self.app,
            dict(
                id=self.key,
                text=text,
                node=node,
                revision=t["revision"],
                token=uuid.uuid4().hex,
            ),
        )

    def test_root_review_without_losing_question(self):
        self.app.argv = agent("ask")
        self.start()
        before = self.step()
        question = before["question"]
        self.assertIsNotNone(question, before["reason"])
        self.assertEqual(
            self.notify(before, "Keep all files read-only")["state"], "delivered"
        )
        stopped = self.get()
        self.assertEqual(stopped["question"]["id"], question["id"])
        self.assertEqual(stopped["parent"]["decisions"], ["Keep all files read-only"])
        self.assertNotIn("Keep all files read-only", stopped["decisions"])
        self.assertFalse(conversation.pending(self.app.store, stopped))
        with self.assertRaises(Block):
            self.app.control(
                self.key,
                "answer",
                [{"text": "no"}],
                stopped["revision"],
                question["id"],
            )
        stages.edit(self.app, self.op("approve"))
        t = self.get()
        self.assertFalse(t["plan"]["needsReview"])
        self.assertEqual(t["state"], "blocked")
        self.assertIn("Keep all files read-only", packets.select(t)["restrictions"])
        self.app.control(
            self.key, "answer", [{"text": "no"}], t["revision"], question["id"]
        )
        self.app.argv = agent("analysis")
        result = self.step()
        self.assertEqual(result["session"], before["session"])
        self.assertEqual(result["state"], "review", result["reason"])

    def test_root_message_interrupts_before_candidate_and_resumes_exact_session(self):
        from workbench import giga

        self.start()
        real = giga.cli_turn
        calls = []

        def intercept(*args, **kwargs):
            result = real(*args, **kwargs)
            if not calls:
                calls.append(self.notify(self.get(), "Read-only")["token"])
            return result

        with patch.object(giga, "cli_turn", intercept):
            t = self.step()
        self.assertEqual(t["state"], "paused", t["reason"])
        self.assertEqual(
            conversation.find(self.app.store, calls[0])["state"], "delivered"
        )
        self.assertFalse(t.get("delivery"))
        self.assertTrue(t["plan"]["needsReview"])
        stages.edit(self.app, self.op("approve"))
        resumed = self.step()
        self.assertEqual(resumed["session"], t["session"])
        self.assertEqual(resumed["state"], "review", resumed["reason"])
        self.notify(resumed, "Please clarify this stage", resumed["focus"])
        revised = self.step()
        self.assertEqual(revised["state"], "review", revised["reason"])
        self.assertNotIn("Please clarify this stage", revised["parent"]["decisions"])
        self.assertNotEqual(
            revised["proofs"][0]["snapshot"], resumed["proofs"][0]["snapshot"]
        )

    def test_replace_cancelled_stage_preserving_criteria(self):
        self.start()
        t = self.step()
        original = planning.current(t)
        stages.edit(self.app, self.op("cancel", node=original["id"]))
        recipe = dict(
            goal="New implementation", outcomes=[x["id"] for x in original["dod"]]
        )
        stages.edit(self.app, self.op("replace", node=original["id"], item=recipe))
        after = self.get()
        self.assertEqual(after["steps"], t["steps"])
        self.assertEqual(after["plan"]["retired"][0]["dialog"]["session"], t["session"])
        self.assertNotEqual(after["plan"]["items"][0]["id"], original["id"])
        self.assertEqual(planning.detail(after, original["id"])["state"], "cancelled")

    def rebind(self, t):
        book = scope.index(t)
        data = self.op(
            "bind",
            change=t["change"],
            rebind=True,
            previousVersion=t["scopeChoice"]["version"],
            scope=dict(
                version=book["version"],
                tasks=list(book["tasks"]),
                links={k: v["scenarios"] for k, v in book["tasks"].items()},
            ),
        )
        return data

    def test_rebind_scope_keeps_other_stage_and_retires_stale_candidate(self):
        self.start()
        self.step()
        self.confirm()
        t = self.step()
        first, second = t["plan"]["items"]
        spec = self.base / "specs" / "prices" / "spec.md"
        spec.write_text(
            spec.read_text("utf-8").replace(
                "region 2 displays 2", "region 2 displays two"
            ),
            "utf-8",
        )
        data = self.rebind(t)
        with self.assertRaises(Block):
            scope.bind(self.app, dict(data, previousVersion="old"))
        narrower = json.loads(json.dumps(data))
        narrower["scope"]["links"].pop(narrower["scope"]["tasks"].pop(0))
        with self.assertRaisesRegex(Block, "действующие"):
            scope.bind(self.app, narrower)
        self.assertEqual(scope.bind(self.app, data)["retired"], 1)
        updated = self.get()
        self.assertEqual(updated["state"], "paused")
        self.assertEqual(updated["steps"], t["steps"])
        self.assertEqual(updated["used_sessions"], t["used_sessions"])
        self.assertEqual(updated["plan"]["items"][0]["id"], first["id"])
        self.assertEqual(updated["plan"]["items"][0]["state"], "verified")
        self.assertEqual(updated["plan"]["retired"][0]["id"], second["id"])
        self.assertNotEqual(
            updated["scopeChoice"]["version"], t["scopeChoice"]["version"]
        )
        with self.assertRaises(Block):
            scope.bind(self.app, data)
        remaining = next(
            c["id"]
            for c in planning.obligations(updated, scope.index(updated)).values()
            if c["then"] == "region 2 displays two"
        )
        stages.edit(
            self.app,
            self.op(
                "add",
                item=dict(goal="Verify two", outcomes=[remaining], after=[first["id"]]),
            ),
        )
        stages.edit(self.app, self.op("approve"))
        resumed = self.step()
        self.assertEqual(resumed["state"], "review", resumed["reason"])
        self.assertNotIn(resumed["session"], [t["session"], first["dialog"]["session"]])
        self.confirm()
        integrated = self.step()
        self.assertEqual(integrated["plan"]["status"], "integrated")

    def test_rebind_preserves_unaffected_active_session_and_blocks_external_file(self):
        self.start()
        t = self.step()
        active = planning.current(t)
        spec = self.base / "specs" / "prices" / "spec.md"
        spec.write_text(
            spec.read_text("utf-8").replace(
                "region 2 displays 2", "region 2 displays two"
            ),
            "utf-8",
        )
        req = self.rebind(t)
        source = self.project / "fees.py"
        content = source.read_text("utf-8")
        source.write_text("changed outside", "utf-8")
        with self.assertRaisesRegex(Block, "извне"):
            scope.bind(self.app, req)
        source.write_text(content, "utf-8")
        self.assertEqual(scope.bind(self.app, req)["retired"], 1)
        stages.edit(self.app, self.op("approve"))
        same = self.step()
        self.assertEqual(same["focus"], active["id"])
        self.assertEqual(same["state"], "review", same["reason"])
        self.assertEqual(same["session"], t["session"])

    def test_direct_rebind_adopts_parent_files_and_resumes_child_after_review(self):
        from tests.test_interaction import peer
        from workbench.questions import project_version

        self.app.argv = peer("direct-stage")
        change = fixture(self.project, 2)
        self.key = self.app.submit(
            dict(
                root=str(self.project),
                route="auto",
                mode="agent",
                goal="Review the prices",
                change="add-prices",
            )
        )
        initial = self.step()
        self.assertEqual(initial["state"], "review", initial["reason"])
        cid = next(iter(planning.obligations(initial, scope.index(initial))))
        stages.edit(
            self.app,
            self.op("add", item=dict(goal="Price one", outcomes=[cid]), start=True),
        )
        before = self.step()
        self.assertEqual(before["state"], "review", before["reason"])
        self.assertTrue(before["parent"]["nativeVersion"])
        self.assertNotEqual(before["session"], initial["session"])
        spec = change / "specs" / "prices" / "spec.md"
        spec.write_text(
            spec.read_text("utf-8").replace(
                "region 2 displays 2", "region 2 displays two"
            ),
            "utf-8",
        )
        with self.assertRaisesRegex(Block, "изменился проект"):
            scope.bind(self.app, self.rebind(before))
        self.app.control(
            self.key,
            "refresh",
            revision=before["revision"],
            expected=before["generation"],
        )
        mid = self.get()
        self.assertEqual(mid["state"], "paused")
        self.assertEqual(mid["nativeVersion"], project_version(mid))
        self.assertEqual(mid["nativeVersion"], mid["parent"]["nativeVersion"])
        self.assertFalse(mid["proofs"])
        self.assertFalse(mid["parent"]["proofs"])
        self.assertEqual(scope.bind(self.app, self.rebind(mid))["retired"], 0)
        self.assertEqual(self.get()["session"], initial["session"])
        stages.edit(self.app, self.op("approve"))
        resumed = self.step()
        self.assertEqual(resumed["session"], before["session"])
        self.assertEqual(resumed["focus"], before["focus"])
        self.assertEqual(resumed["state"], "review", resumed["reason"])
        self.assertNotEqual(resumed["nativeVersion"], mid["nativeVersion"])
        self.assertEqual(resumed["nativeVersion"], project_version(resumed))

    def test_freeform_readiness_is_not_a_fact(self):
        change = fixture(self.project, 2)
        source = change / "tasks.md"
        source.write_text(
            source.read_text("utf-8").replace(
                "OpenSpec.current", "Approved by the owner"
            ),
            "utf-8",
        )
        self.key = self.app.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                goal="Observe",
                change="add-prices",
                split="auto",
            )
        )
        t = self.step()
        self.assertEqual(t["steps"], 0)
        self.assertFalse(t.get("session"))
        row = planning.public(t)["items"][0]
        self.assertEqual(row["readiness"], "prerequisite")
        with self.assertRaises(Block):
            stages.edit(
                self.app,
                self.op("readiness", node=row["id"], terms=[], note="approved"),
            )
        stages.edit(
            self.app,
            self.op(
                "readiness",
                node=row["id"],
                terms=list(row["unconfirmedInputs"]),
                note="Owner confirmed the price agreement",
            ),
        )
        stages.edit(self.app, self.op("approve"))
        self.assertEqual(self.get()["focus"], row["id"])

    def test_independent_condition_survives_single_session(self):
        change = fixture(self.project)
        source = change / "tasks.md"
        source.write_text(
            source.read_text("utf-8").replace(
                "Confirm observed", "Independent review of observed"
            ),
            "utf-8",
        )
        self.key = self.app.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                goal="Review",
                change="add-prices",
                split="manual",
            )
        )
        t = self.step()
        proof = t["proofs"][-1]
        cid = proof["conditions"][0]["id"]
        self.assertEqual(proof["conditions"][0]["method"], "independent")
        with self.assertRaises(Block):
            self.app.control(
                self.key, "accept", revision=t["revision"], expected=proof["snapshot"]
            )
        with self.assertRaises(Block):
            stages.edit(
                self.app,
                self.op(
                    "evidence",
                    condition=cid,
                    snapshot=proof["snapshot"],
                    note="ok",
                    reviewer="Agent",
                    reference="note",
                ),
            )
        stages.edit(
            self.app,
            self.op(
                "evidence",
                condition=cid,
                snapshot=proof["snapshot"],
                note="Round trip test",
                reviewer="Reviewer B",
                reference="local-review-12",
            ),
        )
        self.app.control(
            self.key, "accept", revision=t["revision"], expected=proof["snapshot"]
        )
        self.assertEqual(self.get()["state"], "done")

    def test_zero_exit_does_not_close_single_session(self):
        exe = Path(sys.executable).resolve()
        rule = dict(
            argv=[str(exe), "-I", "-c", "print('OK')"], sha256=digest(exe.read_bytes())
        )
        (self.home / "policy.json").write_text(
            json.dumps({"checks": {"acceptance": rule}})
        )
        t = self.start(1, "manual", check="acceptance")
        self.assertEqual(t["state"], "review", t["reason"])
        proof = t["proofs"][-1]
        self.assertEqual(proof["criteria"], {})
        with self.assertRaises(Block):
            self.app.control(
                self.key, "accept", revision=t["revision"], expected=proof["snapshot"]
            )

    def test_other_profile_waits_after_lost_effect_and_restart(self):
        self.start()
        with patch("workbench.giga.cli_turn", side_effect=OSError("interrupted")):
            t = self.step()
        self.assertTrue(t["packageIntent"])
        other = Engine(self.root / "another", agent("analysis"))
        self.addCleanup(other.close)
        key = other.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                goal="Check",
                change="add-prices",
            )
        )
        with self.assertRaisesRegex(Block, "Занята"):
            other.drive(key)
        self.app.close()
        with self.assertRaisesRegex(Block, "Занята"):
            other.drive(key)
        self.app = Engine(self.home, agent("analysis"))
        self.app.control(self.key, "cancel")
        with self.assertRaisesRegex(Block, "Занята"):
            other.drive(key)
        t = self.get()
        self.app.control(
            self.key,
            "reconcile",
            "Verified that no change occurred",
            t["revision"],
            t["generation"],
        )
        other.drive(key)
        self.assertEqual(other.store.get(key)["state"], "review")

    def test_fragment_preview_pin_and_withdraw(self):
        t = self.start(1)
        cid = next(iter(planning.obligations(t, scope.index(t))))
        excerpt = dict(path="fees.py", offset=4, required=True)
        from workbench import workspace

        selected = workspace.api(
            self.app, "material", dict(id=self.key, material=excerpt)
        )
        self.assertIn("price", selected["excerpt"])
        entry = dict(
            goal="Investigate rounding",
            outcomes=[cid],
            materials=[selected["material"]],
        )
        p = stages.edit(self.app, self.op("add", item=entry))
        key = p["items"][0]["id"]
        t = self.get()
        preview = packets.preview(self.app, t, planning.item(t, key))
        self.assertFalse(preview["transmitted"])
        self.assertEqual(preview["content"]["excerpts"][0]["data"], selected["excerpt"])
        stages.edit(self.app, self.op("pin", node=key, version=preview["version"]))
        with self.assertRaises(Block):
            stages.edit(self.app, self.op("unpin", node=key, version="old"))
        stages.edit(self.app, self.op("unpin", node=key, version=preview["version"]))
        stages.edit(self.app, self.op("pin", node=key, version=preview["version"]))
        stages.edit(self.app, self.op("approve"))
        t = self.step()
        self.assertEqual(t["state"], "review", t["reason"])
        row = planning.current(t)
        attempt = row["packageAttempts"][0]
        self.assertTrue(attempt["pinned"])
        self.assertEqual(attempt["packageVersion"], preview["version"])
        self.assertEqual(attempt["node"], key)
        self.assertNotIn("price(x)", str(row["packageAttempts"]))
        self.assertNotIn("excerpts", packets.select(t, "delegate"))
        conversation.enqueue(
            self.app,
            dict(
                id=self.key,
                node=key,
                revision=t["revision"],
                text="Keep obsolete instruction",
                token="withdraw-stage-1",
            ),
        )
        t = self.step()
        request = dict(
            id=self.key,
            node=key,
            index=0,
            decision=t["decisions"][0],
            reason="Disregard the previous instruction",
            generation=t["generation"],
            revision=t["revision"],
        )
        conversation.withdraw_decision(self.app, request)
        with self.assertRaises(Block):
            conversation.withdraw_decision(self.app, request)
        t = self.get()
        self.assertEqual(t["state"], "paused")
        self.assertFalse(t["proofs"])
        self.assertTrue(t["session"].startswith(attempt["session"]))
        self.assertFalse(packets.decisions(t))
        self.assertEqual(packets.withdrawals(t)[0]["replace"], request["reason"])
        self.assertTrue(t["decisions"])
        self.app.control(self.key, "resume")
        after = self.step()
        self.assertEqual(after["session"], t["session"])
        self.assertEqual(after["state"], "review", after["reason"])

    def test_selection_changed_between_preview_and_launch(self):
        t = self.start(1)
        cid = next(iter(planning.obligations(t, scope.index(t))))
        path = self.project / "extra.md"
        path.write_text("Expected example")
        spec = dict(path="extra.md", offset=0, required=False)
        descriptor, _ = planning.material(t, spec, [])
        patch_data = dict(
            goal="Reproducible example", outcomes=[cid], materials=[descriptor]
        )
        p = stages.edit(self.app, self.op("add", item=patch_data))
        key = p["items"][0]["id"]
        t = self.get()
        entry = planning.item(t, key)
        preview = packets.preview(self.app, t, entry)
        stages.edit(self.app, self.op("pin", node=key, version=preview["version"]))
        path.write_text("Different example")
        self.assertFalse(
            packets.preview(self.app, t, entry)["content"]["excerpts"][0]["included"]
        )
        with self.assertRaises(Block):
            planning.material(t, descriptor, [])
        stages.edit(self.app, self.op("approve"))
        with patch(
            "workbench.giga.cli_turn", side_effect=AssertionError("not allowed")
        ):
            t = self.step()
        self.assertEqual(t["state"], "blocked", t["reason"])
        self.assertIn("просмотра", t["reason"])
        self.assertFalse(t.get("packageIntent"))
        self.assertFalse(planning.current(t).get("packageAttempts"))
        entry["materials"][0]["required"] = True
        with self.assertRaises(Block):
            packets.preview(self.app, t, entry)

    def test_source_filter_and_explicit_version(self):
        t = self.start(1)
        path = self.project / "help.md"
        path.write_text("<thinking>private</thinking>")
        for source in (
            "help.md",
            "../profile/policy.json",
            "@note",
            ".env",
            ".git/config",
        ):
            with self.assertRaises(Block, msg=source):
                planning.material(t, dict(path=source, offset=0, required=False), [])
        path.write_text("Public information")
        descriptor, _ = planning.material(
            t, dict(path="help.md", offset=0, required=True), []
        )
        path.write_text("A different version")
        with self.assertRaises(Block):
            planning.material(t, descriptor, [])

    def test_large_spec_only_relevant_fragments(self):
        self.base = fixture(self.project)
        path = self.base / "specs" / "prices" / "spec.md"
        with path.open("a", encoding="utf-8") as file:
            file.write(
                "\n### Requirement: Other\nA client SHALL skip irrelevant input.\n\n"
                "#### Scenario: Outside\n- **WHEN** unrelated\n- **THEN** "
                + "unrelated "
                * 16000
            )
        book = scope.index(dict(change="add-prices", root=str(self.project)))
        key = next(iter(book["tasks"]))
        self.key = self.app.submit(
            dict(
                root=str(self.project),
                mode="analysis",
                route="cli",
                change="add-prices",
                scope=dict(tasks=[key], version=book["version"]),
                goal="Only region one",
            )
        )
        t = self.step()
        self.assertEqual(t["state"], "review", t["reason"])
        package = packets.select(t)
        self.assertEqual(len(package["scenarios"]), 1)
        self.assertIn("region 1", str(package))
        self.assertNotIn("unrelated", str(package))
        sid = next(reversed(book["scenarios"]))
        t["scopeChoice"]["links"][key].append(sid)
        with self.assertRaisesRegex(Block, "не помещаются"):
            packets.select(t)
