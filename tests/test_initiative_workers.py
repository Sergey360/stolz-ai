"""Integration checks with a real local dispatcher, a fake CLI and a loopback model."""

import json
import os
import unittest
import time
import uuid
from unittest.mock import patch

from tests.api_endpoint import completion, endpoint
from tests.managed_peer import Peer
from tests.test_initiative_plan import row
from tests.test_initiative_queue import QueueFixture, part
from tests.test_runtime import agent
from tests.test_scenarios import step
from workbench import scenarios, teams
from workbench.runner import Block, LostReply


class Workers(QueueFixture):
    def team(self, primary, planner=None):
        data = dict(name="Editorial", approved=True, roots=[str(self.root)],
                    roles=dict(primary=primary), revision=teams.get(self.app.store)["revision"])
        if planner:
            data["roles"]["planner"] = planner
        saved = teams.handle(self.app, "team-save", data)
        return "team/" + saved["saved"]

    def test_isolated_planner_api_no_project_or_other_dialog_in_request(self):
        srv = self.enterContext(endpoint())
        profile = self.app.api_steps.handle("api-save", dict(
            name="Model service", protocol="chat", model="example-model", auth="none",
            base=srv.base, roots=[str(self.root)]))
        executor = self.team(dict(connection="gigacode"), dict(connection="api", profile=profile["id"],
                                                               profileRevision=profile["revision"]))
        suggestion = dict(title="Site", outcome="Page", why="Own readers", verify="Live", ready="Source", after=[])
        srv.response = completion(json.dumps(dict(items=[suggestion], checks=["Published"])))
        self.single(goal="DO NOT GIVE THE PLANNER MY HISTORY")
        group = self.make(row("local", sources="PRIVATE REFERENCE"))
        self.ident = group["id"]
        preview = self.send("planner-preview", executor=executor)
        self.assertNotIn(str(self.root), preview["prompt"])
        self.assertNotIn("PRIVATE REFERENCE", preview["prompt"])
        self.assertFalse(srv.calls)
        args = dict(executor=executor, seal=preview["seal"])
        reply = self.send("planner-ask", **args)
        self.assertEqual(len(srv.calls), 1)
        self.assertIn(preview["prompt"], str(srv.calls[0][1]["messages"][-1]["content"]))
        self.assertNotIn("MY HISTORY", str(srv.calls))
        self.assertIsNone(reply["planner"], reply)
        self.assertEqual(len(reply["draft"]["items"]), 2)
        self.assertEqual(len(self.app.store.all()), 1)
        self.send("planner-ask", rev=group["rev"], error="stale", **args)
        self.assertEqual(len(srv.calls), 1)

    def test_lost_planner_response_no_retry_no_author_or_permissions(self):
        self.ident = self.make()["id"]
        card = self.send("planner-preview", executor="default")

        def lost(role, prompt, check, timeout, claim):
            check()
            claim("isolated-session")
            raise LostReply("interrupted")

        with patch.object(self.app.providers.adapters["gigacode"], "evaluate", side_effect=lost) as call:
            saved = self.send("planner-ask", executor="default", seal=card["seal"])
            self.assertEqual(call.call_count, 1)
            self.assertEqual(saved["planner"]["state"], "unknown")
        self.restart()
        self.send("planner-preview", executor="default", error="unknown")
        with self.assertRaises(Block):
            self.app.idle()
        self.send("planner-clear")
        self.app.idle()
        self.assertFalse(self.app.store.all())

    def test_cli_sessions_do_not_overlap_on_two_slot_dispatcher(self):
        (self.root / "fees.py").write_text("def price(x): return int(x)")
        keys = self.group(row("one"), row("two"))
        self.app.configure(2)
        self.launch()
        observed = []
        execute = self.app._execute

        def observe(task, locks, manual=None):
            observed.append(tuple(self.app.active))
            return execute(task, locks, manual)

        with patch.object(self.app, "_execute", side_effect=observe):
            self.app.start()
            deadline = time.monotonic() + 18
            while self.send("get")["state"] == "running" and time.monotonic() < deadline:
                if self.app.fault:
                    break
                time.sleep(0.03)
        self.assertFalse(self.app.fault)
        self.assertEqual(self.send("get")["state"], "paused")
        tasks = [self.app.store.get(k) for k in keys]
        self.assertTrue(all(t["state"] == "done" for t in tasks), [t["reason"] for t in tasks])
        self.assertEqual(observed, [(k,) for k in keys])
        self.assertTrue(all(t["session"] for t in tasks))
        self.assertNotEqual(tasks[0]["session"], tasks[1]["session"])
        self.assertFalse(self.app.store.features())

    def test_explicit_stop_suspends_both_initiative_and_queued_work(self):
        from tests.test_service_control import stop

        (self.root / "fees.py").write_text("def price(x): return int(x)")
        keys = self.group(row("one"), row("two"))
        self.launch()
        card = stop(self.app)
        self.assertEqual(card["counts"]["initiatives"], 1)
        self.restart()
        self.assertEqual(self.send("get")["state"], "paused")
        self.assertEqual([self.app.store.get(k)["state"] for k in keys], ["paused", "paused"])
        self.assertFalse(self.app.active)

    def test_exact_delivery_to_another_provider(self):
        peer = Peer()
        self.enterContext(peer.installed())
        profile = self.app.providers.adapters["codex"].catalog()["profile"]
        executor = self.team(dict(connection="codex", model=dict(id="writer"), agentProfile=profile))
        peer.actions = [dict(op="finish", text="Done")]
        producer, receiver = self.group(part("a"), row("b", executor=executor, after=["a"]))
        self.launch()
        self.finish(producer, "Private details")
        self.accept("a", "One approved excerpt")
        preview = self.transfer("b")
        self.assertEqual(preview["recipient"]["name"], "Codex CLI")
        self.launch()
        self.assertFalse(peer.sent)
        self.app.drive(receiver)
        task = self.app.store.get(receiver)
        self.assertEqual(task["state"], "done", task["reason"])
        self.assertEqual(len(peer.sent), 1)
        self.assertIn("One approved excerpt", peer.sent[0][1])
        self.assertNotIn("Private details", peer.sent[0][1])

    def test_pipeline_can_return_a_selected_result_to_a_waiting_member(self):
        (self.root / "fees.py").write_text("def price(x): return int(x)")
        source, other = self.group(row("a"), row("b"))
        self.launch("a", serial=False)
        self.app.drive(source)
        self.app.initiatives.advance()
        original = self.app.store.get(source)
        self.assertEqual(original["state"], "done")
        model = self.enterContext(endpoint())
        profile = self.app.api_steps.handle("api-save", dict(
            name="Sample", protocol="chat", model="example-model", auth="none",
            base=model.base, roots=[str(self.root)]))
        client = dict(connection="api", profile=profile["id"], profileRevision=profile["revision"],
                      model=dict(id="example-model"))
        card = dict(plan=dict(format=1, name="Plan", inputs=[dict(id="p", name="Brief")],
                              steps=[step("a", "api", "p"), step("b", "author", "a")]),
                    values={"p": "Selected sample"}, limit=6,
                    bindings=dict(name="Team", members={"a": client}),
                    target=dict(id=source, node="", generation=original["generation"], revision=original["revision"]))
        preview = scenarios.handle(self.app, "studio-preview", card)
        self.assertFalse(preview["issues"])
        request = uuid.uuid4().hex
        scenarios.handle(self.app, "studio-start", dict(card, confirmed=True, request=request, seal=preview["seal"]))

        def advance():
            threads = []
            with self.app.store.mutex:
                scenarios.dispatch(self.app, threads)
            for thread in threads:
                thread.join(10)
                self.assertFalse(thread.is_alive())
            return scenarios.handle(self.app, "studio-run", dict(id=request))

        self.assertEqual(advance()["state"], "ready")
        self.assertEqual(advance()["state"], "author")
        self.send("run-preview", node="b", error="unknown")
        self.launch("a", serial=False)
        self.app.drive(source)
        self.app.initiatives.advance()
        self.assertEqual(advance()["state"], "approval")
        self.app.initiatives.advance()
        self.assertEqual(self.app.store.get(source)["session"], original["session"])
        self.assertEqual(self.app.store.get(other)["state"], "paused")
        self.assertEqual(len(model.calls), 1)

    @unittest.skipUnless(os.environ.get("STOLZ_FFMPEG"), "optional local decoder")
    def test_video_order_keeps_an_initiative_root_after_freeing_the_physical_slot(self):
        from tests.media_fixture import clip
        from workbench import studio_actions as ops, studio_remote

        self.enterContext(patch("workbench.resources.DIRECTORY", self.base / "leases"))
        self.enterContext(patch.object(studio_remote, "INTERVAL", 0))
        (self.root / "fees.py").write_text("def price(x): return int(x)")
        source, other = self.group(row("a"), row("b"))
        self.launch("a", serial=False)
        self.app.drive(source)
        self.app.initiatives.advance()
        original = self.app.store.get(source)
        model = self.enterContext(endpoint())
        profile = self.app.api_steps.handle("api-save", dict(
            name="Video", protocol="chat", model="test-movie", auth="none", actions=[ops.MOVIE],
            base=model.base, roots=[str(self.root)]))
        with self.db:
            ops.confirm(self.db, profile, ops.MOVIE, self.app.api_steps.profiles.generation(profile))
        member = dict(connection="api", profile=profile["id"], profileRevision=profile["revision"],
                      model=dict(id="test-movie"))
        card = dict(plan=dict(format=1, name="Video", inputs=[dict(id="p", name="Brief")],
                              steps=[step("a", "api", "p", type="video", operation=ops.MOVIE)]),
                    values={"p": "Blue"}, limit=1, bindings=dict(name="Team", members={"a": member}),
                    target=dict(id=source, node="", generation=original["generation"], revision=original["revision"]))
        preview = scenarios.handle(self.app, "studio-preview", card)
        self.assertFalse(preview["issues"])
        request = uuid.uuid4().hex
        scenarios.handle(self.app, "studio-start", dict(card, confirmed=True, request=request, seal=preview["seal"]))

        def advance(expected):
            threads = []
            with self.app.store.mutex:
                scenarios.dispatch(self.app, threads)
            for thread in threads:
                thread.join(10)
                self.assertFalse(thread.is_alive())
            state = scenarios.handle(self.app, "studio-run", dict(id=request))
            self.assertEqual(state["state"], expected, state["reason"])

        model.response = dict(model="test-movie", id="video1", status="queued")
        advance("remote")
        self.assertFalse(self.app.active)
        self.send("run-preview", node="b", error="unknown")
        self.assertEqual(self.app.store.get(other)["state"], "paused")
        self.assertEqual(self.app.store.get(source)["session"], original["session"])
        model.response["status"] = "completed"
        advance("remote")
        model.mime, model.response = "video/mp4", clip()
        advance("done")
        self.send("run-preview", node="b")
        self.assertNotIn("studioReservation", self.app.store.get(source))
        self.assertEqual(len(model.calls), 3)

    def missing_api_reply(self, source):
        model = self.enterContext(endpoint())
        model.disappear = True
        api = self.app.api_steps.handle
        profile = api("api-save", dict(name="Test", protocol="chat", auth="none", model="example-model",
                                       base=model.base, roots=[str(self.root)], billing=dict(group="day", daily=1)))
        task = self.app.store.get(source)
        token = api("api-preview", dict(id=source, revision=task["revision"], generation=task["generation"],
                                        node="", profile=profile["id"], profileRevision=profile["revision"],
                                        instruction="Check", fragment="A short sample"))["step"]
        self.assertEqual(api("api-send", dict(step=token, confirmed=True))["state"], "unknown")
        return api, token, model

    def test_lost_reply_prevents_shutdown_before_first_author_dispatch(self):
        source, = self.group(part("a"))
        _, _, model = self.missing_api_reply(source)
        with self.assertRaises(Block):
            self.app.shutdown_idle()
        card = self.send("calls-preview", node="a")
        self.send("calls-resolve", node="a", reviewed=True, seal=card["seal"])
        self.app.idle()
        self.assertEqual(len(model.calls), 1)

    def test_owner_checks_unknown_api_receipt_without_resending_it(self):
        source, target = self.group(part("a"), part("b"))
        self.launch("a", serial=False)
        self.finish(source)
        api, token, model = self.missing_api_reply(source)
        self.send("run-preview", node="b", error="unknown")
        card = self.send("calls-preview", node="a")
        self.assertEqual([x["id"] for x in card["calls"]], ["api/" + token])
        self.assertNotIn("A short sample", str(card))
        self.send("calls-resolve", node="a", reviewed=True, seal="old", error="stale")
        self.assertEqual(api("api-profiles", {})["reviews"][0]["kind"], "step")
        self.send("calls-resolve", node="a", reviewed=True, seal=card["seal"])
        self.assertFalse(api("api-profiles", {})["reviews"])
        self.assertEqual(api("api-profiles", {})["profiles"][0]["balance"]["spent"], 1)
        self.restart()
        self.assertEqual(self.app.api_steps.handle("api-step", dict(step=token))["state"], "unknown")
        self.assertEqual(self.send("get")["count"], 0)
        self.launch("b")
        self.finish(target)
        self.assertEqual(len(model.calls), 1)

    def test_document_can_be_passed_by_relative_path_in_the_same_project(self):
        self.app.argv = agent("normal")
        (self.root / "docs").mkdir()
        note = "docs/brief.md"
        source, other, _ = self.group(row("a", mode="document", note=note), part("b"),
                                      part("c", after=["a"]))
        self.launch()
        self.app.drive(source)
        self.app.initiatives.advance()
        saved = self.app.store.get(source)
        self.assertEqual(saved["state"], "done", saved["reason"])
        self.assertEqual(self.send("get")["cursor"], "b")
        self.finish(other)
        self.assertIn(note, self.send("result", node="a")["files"])
        self.accept("a", files=[note], share=[note])
        data = self.transfer("c")["payload"]["materials"][0]
        self.assertIn("Итог", data["content"]["files"][note])

    def test_different_model_invalidates_consent_even_when_the_files_have_not_changed(self):
        first, receiver = self.group(part("a"), row("b", after=["a"]))
        self.launch()
        self.finish(first)
        self.accept("a")
        prior = self.transfer("b")
        task = self.app.store.get(receiver)
        task["models"]["primary"] = {"id": "second-model"}
        self.app.store.save(task)
        self.send("run-preview", node="b", error="permission")
        self.send("transfer", node="b", seal=prior["seal"], error="stale")
        updated = self.transfer("b")
        self.assertEqual(updated["recipient"]["model"], {"id": "second-model"})
        self.assertEqual(self.send("run-preview", node="b")["task"], receiver)
        self.assertFalse(self.app.active)

    def test_changed_files_block_delivery_after_the_preview(self):
        source = self.root / "price.md"
        source.write_text("agreed")
        first, _ = self.group(part("a"), part("b", after=["a"]))
        self.launch()
        self.finish(first)
        self.accept("a", files=["price.md"], share=["price.md"])
        card = self.send("transfer-preview", node="b")
        source.write_text("replacement")
        self.send("transfer", node="b", seal=card["seal"], error="dependency")
