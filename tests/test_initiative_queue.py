"""INI03–05. Real store, scheduling and manual task actions. No remote services."""

import uuid

from tests.test_initiatives import Setup
from tests.test_initiative_plan import row
from workbench import initiative_evidence as evidence, initiative_queue as queue, removal, terminal_requests
from workbench.giga import wire
from workbench.paths import Block


def part(name, **changes):
    return row(name, executor="manual", **changes)


class QueueFixture(Setup):
    def group(self, *rows):
        group = self.make(*rows)
        tasks = self.approve(group)
        self.ident = group["id"]
        return tasks

    def send(self, operation, *, error=None, **data):
        g = self.current(dict(id=self.ident))
        values = dict(dict(rev=g["rev"], id=self.ident, confirmed=True), **data)
        response = self.app.initiatives.handle("initiative-" + operation, values)
        self.assertEqual(response.get("error"), error, (operation, response))
        return response

    def launch(self, node="", serial=True):
        preview = self.send("run-preview", node=node, serial=serial)
        return self.send("run", node=node, serial=serial, seal=preview["seal"])

    def finish(self, task, text="Ready"):
        self.app.drive(task, dict(op="finish", text=text))
        current = self.app.store.get(task)
        self.assertEqual(current["state"], "done", current["reason"])
        self.app.initiatives.advance()
        return current

    def accept(self, node, text="Summary", **kw):
        data = dict(node=node, summary=text, evidence="Review passed", **kw)
        preview = self.send("accept-preview", **data)
        return self.send("accept", seal=preview["seal"], **data)

    def transfer(self, node):
        preview = self.send("transfer-preview", node=node)
        self.send("transfer", node=node, seal=preview["seal"])
        return preview

    def status(self):
        return {r["id"]: r["status"] for r in self.send("get")["rows"]}


