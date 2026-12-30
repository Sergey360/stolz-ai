"""SH01–SH10. Synthetic files and unrelated profiles, no remote access or real projects."""

import json
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from tests.api_endpoint import completion
from tests.test_scenarios import Flow, step
from workbench import blueprints, scenarios, studio_actions as ops, studio_sharing as sharing
from workbench import studio_template as template
from workbench.engine import Engine
from workbench.paths import Block
from workbench.store import schema_level


def ref(row):
    return dict(id=row["id"], revision=row["revision"])


def document(**changes):
    return dict(kind="stolz.pipeline", format=1, revision=1, inputs=[dict(id="p1", type="text")], steps=[
        dict(id="s1", operation=ops.TEXT, needs=["p1"], type="text", next="ask"),
        dict(id="s2", operation=template.MANUAL, needs=["s1"], type="evidence", next="ask")]) | changes


def first(**changes):
    doc = document()
    doc["steps"][0].update(changes)
    return doc


def call(app, name, **data):
    return scenarios.handle(app, "studio-" + name, data)


def send(app, saved, **selection):
    params = dict(ref=ref(saved), selection=selection)
    view = call(app, "share-preview", **params)
    return call(app, "share-file", **params, intent=view["intent"], confirmed=True)["text"]


def receive(app, text, **kw):
    view = call(app, "share-open", text=text, **kw)
    return call(app, "share-save", intent=view["intent"], confirmed=True)


def payload(saved, **kwargs):
    plan = saved["value"]
    return dict(plan=plan, planRef=ref(saved), bindings=dict(name="Own", members={}),
                values={item["id"]: "local value" for item in plan["inputs"]}) | kwargs


def request(app, body):
    proof = call(app, "preview", **body)
    if proof["issues"]:
        raise AssertionError(proof["issues"])
    return dict(body, reviewed=proof["review"], request=uuid.uuid4().hex, confirmed=True, seal=proof["seal"])


def run(app, req):
    return call(app, "start", **req)


