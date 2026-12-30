"""SP01, SP02 and SP04. Actual HTTP on loopback, simulated provider responses."""

import json
import uuid
from unittest.mock import patch

from tests.material_fixture import swatch, upload
from tests.test_scenarios import Flow, step
from workbench import api_transport, blueprints, studio_actions as ops
from workbench.paths import Block


class Contracts(Flow):
    def edit(self, **kw):
        cfg = dict(standalone=True, auth="none", credential="") | kw
        row = self.save(self.profile, **cfg)
        self.member.update(profile=row["id"], profileRevision=row["revision"])
        return row

    def test_explicit_and_legacy_image_direction(self):
        self.edit(features=["vision"])
        data = self.form(step("see", "api", "art"))
        data["plan"]["inputs"] = [dict(id="art", name="Original", type="image")]
        data["values"] = {"art": upload(self.call, "test.png", swatch(), "image")}
        self.assertFalse(self.call("preview", **data)["issues"])
        data["plan"]["steps"][0]["operation"] = ops.VISION
        good = self.call("preview", **data)
        self.assertEqual(good["recipients"]["see"]["operation"], ops.VISION)
        self.assertTrue(self.call("preview", **self.form(
            step("draw", "api", "p", type="image", operation=ops.IMAGE)))["issues"])
        self.edit(features=["generate"])
        with self.assertRaises(Block):
            self.call("start", **data, confirmed=True, request=uuid.uuid4().hex, seal=good["seal"])
        self.assertFalse(self.srv.calls)

    def test_confirmation_does_not_transfer_to_another_action_revision_key_or_model(self):
        self.app.api_steps.profiles.variables = {"STOLZ_API_KEY_SAMPLE": self.credential}
        cfg = dict(auth="env", variable="STOLZ_API_KEY_SAMPLE", actions=[ops.TTS, ops.MOVIE])
        profile = self.edit(**cfg)
        plan = self.form(step("voice", "api", "p", type="audio", operation=ops.TTS))
        self.assertTrue(self.call("preview", **plan)["issues"])
        profiles = self.app.api_steps.profiles
        with self.app.store.db as db:
            ops.confirm(db, profile, ops.TTS, profiles.generation(profile))
        self.assertFalse(self.call("preview", **plan)["issues"])
        self.assertTrue(self.call("preview", **self.form(
            step("movie", "api", "p", type="video", operation=ops.MOVIE)))["issues"])
        plan["bindings"]["members"]["voice"]["model"]["id"] = "other"
        self.assertTrue(self.call("preview", **plan)["issues"])
        self.member["model"]["id"] = "example-model"
        with patch.object(ops, "TTL", 0):
            self.assertTrue(self.call("preview", **plan)["issues"])
        profiles.variables["STOLZ_API_KEY_SAMPLE"] = uuid.uuid4().hex
        self.assertTrue(self.call("preview", **plan)["issues"])
        profiles.variables["STOLZ_API_KEY_SAMPLE"] = self.credential
        self.edit(**cfg)
        self.assertTrue(self.call("preview", **plan)["issues"])
        self.assertFalse(self.srv.calls)
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 12)

    def test_no_implicit_audio_transport_or_untyped_options(self):
        draft = self.form(step("x", "api", "p", type="audio"))
        self.assertTrue(self.call("preview", **draft)["issues"])
        row = draft["plan"]["steps"][0]
        for op, options in [(ops.TTS, {"path": "x"}), ("speech.synthesize@2", {}),
                            (ops.TTS, {"voice": "../bad"}), (ops.EFFECT, {"seconds": True})]:
            row.update(operation=op, options=options)
            with self.assertRaises(Block):
                blueprints.blueprint(draft["plan"])
        self.assertFalse(self.srv.calls)

    def test_one_outstanding_request_counts_across_profiles_and_restart(self):
        pool = dict(group="shared", daily=1)
        p = self.edit(billing=pool)
        q = self.save(name="Second", standalone=True, auth="none", credential="", billing=pool)
        self.srv.disappear = True
        self.begin(self.form(step("x", "api", "p")))
        self.tick("unknown")
        self.restart()
        self.member.update(profile=q["id"], profileRevision=q["revision"])
        plan = self.form(step("again", "api", "p"))
        self.assertTrue(self.call("preview", **plan)["issues"])
        rows = self.api("profiles")["profiles"]
        self.assertEqual([r["balance"]["held"] for r in rows], [1, 1])
        self.assertEqual(rows[1]["balance"]["left"], 0)
        self.action("resolve", confirmed=True, note="Reviewed receipt")
        for r in self.api("profiles")["profiles"]:
            self.assertEqual((r["balance"]["held"], r["balance"]["spent"]), (0, 1))
        self.assertEqual(len(self.srv.calls), 1)
        with self.assertRaises(Block):
            self.save(p, billing=dict(group="shared", daily=2))

    def test_distinct_local_runs_cannot_double_spend_last_request(self):
        self.edit(billing=dict(group="ONE", daily=1))
        form = self.form(step("a", "api", "p"))
        first = self.begin(form)
        second = self.begin(form)
        self.tick()
        self.tick()
        results = [self.call("run", id=x["id"]) for x in (first, second)]
        self.assertEqual(sorted(x["state"] for x in results), ["blocked", "done"])
        self.assertEqual(len(self.srv.calls), 1)

    def test_money_ceiling_without_price_proof_refuses_before_sending(self):
        self.edit(billing=dict(group="budget", daily=7, maxUsd="3.50"))
        self.assertTrue(self.call("preview", **self.form(step("x", "api", "p")))["issues"])
        with self.assertRaises(Block):
            self.preview()
        self.assertFalse(self.srv.calls)

    def test_messages_changed_environment_or_unsupported_setting_never_sends(self):
        profiles = self.app.api_steps.profiles
        profiles.variables = {"STOLZ_API_KEY_SAMPLE": self.credential}
        self.edit(protocol="messages", auth="env", variable="STOLZ_API_KEY_SAMPLE", efforts=["high"])
        with self.assertRaises(Block):
            self.preview(effort="unsupported")
        old = self.preview()
        args = self.form(step("ask", "api", "p"))
        check = self.call("preview", **args)
        self.assertNotIn("authRef", json.dumps(check))
        profiles.variables["STOLZ_API_KEY_SAMPLE"] = uuid.uuid4().hex
        with self.assertRaises(Block):
            self.send(old)
        self.assertEqual(self.send(old)["state"], "stale")
        with self.assertRaises(Block):
            self.call("start", **args, confirmed=True, request=uuid.uuid4().hex, seal=check["seal"])
        self.assertFalse(self.srv.calls)

    def test_messages_catalog_and_body_are_protocol_specific(self):
        self.edit(protocol="messages", credential=self.credential, auth="memory", efforts=["high"])
        self.assertTrue(self.api("catalog", profile=self.profile["id"], revision=self.profile["revision"])["models"])
        self.assertEqual(self.srv.request_headers["x-api-key"], self.credential)
        self.assertNotIn("Authorization", self.srv.request_headers)
        self.srv.response = dict(type="message", role="assistant", model="example-model", stop_reason="end_turn",
                                 usage=dict(input_tokens=8, output_tokens=4), content=[
                                     dict(type="thinking", thinking="private"),
                                     dict(type="text", text="answer")])
        original = self.task()["session"]
        result = self.send(self.preview())
        self.assertEqual(result["response"]["text"], "answer")
        self.assertEqual(result["usage"], {"tokens": 12})
        self.assertNotIn("authRef", str(result))
        self.assertNotIn("private", str(result))
        path, body, auth = self.srv.calls[-1]
        self.assertEqual((path, auth), ("/v1/messages", None))
        self.assertEqual(self.srv.request_headers["anthropic-version"], "2023-06-01")
        self.assertEqual(body, dict(model="example-model", system="Explain this line", max_tokens=4096,
                                    messages=[dict(role="user", content="return round(amount)")]))
        self.send(self.preview(effort="high"))
        self.assertEqual(self.srv.calls[-1][1]["output_config"], dict(effort="high"))
        self.begin(self.form(step("x", "api", "p"), attach=True))
        rr = self.tick("done")
        self.assertEqual(rr["attempts"][0]["actual"]["usage"]["tokens"], 12)
        self.assertEqual(self.task()["session"], original)
        self.assertNotIn(self.credential, json.dumps(rr))
        self.assertNotIn(self.credential, "\n".join(self.app.store.db.iterdump()))
        old = self.preview()
        self.edit(protocol="messages", credential=uuid.uuid4().hex, auth="memory")
        self.assertEqual(self.send(old)["state"], "stale")
        self.assertFalse(self.edit(auth="memory", protocol="chat")["ready"])

    def test_messages_rejects_mismatches_tools_partial_and_streams_without_retry(self):
        self.edit(protocol="messages")
        message = dict(type="message", role="assistant", model="example-model", stop_reason="end_turn",
                       content=[dict(type="text", text="answer")])
        for change in (dict(model="other"), dict(stop_reason="max_tokens"), dict(stop_reason="tool_use"),
                       dict(content=[dict(type="tool_use")]), dict(content=[dict(type="new_block")]),
                       dict(error=dict(type="overloaded_error")), dict(content=[dict(type="thinking")])):
            self.srv.response = message | change
            result = self.send(self.preview())
            self.assertEqual(result["state"], "failed", change)
        self.srv.response = b'event: content_block_delta\ndata: {}\nevent: error\ndata: {}\n'
        self.assertEqual(self.send(self.preview())["state"], "failed")
        self.assertEqual(len(self.srv.calls), 8)
        self.assertEqual(set(c[0] for c in self.srv.calls), {"/v1/messages"})
        with self.assertRaises(api_transport.Refused):
            api_transport.text_result("messages", message | dict(content=[dict(type="text", text="ok", tools=[])]))