class Schedule(QueueFixture):
    def test_approval_is_idle_until_launch_and_restart_cannot_dispatch(self):
        first, second = self.group(row("one"), part("two", after=["one"]))
        self.app.shutdown_idle()
        self.assertTrue(self.app.shutdown.is_set())
        self.restart()
        self.app.initiatives.advance()
        self.assertEqual(self.send("get")["state"], "paused")
        for key in (first, second):
            task = self.app.store.get(key)
            self.assertEqual((task["state"], task["steps"], task["session"]), ("paused", 0, None))
            self.assertFalse(queue.may_reserve(self.app, task))
        self.launch()
        with self.assertRaises(Block):
            self.app.shutdown_idle()
        self.assertFalse(self.app.shutdown.is_set())

    def test_a_paused_command_or_an_unlinked_task_is_not_a_stored_plan(self):
        first, = self.group(part("a"))
        self.launch()
        self.app.control(first, "pause")
        self.send("pause")
        task = self.app.store.get(first)
        self.assertTrue(task["initiativePending"])
        self.assertEqual(task["state"], "paused")
        with self.assertRaises(Block):
            self.app.idle()
        self.app.control(first, "cancel")
        self.app.idle()
        self.group(part("b"))
        self.send("remove", seal=self.send("impact")["seal"])
        with self.assertRaises(Block):
            self.app.idle()

    def test_pending_input_and_authority_hold_block_an_unissued_root(self):
        key, = self.group(part("a"))
        task = self.app.store.get(key)
        for extra in (dict(turnUnknown=True), dict(nativePending={"id": "pending"}),
                      dict(pendingCheck="verify"), dict(session="agent"), dict(steps=1),
                      dict(lastRun=2), dict(generation=1), dict(revision=2)):
            with self.subTest(extra=extra):
                self.app.store.save(dict(task, **extra))
                with self.assertRaises(Block):
                    self.app.idle()
        self.app.store.save(task)
        self.app.idle()
        terminal_requests.deliver(self.app, task, "send", "", "Check the summary", None)
        with self.assertRaises(Block):
            self.app.idle()

    def test_busy_scenario_or_incoming_request_keeps_service_available(self):
        key, = self.group(part("a"))
        with self.app.admission(), self.assertRaises(Block):
            self.app.shutdown_idle()
        self.assertFalse(self.app.shutdown.is_set())
        run = uuid.uuid4().hex
        for state in ("ready", "author", "unknown", "sending", "waiting"):
            with self.subTest(state=state), self.db:
                self.db.execute("INSERT OR REPLACE INTO scenario_runs(id,task,state) VALUES (?,?,?)",
                                (run, key, state))
                with self.assertRaises(Block):
                    self.app.idle()
        self.db.execute("UPDATE scenario_runs SET state='done' WHERE id=?", (run,))
        self.app.idle()

    def test_strict_order_with_spare_slots_and_terminal(self):
        first, second = self.group(part("a"), part("b"))
        self.app.configure(2)
        self.launch()
        self.assertEqual(self.app.store.get(first)["state"], "manual")
        self.assertEqual(self.app.store.get(second)["state"], "paused")
        self.app.control(second, "resume")
        terminal_requests.deliver(self.app, self.app.store.get(second), "send", "", "queued input", None)
        with self.assertRaises(Block):
            self.app.drive(second, dict(op="finish", text="Too soon"))
        with self.assertRaises(Block):
            queue.auxiliary(self.app, self.app.store.get(second))
        self.finish(first)
        self.assertEqual(self.send("get")["cursor"], "b")
        self.finish(second)
        self.assertFalse(self.app.store.features())
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.send("get")["count"], 0)

    def test_pause_unknown_and_restart_never_authorize_another_root(self):
        first, second = self.group(part("a"), part("b"))
        self.launch()
        self.send("pause")
        with self.assertRaises(Block):
            self.app.drive(first, dict(op="finish", text="paused"))
        self.launch()
        self.restart()
        self.assertEqual(self.send("get")["reason"], "restart")
        with self.assertRaises(Block):
            self.app.drive(first, dict(op="finish", text="after reboot"))
        task = self.app.store.get(first)
        task.update(state="blocked", turnUnknown=True)
        self.app.store.save(task)
        self.send("run-preview", node="b", error="unknown")
        self.assertEqual(self.app.store.get(second)["steps"], 0)
        self.assertFalse(self.app.active)

    def test_state_change_while_waiting_and_during_another_step(self):
        first, second = self.group(part("a"), part("b"))
        self.launch()
        (self.root / "file.md").write_text("outside")
        with self.assertRaises(Block):
            self.app.drive(first, dict(op="finish", text="wrong state"))
        self.assertEqual(self.send("get")["reason"], "folder")
        self.launch()
        self.app.drive(first, dict(op="finish", text="OK"))
        (self.root / "late.txt").write_text("outside")
        self.app.initiatives.advance()
        self.assertEqual(self.send("get")["reason"], "folder")
        self.assertEqual(self.app.store.get(second)["steps"], 0)

    def test_missing_dependency_requires_revised_plan_and_does_not_drop_tasks(self):
        first, second = self.group(part("a"), part("b", after=["a"]))
        prompt = self.send("impact", node="a")
        self.assertEqual(prompt["affected"], ["Part b"])
        before = self.app.store.get(first)
        self.send("remove", node="a", seal=prompt["seal"])
        self.assertEqual(before, self.app.store.get(first))
        self.send("run-preview", node="b", error="dependency")
        self.assertEqual(self.status()["b"], "dependency")
        prompt = self.send("impact")
        self.send("remove", seal=prompt["seal"])
        self.assertIsNone(self.app.initiatives.summary(second))
        self.assertEqual(len(self.app.store.all()), 2)
        missing = self.app.initiatives.handle("initiative-get", dict(id=self.ident))
        self.assertEqual(missing["error"], "missing")

    def test_task_removal_explains_impact_and_keeps_orphaned_criterion(self):
        first, second = self.group(part("a"), part("b", after=["a"]))
        removal_data = dict(id=first)
        info = removal.preview(self.app, removal_data)
        self.assertEqual(info["initiative"]["consumers"], ["Part b"])
        removal.confirm(self.app, dict(removal_data, token=info["token"], history="delete"))
        self.assertEqual(self.status(), dict(a="removed", b="dependency"))
        self.assertEqual(self.app.store.get(second)["state"], "paused")
        self.send("final-preview", error="unaccepted")

    def test_unlink_retains_lease_through_unknown_effects(self):
        first, _ = self.group(part("a"), part("b"))
        self.launch()
        self.app.active[first] = 1
        prompt = self.send("impact", node="a")
        self.send("remove", node="a", seal=prompt["seal"])
        self.assertTrue(self.app.initiatives.summary(first))
        self.app.active.pop(first)
        task = self.app.store.get(first)
        task.update(state="blocked", turnUnknown=True)
        self.app.store.save(task)
        self.app.initiatives.advance()
        self.assertTrue(self.app.initiatives.summary(first))
        self.send("run-preview", error="busy")
        task.pop("turnUnknown")
        self.app.store.save(task)
        self.app.initiatives.advance()
        self.assertIsNone(self.app.initiatives.summary(first))
        self.assertEqual(self.send("get")["state"], "paused")

    def test_detach_waiting_dispatcher_never_starts_an_orphan(self):
        first, second = self.group(row("a"), row("b"))
        self.launch()
        self.assertEqual(self.app.store.get(first)["state"], "queued")
        prompt = self.send("impact", node="a")
        saved = self.send("remove", node="a", seal=prompt["seal"])
        self.assertEqual(saved["state"], "paused")
        self.assertIsNone(self.app.initiatives.summary(first))
        self.assertEqual(self.app.store.get(first)["state"], "paused")
        self.assertFalse(self.app.store.all("queued"))
        self.launch()
        prompt = self.send("impact")
        self.send("remove", seal=prompt["seal"])
        self.assertIsNone(self.app.initiatives.summary(second))
        self.assertEqual(self.app.store.get(second)["state"], "paused")
        self.assertFalse(self.app.store.all("queued"))

    def test_new_parents_do_not_hide_an_unrelated_change(self):
        group = dict(root=str(self.root))
        paths = ["src/lib/new.py"]
        parents = evidence.missing_parents(group, paths)
        baseline = evidence.workspace(group, paths)
        (self.root / "src/lib").mkdir(parents=True)
        (self.root / paths[0]).write_text("ok")
        self.assertEqual(baseline, evidence.workspace(group, paths, parents))
        (self.root / "src/lib/other.py").write_text("review")
        self.assertNotEqual(baseline, evidence.workspace(group, paths, parents))

    def test_unrelated_task_outside_group_still_works(self):
        self.group(part("a"), part("b"))
        ordinary = self.single()
        self.finish(ordinary)
        self.assertEqual(self.app.store.get(ordinary)["result"], "Ready")