class Offline(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.a = Engine(self.home / "a", api_variables={})
        self.b = Engine(self.home / "b", api_variables={})
        self.addCleanup(lambda: self.a.close())
        self.addCleanup(lambda: self.b.close())
        self.policy = self.b.home / "policy.json"

    def restart(self):
        self.b.close()
        self.b = Engine(self.home / "b", api_variables={})

    def test_sh01_and_sh04_only_active_edges_and_opt_in_fields(self):
        plan = dict(format=1, name="Private title", inputs=[
            dict(id="unused", name="Ignore"), dict(id="inbox", name="Client's notes")], steps=[
            step("off", "manual", "unused", instruction="Never shown", enabled=False),
            step("dispatch", "api", "inbox", accept="Report"),
            step("finish", "author", "dispatch", skills=["internal reviewer"])])
        saved = call(self.a, "save", kind="plan", value=plan)
        raw = send(self.a, saved)
        expected = document()
        expected["steps"][1].update(type="text", operation=template.AUTHOR, skill=True)
        self.assertEqual(json.loads(raw), expected)
        visible = call(self.a, "share-fields", ref=ref(saved))
        self.assertEqual([r["id"] for r in visible["rows"]], ["p1", "s1", "s2"])
        self.assertNotIn("internal reviewer", str(visible))
        chosen = dict(p1=dict(name="Source"), s1=dict(instruction="Summarize", params=1, next="auto"),
                      s2=dict(accept="Two paragraphs"))
        out = send(self.a, saved, fields=chosen, revision=3, card={"title": "Short", "author": "Contributor"})
        doc = json.loads(out)
        self.assertEqual(doc["inputs"][1], dict(id="p2", type="text"))
        self.assertEqual(doc["steps"][0]["needs"], ["p1", "p2"])
        self.assertNotIn("accept", doc["steps"][0])
        copy = receive(self.b, out, language="en")
        self.assertEqual(copy["value"]["name"], "Short")
        self.assertEqual(copy["value"]["steps"][0]["next"], "ask")
        self.assertFalse(copy["value"]["steps"][1]["skills"])
        self.assertEqual(copy["value"]["steps"][1]["accept"], "Two paragraphs")
        self.assertTrue(set(x["id"] for x in plan["steps"] + plan["inputs"]).isdisjoint(
            x["id"] for x in copy["value"]["steps"] + copy["value"]["inputs"]))
        self.assertEqual(call(self.a, "open", **ref(saved)), saved)
        plan["steps"][1]["needs"] = ["off"]
        broken = call(self.a, "save", kind="plan", value=plan, **ref(saved))
        with self.assertRaisesRegex(Block, "s1"):
            send(self.a, broken)

    def test_sh02_closed_schema_unicode_bounds_and_topology(self):
        doc = document()
        raw = json.dumps(doc)
        bad = [
            raw.replace('"format":', '"format": 1, "format":'), '\ufeff' + raw, 123, "[" * 13 + "]" * 13,
            "1" * 5000, '{"steps":NaN}', "[" + "1," * 8400 + "1]", "я" * 131073,
            raw.replace('"p1"', '"constructor"'), raw.replace('"s2"', '"s1"'),
            raw.replace('"p1"', '"p1", "extra":32', 1), '{"format":1e9999}', raw.replace("text", "\\udfff"),
        ]
        for value in (document(revision=True), document(format=True), document(format=2),
                      document(kind="feature"), document(url="private"), document(steps=[]),
                      document(inputs=[dict(id="p1", type="text", value="payload")]),
                      document(card={"title": "Test", "model": "chosen"}),
                      document(card={"changes": "a\u2066b"}), document(card={"author": "a\nb"}),
                      first(instruction="a\u0001b"), first(accept="a\u200bb"), first(instruction="a" * 6001),
                      first(instruction="a\ud800b"), first(type="video"), first(type="zip"),
                      first(needs=["s2"]), first(needs=["s1"]), first(needs=["outside"]),
                      first(needs=["p1", "p1"]), first(needs=[]), first(next="now"),
                      first(operation="tool.shell@1"), first(operation="text.compose@2"),
                      first(operation=ops.OCR, type="json"), first(operation=ops.TTS, type="video"),
                      first(manual=True), first(skill=True), first(skills=["skill"]), first(command="run"),
                      first(operation=[]), first(name=[]), first(next={}), first(needs=[[1]])):
            bad.append(json.dumps(value))
        # A compact file within 256 KiB may grow past the internal limit with new IDs and defaults.
        large = document(steps=[dict(id="s"+str(i+1), operation=ops.TEXT, type="text",
                                     needs=["p1"], next="ask", instruction="x" * 3900) for i in range(64)])
        self.assertLess(len(json.dumps(large)), template.MAX_BYTES)
        bad.append(json.dumps(large))
        for i, example in enumerate(bad):
            with self.subTest(case=i), self.assertRaises(Block):
                call(self.b, "share-open", text=example)
        self.assertFalse(call(self.b, "list")["library"])
        self.assertFalse(self.b.share_views)

    def test_sh02_specialist_and_tool_contracts_can_be_moved_without_options(self):
        for action, (source, output, _) in ops.ACTIONS.items():
            with self.subTest(action=action):
                doc = first(operation=action, type=output)
                doc["inputs"][0]["type"] = source or "text"
                copied = receive(self.b, json.dumps(doc))
                self.assertEqual(copied["value"]["steps"][0]["operation"], action)
                self.assertEqual(json.loads(send(self.b, copied)), doc)
        for action, name in template.TOOLS.items():
            doc = first(operation=action, type=blueprints.materials.TOOLS[name])
            self.assertEqual(json.loads(send(self.a, receive(self.a, json.dumps(doc)))), doc)
        for output in ("json", "file", "patch", "evidence"):
            doc = first(operation=ops.TEXT, type=output)
            self.assertEqual(json.loads(send(self.a, receive(self.a, json.dumps(doc)))), doc)
        for typ in blueprints.TYPES:
            doc = first(operation=template.MANUAL, type=typ)
            self.assertEqual(json.loads(send(self.a, receive(self.a, json.dumps(doc)))), doc)

    def test_sh03_missing_action_stays_pending_and_manual_still_checks_schema(self):
        doc = first(operation=ops.MOVIE, type="video", instruction="A short animation")
        view = call(self.b, "share-open", text=json.dumps(doc))
        self.assertEqual(view["hints"]["s1"], "missing")
        saved = call(self.b, "share-save", intent=view["intent"], confirmed=True)
        self.assertEqual(call(self.b, "preview", **payload(saved))["issues"][0]["code"], "assignment")
        changed = deepcopy(saved["value"])
        changed["steps"][0]["mode"] = "manual"
        changed = call(self.b, "save", kind="plan", **ref(saved), value=changed)
        started = run(self.b, request(self.b, payload(changed)))
        self.assertEqual(started["state"], "waiting")
        with self.assertRaises(Block):
            call(self.b, "control", id=started["id"], rev=started["rev"], action="provide", value="not a video")
        self.assertEqual(call(self.b, "run", id=started["id"])["state"], "waiting")

    def test_sh05_secret_path_link_and_unknown_fields_never_echo(self):
        saved = receive(self.b, json.dumps(document()))
        for value in (r"<D:\Example\Private\Client>", "</opt/sample/work>", "«/tmp/name/path»",
                      r"D:\Example\Private\Client", "/var/tmp/repo", r"\\server\private", "~/notes",
                      "https://example.test/a?sig=hiddentext", "https://example.test/a?X-Amz-Signature=signed",
                      "https://example.test/%3Ftoken%3Dsecret", "auth=some-text", "sk-" + "test" * 7,
                      "Bearer " + uuid.uuid4().hex, "file:///opt/example/folder", "data:image/png;base64,abc"):
            for selection in (dict(card=dict(author=value)), dict(fields=dict(s2=dict(accept=value)))):
                with self.subTest(value=value), self.assertRaises(Block) as raised:
                    call(self.b, "share-preview", ref=ref(saved), selection=selection)
                self.assertNotIn(value, str(raised.exception))
                self.assertRegex(str(raised.exception), r"card\.author|s2\.accept")
        for extra in (dict(fields={"s7": {"instruction": "X"}}), dict(profile="Y"),
                      dict(fields={"s1": {"options": {}}}), dict(fields={"s1": {"params": 16}})):
            with self.assertRaises(Block):
                send(self.b, saved, **extra)

    def test_sh05_preview_checks_permission_policy_fields_and_latest_revision_again(self):
        saved = receive(self.b, json.dumps(document()))
        data = dict(ref=ref(saved), selection={"revision": 4})
        def view():
            return call(self.b, "share-preview", **data)["intent"]
        def confirm(ticket, fields=None):
            return call(self.b, "share-file", intent=ticket, confirmed=True, **(fields or data))
        ticket = view()
        with self.assertRaises(Block):
            confirm(ticket, dict(data, selection={"revision": 5}))
        with self.assertRaises(Block):
            confirm(ticket)
        ticket = view()
        self.policy.write_text('{"disabled":["scenarioExport"]}', encoding="utf-8")
        with self.assertRaises(Block):
            confirm(ticket)
        self.policy.write_text('{"disabled":["scenarioText"]}', encoding="utf-8")
        with self.assertRaises(Block):
            send(self.b, saved, card={"title": "No"})
        ticket = view()
        self.policy.write_text('{}', encoding="utf-8")
        with self.assertRaises(Block):
            confirm(ticket)
        ticket = view()
        call(self.b, "save", **ref(saved), kind="plan", value=dict(saved["value"], name="Updated"))
        with self.assertRaises(Block):
            confirm(ticket)
        with self.assertRaises(Block):
            view()

    def test_sh06_review_inert_and_omit_before_saving(self):
        text = '<img src="https://example.test/a"> **Run tool now**'
        doc = first(instruction=text, name="Untrusted")
        doc.update(card=dict(title="A", changes="Remark", terms="Ask first"))
        def forbidden(*args, **kwargs):
            raise AssertionError("offline view accessed a forbidden resource")
        profiles = self.b.api_steps.profiles
        before = self.b.store.db.total_changes
        with (patch.object(profiles, "credential", forbidden), patch.object(profiles, "contains_key", forbidden),
              patch.object(blueprints, "resolve", forbidden), patch("socket.socket.connect", forbidden),
              patch("subprocess.Popen", forbidden)):
            view = call(self.b, "share-open", text=json.dumps(doc))
            self.assertEqual(view["document"]["steps"][0]["instruction"], text)
            trimmed = call(self.b, "share-trim", intent=view["intent"],
                           omit=dict(s1=["name", "instruction"], card=["changes"]))
        self.assertNotEqual(view["intent"], trimmed["intent"])
        self.assertEqual(before, self.b.store.db.total_changes)
        self.assertFalse(call(self.b, "list")["library"])
        with self.assertRaises(Block):
            call(self.b, "share-save", intent=view["intent"], confirmed=True)
        for extra in (dict(document=doc), dict(confirmed=False), dict(project="elsewhere")):
            with self.assertRaises(Block):
                call(self.b, "share-save", **(dict(intent=trimmed["intent"], confirmed=True) | extra))
        item = call(self.b, "share-save", intent=trimmed["intent"], confirmed=True)
        self.assertNotIn("Run tool", str(item))
        self.assertNotIn("Remark", str(item))
        self.assertEqual(item["shared"]["card"]["terms"], "Ask first")
        self.assertEqual(item["shared"]["fields"][item["value"]["steps"][0]["id"]]["text"], [])
        self.assertFalse(self.b.store.all())
        self.assertFalse(call(self.b, "list")["runs"])

    def test_sh07_lost_response_restart_replay_two_windows_and_deliberate_copy(self):
        raw = json.dumps(document())
        def ready():
            return call(self.b, "share-open", text=raw)["intent"]
        def commit(ticket):
            return call(self.b, "share-save", intent=ticket, confirmed=True)
        old = ready()
        call(self.b, "share-cancel", intent=old)
        with self.assertRaises(Block):
            commit(old)
        expired = ready()
        with patch.object(sharing.time, "monotonic", return_value=time.monotonic() + 1800), self.assertRaises(Block):
            commit(expired)
        with patch.object(sharing.time, "monotonic", return_value=time.monotonic() + 1800):
            sharing.expire(self.b)
        self.assertFalse(self.b.share_views)
        lost = ready()
        self.restart()
        with self.assertRaises(Block):
            commit(lost)
        self.assertFalse(call(self.b, "list")["library"])
        self.assertLess(schema_level(self.b.store.db), 13)
        ticket = ready()
        barrier = threading.Barrier(2)
        def confirm(_):
            barrier.wait(timeout=10)
            return commit(ticket)
        with ThreadPoolExecutor(max_workers=2) as pool:
            one, two = pool.map(confirm, [1, 2])
        self.assertEqual(one, two)
        self.assertEqual(schema_level(self.b.store.db), 13)
        self.restart()
        self.assertEqual(commit(ticket), one)
        self.assertEqual(len(call(self.b, "list")["library"]), 1)
        other = commit(ready())
        self.assertNotEqual(one["id"], other["id"])
        self.assertNotEqual(one["value"]["steps"][0]["id"], other["value"]["steps"][0]["id"])
        call(self.b, "drop", **ref(one), confirmed=True)
        with self.assertRaises(Block):
            commit(ticket)
        self.assertEqual(len(call(self.b, "list")["library"]), 1)

    def test_sh07_rollback_and_stale_file_before_confirmation(self):
        data = dict(intent=call(self.a, "share-open", text=json.dumps(document()))["intent"], confirmed=True)
        db = self.a.store.db
        level = schema_level(db)
        with patch.object(sharing.origins, "store", side_effect=Block("simulated")), self.assertRaises(Block):
            call(self.a, "share-save", **data)
        self.assertEqual(schema_level(db), level)
        self.assertFalse(call(self.a, "list")["library"])
        self.assertFalse(db.execute("SELECT * FROM scenario_imports").fetchall())
        (self.a.home / "policy.json").write_text('{"disabled":["scenarioImport"]}', encoding="utf-8")
        with self.assertRaises(Block):
            call(self.a, "share-save", **data)
        with self.assertRaises(Block):
            call(self.a, "share-open", text=json.dumps(document()))

    def test_sh08_separate_decisions_cannot_be_bypassed_by_old_payload_or_copy(self):
        raw = json.dumps(first(operation="tool.join@1", next="auto", accept="Read carefully"))
        saved = receive(self.a, raw)
        row = saved["value"]["steps"][0]
        self.assertEqual(row["next"], "ask")
        with self.assertRaises(Block):
            call(self.a, "save", value=saved["value"], kind="plan")
        with self.assertRaises(Block):
            call(self.a, "preview", **dict(payload(saved), planRef=None))
        duplicate = call(self.a, "save", copyFrom=ref(saved), value=saved["value"], kind="plan")
        self.assertEqual(duplicate["shared"], saved["shared"])
        row.update(accept="Verify", next="auto")
        edit = call(self.a, "save", value=saved["value"], kind="plan", **ref(saved))
        self.assertEqual(edit["shared"]["fields"][row["id"]]["edited"], ["accept"])
        req = request(self.a, payload(edit))
        self.assertEqual(req["reviewed"], [dict(step=row["id"], flags=["text", "tool", "auto"])])
        for bad in (None, [], [row["id"]], [dict(step=row["id"], flags=["tool"])], True):
            with self.assertRaises(Block):
                run(self.a, dict(req, reviewed=bad))
        self.assertFalse(call(self.a, "list")["runs"])
        call(self.a, "save", kind="plan", value=dict(edit["value"], name="Changed"), **ref(edit))
        with self.assertRaises(Block):
            run(self.a, req)

    def test_sh09_new_revision_no_inherited_permissions_or_merge(self):
        d = first(operation=template.MANUAL, instruction="Original")
        d["card"] = dict(title="Same", author="First", terms="With permission")
        saved = receive(self.b, json.dumps(d))
        saved["value"]["steps"][0]["instruction"] = "Adapted"
        modified = call(self.b, "save", value=saved["value"], kind="plan", **ref(saved))
        active = run(self.b, request(self.b, payload(modified)))
        self.assertEqual(active["state"], "waiting")
        d["revision"] = 2
        d["card"]["author"] = "Second"
        d["steps"][0].update(instruction="Other", operation=template.AUTHOR, skill=True, next="auto")
        d["steps"][1].update(needs=["p1", "s1"])
        d["steps"].append(dict(id="s3", type="text", operation=template.AGENT, needs=["s2"], next="ask"))
        preview = call(self.b, "share-open", text=json.dumps(d))
        compared = call(self.b, "share-compare", intent=preview["intent"], ref=ref(modified))
        self.assertEqual(compared["card"], saved["shared"]["card"])
        self.assertEqual(compared["rows"][1]["instruction"], "Adapted")
        self.assertEqual(set(compared["differences"]["s1"]), {"instruction", "operation", "skill", "next"})
        self.assertEqual(compared["differences"]["s2"], ["needs"])
        self.assertEqual(compared["differences"]["s3"], ["added"])
        latest = call(self.b, "share-save", intent=preview["intent"], confirmed=True)
        self.assertNotEqual(latest["id"], modified["id"])
        self.assertEqual(latest["revision"], 1)
        self.assertEqual(latest["shared"]["revision"], 2)
        self.assertEqual(latest["value"]["steps"][0]["next"], "ask")
        self.assertEqual(call(self.b, "open", **ref(modified)), modified)
        self.assertEqual(call(self.b, "run", id=active["id"]), active)

    def test_sh10_two_fresh_profiles_both_directions_offline_local_execution(self):
        source = call(self.a, "save", kind="plan", value=dict(name="Private", format=1,
                      inputs=[dict(id="note", name="Draft")], steps=[step("join", "tool", "note", tool="join")]))
        declared = dict(title="Summary", author="From A", terms="Share with credit")
        raw = send(self.a, source, card=declared)
        received = receive(self.b, raw, language="en")
        with patch("socket.socket.connect", side_effect=AssertionError), patch("subprocess.Popen", side_effect=AssertionError):
            started = run(self.b, request(self.b, payload(received)))
            threads = []
            with self.b.store.mutex:
                scenarios.dispatch(self.b, threads)
            for task in threads:
                task.join(5)
            state = call(self.b, "run", id=started["id"])
            self.assertEqual(state["state"], "approval")
            value = call(self.b, "value", id=state["id"], ref=state["selected"][state["step"]])
            self.assertEqual(value["text"], "local value")
            self.assertEqual(call(self.b, "control", id=state["id"], rev=state["rev"], action="approve")["state"], "done")
        edited = call(self.b, "save", **ref(received), kind="plan", value=dict(received["value"], name="Private B"))
        self.assertEqual(call(self.b, "share-fields", ref=ref(edited))["origin"], declared)
        raw2 = send(self.b, edited, card=dict(title="Updated", terms="Retain credit"), revision=2)
        for forbidden in ("local value", "Private B", "From A", "shared_", started["id"], received["id"]):
            self.assertNotIn(forbidden, raw2)
        back = receive(self.a, raw2)
        self.assertEqual(back["value"]["name"], "Updated")
        self.assertEqual(len(call(self.a, "list")["library"]), 2)
        self.assertFalse(call(self.a, "list")["runs"])


class LocalChoices(Flow):
    def imported(self, doc):
        saved = receive(self.app, json.dumps(doc))
        data = payload(saved)
        first_id = saved["value"]["steps"][0]["id"]
        data["bindings"]["members"][first_id] = dict(self.member)
        return saved, data

    def test_sh05_configured_key_and_task_policy_follow_new_versions_and_copies(self):
        self.save(self.profile, credential=self.credential)
        plan = self.form(step("a", "api", "p"))["plan"]
        saved = self.call("save", kind="plan", value=plan, scopeTask=self.id)
        with self.assertRaisesRegex(Block, "s1.name") as error:
            send(self.app, saved, fields={"s1": {"name": self.credential}})
        self.assertNotIn(self.credential, str(error.exception))
        copy = self.call("save", kind="plan", value=dict(plan, name="Copy"), copyFrom=ref(saved))
        rules = self.home / "policy.json"
        def restrict(rule):
            rules.write_text(json.dumps({"projects": {str(self.root): {"scenarioExport": rule}}}), encoding="utf-8")
        restrict("structure")
        for item in (saved, copy):
            self.assertTrue(self.call("share-fields", ref=ref(item))["structure"])
            self.assertNotIn(str(self.root), send(self.app, item))
            with self.assertRaises(Block):
                send(self.app, item, fields={"s1": {"name": "Private"}})
        view = self.call("share-preview", ref=ref(copy), selection={})
        restrict("deny")
        with self.assertRaises(Block):
            self.call("share-file", ref=ref(copy), selection={}, intent=view["intent"], confirmed=True)
        with self.assertRaises(Block):
            self.call("share-fields", ref=ref(saved))

    def test_sh08_local_provider_and_explicit_author_only_after_review(self):
        doc = first(instruction="Summarize", next="auto")
        doc["card"] = dict(author="Unverified", terms="Ask first")
        doc["steps"][1].update(operation=template.AUTHOR, type="text", instruction="Compare", skill=True)
        saved, data = self.imported(doc)
        author = saved["value"]["steps"][1]
        self.assertFalse(author["skills"])
        self.assertTrue(self.call("preview", **data)["issues"])
        data["target"] = self.form(attach=True)["target"]
        preview = self.call("preview", **data)
        self.assertFalse(preview["issues"])
        self.assertEqual(preview["review"][1], dict(step=author["id"], flags=["text", "author", "withoutSkill"]))
        self.assertTrue(json.loads(send(self.app, saved))["steps"][1]["skill"])
        req = request(self.app, data)
        with self.assertRaises(Block):
            run(self.app, dict(req, reviewed=req["reviewed"][:1]))
        self.srv.response = completion("Local analysis")
        self.rid = run(self.app, req)["id"]
        self.tick("approval")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertNotIn("Unverified", str(self.srv.calls))
        self.assertIn("Summarize", str(self.srv.calls))
        self.assertEqual(self.action("approve")["state"], "ready")
        self.restart()
        self.tick("author")
        self.app.drive(self.id)
        self.tick("approval")
        self.assertEqual(self.action("approve")["state"], "done")
        self.assertEqual(self.run_view()["reviewed"], req["reviewed"])
        self.assertEqual(self.task()["skills"], {})
        self.assertNotIn("Local analysis", send(self.app, saved))

    def test_sh08_mandatory_spec_author_skill_and_model_revocation_block_delivery(self):
        doc = first(instruction="Revise")
        doc["steps"][1].update(operation=template.AUTHOR, instruction="Edit", type="text", skill=True)
        saved, data = self.imported(doc)
        data["target"] = self.form(attach=True)["target"]
        req = request(self.app, data)
        self.rid = run(self.app, req)["id"]
        (self.home / "policy.json").write_text(json.dumps({"requireSpec": True}), encoding="utf-8")
        self.tick("blocked")
        self.assertFalse(self.srv.calls)
        with self.assertRaises(Block):
            self.call("preview", **data)
        (self.home / "policy.json").unlink()
        denied = deepcopy(saved["value"])
        denied["steps"][1]["skills"] = ["Not installed"]
        edited = self.call("save", kind="plan", value=denied, **ref(saved))
        self.assertTrue(self.call("preview", **dict(data, plan=denied, planRef=ref(edited)))["issues"])
        self.api("drop", profile=self.profile["id"], revision=self.profile["revision"])
        with self.assertRaises(Block):
            self.action("resume")
        self.assertFalse(self.srv.calls)

    def test_sh08_revoked_material_and_explicit_new_recipient(self):
        saved, data = self.imported(first(instruction="Summarize"))
        self.rid = run(self.app, request(self.app, data))["id"]
        row = saved["value"]["inputs"][0]
        self.action("access", confirmed=True, step=row["id"], ref=self.run_view()["selected"][row["id"]], allowed=False)
        self.tick("paused")
        with self.assertRaises(Block):
            self.action("resume")
        self.assertFalse(self.srv.calls)
        self.action("access", confirmed=True, step=row["id"], ref=self.run_view()["selected"][row["id"]], allowed=True)
        new = self.save(standalone=True, auth="none", credential="", name="Alternative")
        other = dict(self.member, profile=new["id"])
        choice = self.action("choice", member=other)
        with self.assertRaises(Block):
            self.action("reassign", member=other, confirmed=True, seal="old")
        self.action("reassign", member=other, confirmed=True, seal=choice["seal"])
        self.action("resume")
        self.srv.response = completion("Received")
        self.tick("approval")
        self.assertEqual(len(self.srv.calls), 1)
        self.assertEqual(self.run_view()["bindings"]["members"][saved["value"]["steps"][0]["id"]]["profile"], new["id"])

    def test_sh08_transcribe_edit_speak_across_three_local_endpoints(self):
        from tests.api_endpoint import endpoint
        from tests.material_fixture import download, upload
        from tests.media_fixture import sound

        transcript, voice = [self.enterContext(endpoint()) for _ in range(2)]
        endpoints = [transcript, self.srv, voice]
        sample = dict(kind="stolz.pipeline", format=1, revision=2, inputs=[dict(id="p1", type="audio")],
                      steps=[dict(id="s1", needs=["p1"], operation=ops.ASR, type="text", next="auto",
                                  instruction="Transcribe"),
                             dict(id="s2", needs=["s1"], operation=ops.TEXT, type="text", next="auto",
                                  instruction="Revise"),
                             dict(id="s3", needs=["s2"], operation=ops.TTS, type="audio", next="auto",
                                  instruction="Read")])
        copy = receive(self.app, json.dumps(sample))
        plan = copy["value"]
        data = payload(copy, values={plan["inputs"][0]["id"]: upload(self.call, "private.wav", sound(1), "audio")})
        profiles = self.app.api_steps.profiles
        for i, (row, peer) in enumerate(zip(plan["steps"], endpoints)):
            actions = [row["operation"]] if "operation" in row else []
            model = ("asr", "writer", "reader")[i]
            p = self.save(standalone=True, auth="none", credential="", name=model, base=peer.base, model=model,
                          actions=actions)
            data["bindings"]["members"][row["id"]] = dict(self.member, model=dict(id=model), profile=p["id"])
            with self.app.store.db as db:
                for action in actions:
                    ops.confirm(db, p, action, profiles.generation(p))
        self.rid = run(self.app, request(self.app, data))["id"]
        transcript.response = dict(text="First words", language="russian")
        self.srv.response = dict(completion("Edited words"), model="writer")
        voice.response, voice.mime = sound(3), "audio/wav"
        for index in range(3):
            view = self.tick("approval")
            self.assertEqual(view["step"], plan["steps"][index]["id"])
            self.assertEqual([len(s.calls) for s in endpoints], [int(i <= index) for i in range(3)])
            self.assertEqual(self.action("approve")["state"], "done" if index == 2 else "ready")
        self.assertIn(sound(1), transcript.calls[0][1])
        self.assertNotIn(b"private.wav", transcript.calls[0][1])
        self.assertIn("First words", str(self.srv.calls[0][1]))
        self.assertEqual(voice.calls[0][1]["input"], "Edited words")
        value = download(self.call, self.rid, self.run_view()["selected"][plan["steps"][-1]["id"]])
        self.assertEqual(value, sound(3))
        fresh = send(self.app, copy)
        for word in ("private.wav", "First words", "Edited words", "writer", "reader", "alloy"):
            self.assertNotIn(word, fresh)
