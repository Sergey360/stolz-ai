"""Independent role contracts. Synthetic projects, CLI peers and loopback HTTP."""

import json
import threading

from tests.api_endpoint import completion, endpoint
from tests.managed_peer import Peer
from tests.test_candidate_review import ReviewCase
from workbench import preferences, teams
from workbench.paths import Block
from workbench.server import details


def accept():
    return dict(decision="accept", findings=[])


def revise():
    return dict(decision="revise", findings=[dict(
        condition="C1", path="fees.py", line=2,
        problem="1.6 gives 1", expected="The value should be 2",
    )])


class TeamCase(ReviewCase):
    def setUp(self):
        super().setUp()
        self.peer()
        self.project = preferences.describe(self.home, self.src)
        self.srv = self.enterContext(endpoint())
        self.profile = self.app.api_steps.handle("api-save", dict(
            name="Model service", protocol="chat", model="example-model", auth="none",
            base=self.srv.base, roots=[str(self.src)], efforts=["high"],
        ))
        self.api = dict(connection="api", profile=self.profile["id"], profileRevision=1,
                        model=dict(id="example-model", effort="high"))
        self.giga = dict(connection="gigacode")
        self.request = dict(self.job, connectionId="gigacode", projectKey=self.project["key"],
                            settingsRevision=0, policyVersion=self.project["policy"])

    def save(self, *args, **kw):
        base = dict(name="Analysis", approved=True, roots=[str(self.src)],
                    roles=dict(primary=self.giga, reviewer=self.api))
        config = teams.get(self.app.store)
        if args:
            base["id"] = args[0]
        r = teams.handle(self.app, "team-save", dict(base, revision=config["revision"]) | kw)
        return next(v for v in r["items"] if v["id"] == r["saved"])

    def submit(self, team, **kw):
        ref = dict(id=team["id"], revision=team["revision"])
        self.key = self.app.submit(self.request | dict(team=ref) | kw)
        return self.key

    def drive(self, expected):
        self.app.drive(self.key)
        task = self.get()
        self.assertEqual(task["state"], expected, task["reason"])
        return task

    def test_api_review_repair_and_repeat_one_slot(self):
        t = self.save()
        self.submit(t)
        self.assertEqual(self.app.limits()[0], 1)
        candidate = self.drive("queued")
        self.assertFalse(self.srv.calls)
        self.srv.response = completion(json.dumps(revise()))
        first = self.drive("queued")
        self.assertEqual(first["reviewStep"]["state"], "returned")
        self.assertNotIn("PRIVATE", json.dumps(self.srv.calls))
        body = self.srv.calls[0][1]
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertNotIn("tools", body)
        self.assertNotIn(first["session"], json.dumps(body))
        self.assertIn("int(float(x))", str(body))
        self.save(t["id"], roles=dict(primary=self.giga))
        self.restart()
        amended = self.drive("queued")
        self.assertEqual(amended["session"], candidate["session"])
        self.assertNotEqual(amended["reviewStep"]["version"], first["reviewStep"]["version"])
        self.srv.response = completion(json.dumps(accept()))
        done = self.drive("review")
        self.assertEqual(done["reviewStep"]["state"], "accepted")
        self.assertEqual(done["appliedModels"]["reviewer"], dict(id="example-model"))
        self.assertEqual(done["reviewStep"]["round"], 2)
        self.assertIn("round(x)", str(self.srv.calls[1]))
        self.assertEqual(len(self.srv.calls), 2)
        public = details(self.app, self.key)
        self.assertEqual(public["reviewStep"]["recipient"]["connection"], "api")
        self.assertNotIn("grant", public["team"])
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 8)

    def test_cli_review_uses_separate_permissions_and_actual_model(self):
        peer = Peer()
        self.enterContext(peer.installed())
        report = self.app.providers.adapters["codex"].catalog()
        a = dict(connection="codex", model=dict(id="helper"), agentProfile=report["profile"])
        peer.actions = [revise(), accept()]
        self.peer("optional")
        t = self.save(roles=dict(primary=self.giga, reviewer=a))
        self.submit(t, change="")
        task = self.drive("queued")
        first = self.drive("queued")
        self.assertEqual(first["appliedModels"]["reviewer"]["id"], "helper")
        self.assertEqual(first["reviewStep"]["state"], "returned")
        self.assertNotIn("PRIVATE", str(peer.sent))
        self.assertNotIn(task["session"], str(peer.sent))
        self.assertTrue(all(c.closed.is_set() for c in peer.pipes))
        self.drive("queued")
        last = self.drive("review")
        self.assertEqual(task["session"], last["session"])
        self.assertEqual(len({s for s, _ in peer.sent}), 2)

    def test_api_planner_gets_only_goal(self):
        self.submit(self.save(roles=dict(primary=self.giga, planner=self.api)))
        self.srv.response = completion("Inspect the rounding")
        t = self.drive("queued")
        self.assertEqual(t["teamPlan"]["state"], "ready")
        self.assertNotIn("fees.py", str(self.srv.calls))
        self.assertNotIn(str(self.src), str(self.srv.calls))
        self.assertFalse(self.calls())
        self.drive("review")
        self.assertEqual(len(self.srv.calls), 1)

    def test_consultant_receives_question_without_owner_policy_or_history(self):
        peer = Peer()
        self.enterContext(peer.installed())
        report = self.app.providers.adapters["codex"].catalog()
        author = dict(connection="codex", model=dict(id="writer"), agentProfile=report["profile"])
        peer.actions = [dict(op="ask", text="What amount?"), dict(op="finish", text="Ready")]
        self.srv.response = completion(json.dumps(dict(answers=[dict(text="Two")], reason="The example.")))
        team = self.save(roles=dict(primary=author, delegate=self.api))
        self.submit(team, connectionId="codex", write=[], mode="analysis", change="")
        question = self.drive("queued")
        self.assertTrue(question["question"]["auto"])
        final = self.drive("done")
        self.assertIn("Two", final["decisions"][-1])
        self.assertEqual(question["session"], final["session"])
        self.assertIn("What amount?", str(self.srv.calls))
        self.assertNotIn("preferences", str(self.srv.calls))
        self.assertNotIn("fees.py", str(self.srv.calls))

    def test_invalid_budget_template_version_and_unapproved_project(self):
        with self.assertRaises(Block):
            self.save(approved=False)
        with self.assertRaises(Block):
            self.save(roles=dict(primary=self.api))
        with self.assertRaises(Block):
            self.save(roles=dict(primary=self.giga, planner=self.api | dict(budget=False)))
        with self.assertRaises(Block):
            self.save(roles=dict(primary=self.giga, planner=self.api | dict(model=dict(
                id="other", effort="high"))))
        t = self.save()
        self.save(t["id"])
        with self.assertRaises(Block):
            self.submit(t)
        self.assertFalse(self.srv.calls)
        self.assertFalse(self.calls())

    def test_revoke_before_and_during_send(self):
        t = self.save()
        self.submit(t)
        self.drive("queued")
        self.srv.delay = True
        self.srv.response = completion(json.dumps(accept()))
        worker = threading.Thread(target=self.app.drive, args=(self.key,))
        worker.start()
        self.assertTrue(self.srv.entered.wait(5))
        teams.handle(self.app, "team-drop", dict(id=t["id"], revision=1, confirmed=True))
        self.srv.release.set()
        worker.join(8)
        self.assertFalse(worker.is_alive())
        task = self.get()
        self.assertEqual(task["state"], "blocked")
        self.assertEqual(task["reviewStep"]["state"], "held")
        self.assertFalse(task["proofs"])
        self.assertNotIn("output", task["reviewStep"])
        self.assertEqual(len(self.srv.calls), 1)
        with self.assertRaises(Block):
            self.submit(t)

    def test_profile_changed_before_send(self):
        self.submit(self.save())
        self.drive("queued")
        self.app.api_steps.handle("api-drop", dict(profile=self.profile["id"], revision=1))
        t = self.drive("blocked")
        self.assertEqual(t["reviewStep"]["state"], "held")
        self.assertFalse(self.srv.calls)

    def test_no_model_substitution_or_silent_replay(self):
        self.submit(self.save())
        self.drive("queued")
        self.srv.response = dict(completion(json.dumps(accept())), model="different")
        self.assertEqual(self.drive("blocked")["reviewStep"]["state"], "held")
        self.restart()
        self.assertEqual(self.get()["state"], "blocked")
        self.assertEqual(len(self.srv.calls), 1)

    def test_reviewer_limit(self):
        self.submit(self.save(roles=dict(primary=self.giga, reviewer=self.api | dict(budget=1))))
        self.drive("queued")
        self.srv.response = completion(json.dumps(revise()))
        self.drive("queued")
        self.drive("queued")
        self.assertEqual(self.drive("blocked")["reviewStep"]["state"], "held")
        self.assertEqual(len(self.srv.calls), 1)

    def note_request(self, role=None):
        team = self.save(roles=dict(primary=self.giga, documentation=role or self.api))
        self.submit(team)
        t = self.drive("review")
        return dict(id=t["id"], node="", revision=t["revision"], generation=t["generation"],
                    instruction="Write short instructions", fragment="Only this example",
                    request="a" * 32, confirmed=True,
                    team=dict(id=team["id"], revision=team["revision"]))

    def test_isolated_document_idempotency_after_restart(self):
        data = self.note_request()
        author = self.get()
        self.srv.response = completion("Short document")
        with self.assertRaises(Block):
            teams.handle(self.app, "team-document", data | dict(confirmed=False))
        with self.assertRaises(Block):
            teams.handle(self.app, "team-document", data | dict(generation=-1))
        draft = teams.handle(self.app, "team-document", data)
        self.assertIn("Short document", draft["text"])
        self.assertNotIn(author["goal"], str(self.srv.calls))
        self.assertNotIn(author["session"], str(self.srv.calls))
        self.assertNotIn("fees.py", str(self.srv.calls))
        self.assertIn("Only this example", str(self.srv.calls))
        self.restart()
        with self.assertRaises(Block):
            teams.handle(self.app, "team-document", data)
        current = self.get()
        self.assertEqual(len(self.srv.calls), 1)
        self.assertEqual(current["teamNotes"], [draft])
        for key in ("state", "result", "proofs", "session"):
            self.assertEqual(current[key], author[key])

    def test_direct_auto_never_runs_a_team_or_creates_a_task(self):
        team = self.save()
        with self.assertRaisesRegex(Block, "диалог CLI"):
            self.submit(team, route="auto", mode="agent", trust=self.project["key"])
        self.assertFalse(self.app.store.all())
        self.assertFalse(self.calls())
        self.assertFalse(self.srv.calls)

    def test_sequential_with_two_slots_and_multiple_windows(self):
        from concurrent.futures import ThreadPoolExecutor

        self.app.configure(2)
        self.assertEqual(self.app.limits()[0], 2)
        data = self.note_request()
        current = self.get()
        self.srv.response = completion("Short document")
        self.srv.delay = True
        manual = dict(data, profile=self.profile["id"], profileRevision=1)
        api = self.app.api_steps
        first = api.handle("api-preview", manual)
        second = api.handle("api-preview", manual)
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(api.handle, "api-send", dict(step=first["step"], confirmed=True))
            try:
                self.assertTrue(self.srv.entered.wait(5))
                with self.assertRaises(Block):
                    teams.handle(self.app, "team-document", data)
                with self.assertRaises(Block):
                    api.handle("api-send", dict(step=second["step"], confirmed=True))
                with self.app.store.mutex:
                    self.assertIsNone(self.app._reserve(current))
            finally:
                self.srv.release.set()
            self.assertEqual(future.result(timeout=5)["state"], "complete")
            self.srv.entered.clear()
            self.srv.release.clear()
            future = pool.submit(teams.handle, self.app, "team-document", data)
            try:
                self.assertTrue(self.srv.entered.wait(5))
                with self.assertRaises(Block):
                    teams.handle(self.app, "team-document", data | dict(request="b" * 32))
                with self.assertRaises(Block):
                    api.handle("api-preview", manual)
                self.assertIn(current["id"], self.app.active)
                teams.handle(self.app, "team-drop", dict(id=data["team"]["id"], revision=1, confirmed=True))
            finally:
                self.srv.release.set()
            with self.assertRaises(Block):
                future.result(timeout=5)
        self.assertFalse(self.app.active)
        self.assertEqual(len(self.srv.calls), 2)
        self.assertNotIn("teamNotes", self.get())
        self.assertEqual(self.get()["roleAttempts"][-1]["state"], "unknown")

    def test_lost_planner_charge_can_be_checked_without_replay(self):
        api = self.app.api_steps.handle
        row = api("api-save", dict(profile=self.profile["id"], revision=1, name="Model service",
                                   protocol="chat", model="example-model", auth="none", base=self.srv.base,
                                   roots=[str(self.src)], efforts=["high"], billing=dict(group="roles", daily=1)))
        self.api.update(profileRevision=row["revision"])
        self.submit(self.save(roles=dict(primary=self.giga, planner=self.api)))
        self.srv.disappear = True
        task = self.drive("blocked")
        self.assertEqual(task["teamPlan"]["state"], "unknown")
        receipt, = api("api-profiles", {})["reviews"]
        self.assertEqual(receipt["kind"], "role")
        api("api-review-charge", dict(receipt=receipt["receipt"], reviewed=True))
        self.assertEqual(api("api-profiles", {})["profiles"][0]["balance"]["spent"], 1)
        self.assertEqual(self.get()["teamPlan"]["state"], "unknown")
        self.assertEqual(len(self.srv.calls), 1)

    def test_planner_unknown_is_not_replayed(self):
        self.submit(self.save(roles=dict(primary=self.giga, planner=self.api)))
        self.srv.response = dict(completion("A plan"), model="other")
        row = self.drive("blocked")
        self.assertEqual(row["teamPlan"]["state"], "unknown")
        self.restart()
        self.assertEqual(self.get()["state"], "blocked")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertFalse(self.calls())