class Evidence(QueueFixture):
    def test_dependency_explicit_recipient_revocation_and_version_change(self):
        source = self.root / "contract.json"
        source.write_text('{"message":"v1"}')
        first, second, third = self.group(part("a"), part("b", after=["a"]), part("c"))
        self.launch()
        self.finish(first, "Internal thoughts must not be shared")
        self.finish(third)
        self.accept("c")
        self.send("run-preview", node="b", error="dependency")
        self.accept("a", "Release text", files=["contract.json"], share=["contract.json"])
        self.send("run-preview", node="b", error="permission")
        preview = self.transfer("b")
        packet = preview["payload"]
        self.assertIn("Release text", str(packet))
        self.assertIn("v1", str(packet))
        self.assertNotIn("Internal thoughts", str(packet))
        self.launch()
        self.send("revoke", node="b")
        with self.assertRaises(Block):
            self.app.drive(second, dict(op="finish", text="unauthorized"))
        self.transfer("b")
        self.launch()
        self.finish(second)
        self.accept("b")
        self.assertEqual(self.send("get")["count"], 3)
        source.write_text('{"message":"v2"}')
        self.assertEqual(self.status(), dict(a="file", b="dependency", c="accepted"))
        self.accept("a", "New release text", files=["contract.json"], share=["contract.json"])
        self.assertEqual(self.status(), dict(a="accepted", b="inputs", c="accepted"))
        self.send("accept-preview", node="b", evidence="old evidence", summary="old", error="inputs")
        versions = self.send("get")["rows"][0]["versions"]
        old = self.send("output", ref=versions[-1]["ref"])
        self.assertEqual(old["content"]["summary"], "Release text")
        self.assertEqual(len(versions), 2)

    def test_focused_task_checks_each_delivery_including_revocation(self):
        source, target = self.group(part("a"), part("b", after=["a"]))
        self.launch()
        self.finish(source)
        self.accept("a", "Explicit excerpt")
        packet = self.transfer("b")["payload"]
        self.launch()
        task = self.app.store.get(target)
        self.app.active[target] = 1
        self.addCleanup(self.app.active.pop, target)
        task["focus"] = uuid.uuid4().hex
        self.assertEqual(queue.material(self.app, task), packet)
        with self.assertRaisesRegex(Block, "stale"):
            queue.material(self.app, task, "Missing packet")
        self.send("revoke", node="b")
        with self.assertRaisesRegex(Block, "permission"):
            queue.material(self.app, task, wire(packet))

    def test_compatibility_is_not_implied_by_completion(self):
        file = self.root / "info.txt"
        file.write_text("before")
        a, b = self.group(part("api"), part("client"))
        self.launch()
        self.finish(a)
        self.finish(b)
        self.accept("api", files=["info.txt"])
        self.send("final-preview", error="unaccepted")
        self.accept("client")
        self.assertEqual(self.send("get")["verdict"], "open")
        for ok, outcome in ((False, "failed"), (True, "passed")):
            preview = self.send("final-preview")
            result = self.send("final", seal=preview["seal"], decisions=[
                dict(ok=ok, note="Together" if ok else "Incompatible client")
            ])
            self.assertEqual(result["verdict"], outcome)
        file.write_text("changed")
        self.assertEqual(self.send("get")["verdict"], "changed")
        self.assertEqual(self.status(), dict(api="file", client="accepted"))

    def test_revised_criterion_invalidates_only_its_root(self):
        a, b = self.group(part("api"), part("docs"))
        self.launch()
        self.finish(a)
        self.finish(b)
        self.accept("api")
        self.accept("docs")
        draft = self.send("get")["plan"]
        draft["items"][0]["verify"] = "One extra requirement"
        self.send("save", plan=draft)
        seal = self.send("preview")["seal"]
        self.send("approve", seal=seal, token=uuid.uuid4().hex)
        self.assertEqual(self.status(), dict(api="evidence", docs="accepted"))
        self.assertEqual(self.send("history", version=1)["plan"]["items"][0]["verify"], "Meets contract")
        self.assertEqual(len(self.app.store.all()), 2)
