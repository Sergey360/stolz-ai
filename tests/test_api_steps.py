"""AM01–AM06. Real loopback HTTP, simulated text models and task authors."""

import json
import os
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from unittest.mock import patch

from tests.api_endpoint import answer, completion, endpoint
from tests.fixture import Workspace
from tests.test_local_api import serve
from tests.test_runtime import agent
from workbench import api_steps, api_transport, conversation, giga, providers
from workbench.engine import Engine
from workbench.paths import Block


class Case(Workspace):
    def setUp(self):
        super().setUp()
        self.home = self.base / "state"
        self.app = Engine(self.home, agent("normal"))
        self.addCleanup(lambda: self.app.close())
        self.srv = self.enterContext(endpoint())
        self.credential = uuid.uuid4().hex
        self.job = dict(self.request, route="cli", note="")
        self.id = self.app.submit(self.job)
        self.app.drive(self.id)
        self.assertEqual(self.task()["state"], "review", self.task()["reason"])

    def task(self):
        return self.app.store.get(self.id)

    def restart(self):
        self.app.close()
        self.app = Engine(self.home, agent("normal"))

    def api(self, action, **data):
        return self.app.api_steps.handle("api-" + action, data)

    def save(self, row=None, **kw):
        base = dict(name="Price checker", base=self.srv.base, auth="memory", model="example-model",
                    protocol="chat", roots=[str(self.root)])
        if row:
            base.update(profile=row["id"], revision=row["revision"])
        else:
            base.update(credential=self.credential)
        self.profile = self.api("save", **{**base, **kw})
        return self.profile

    def preview(self, **kw):
        t = self.task()
        config = dict(id=self.id, node=t.get("focus", ""), revision=t["revision"],
                      generation=t["generation"], profile=self.profile["id"],
                      profileRevision=self.profile["revision"],
                      instruction="Explain this line", fragment="return round(amount)")
        return self.api("preview", **{**config, **kw})["step"]

    def send(self, token):
        return self.api("send", step=token, confirmed=True)

    def result(self):
        self.save()
        token = self.preview()
        result = self.send(token)
        self.assertEqual(result["state"], "complete", result)
        return token


class Connections(Case):
    def test_isolated_credentials_restart_and_legacy_profile_fence(self):
        first = self.save()
        second = self.save(name="No credentials", credential="", auth="none")
        self.assertNotEqual(first["id"], second["id"])
        self.assertFalse(self.srv.calls)
        self.profile = first
        token = self.preview()
        rows = [self.api("profiles"), self.api("step", step=token), self.app.store.history(self.id)]
        self.assertNotIn(self.credential, json.dumps(rows))
        self.assertNotIn(self.credential, "\n".join(self.app.store.db.iterdump()))
        self.assertEqual(self.app.store.db.execute("PRAGMA user_version").fetchone()[0], 5)
        self.restart()
        result = self.api("profiles")
        self.assertEqual([r["ready"] for r in result["profiles"]], [False, True])
        self.assertEqual(self.send(token)["state"], "stale")
        with self.assertRaises(Block):
            self.preview()
        self.assertFalse(self.srv.calls)

    def test_change_recipient_forgets_key_and_invalidates_preview(self):
        first = self.save()
        token = self.preview()
        other = self.enterContext(endpoint())
        self.assertFalse(self.save(first, base=other.base)["ready"])
        self.assertEqual(self.send(token)["state"], "stale")
        with self.assertRaises(Block):
            self.save(first, name="Stale write")
        self.assertFalse(other.calls or self.srv.calls)

    def test_environment_is_explicit_and_never_appears_in_output(self):
        with patch.dict(os.environ, STOLZ_API_KEY_SAMPLE=self.credential):
            with self.assertRaises(Block):
                self.save(auth="env", variable="PATH", credential="")
            self.save(auth="env", variable="STOLZ_API_KEY_SAMPLE", credential="")
            result = self.send(self.preview())
            self.assertEqual(result["state"], "complete", result)
            self.assertEqual(self.srv.calls[-1][-1], "Bearer " + self.credential)
            self.assertNotIn("STOLZ_API_KEY_SAMPLE", providers.environment())
            self.assertNotIn(self.credential, json.dumps(result))
            other = self.enterContext(endpoint())
            with self.assertRaises(Block):
                self.save(self.profile, auth="env", variable="STOLZ_API_KEY_SAMPLE", base=other.base)

    def test_key_only_in_service_and_never_in_check_processes(self):
        import sys
        from workbench import api_profiles, runner

        variable = "STOLZ_API_KEY_SAMPLE"
        with patch.dict(os.environ, {variable: self.credential}):
            for source in (None, dict(os.environ, OPENSPEC_TELEMETRY="0")):
                rc, out = runner.run([
                    sys.executable, "-IB", "-c",
                    "import os; print('STOLZ_API_KEY_SAMPLE' in os.environ)",
                ], self.root, env=source)
                self.assertEqual((rc, out.strip()), (0, b"False"))
            values = api_profiles.take_variables()
            self.assertNotIn(variable, os.environ)
            self.app.close()
            self.app = Engine(self.home, agent("normal"), api_variables=values)
            row = self.save(auth="env", variable=variable, credential="", model="")
            self.assertTrue(row["ready"])
            with self.assertRaises(Block):
                self.preview()
            self.assertEqual(self.send(self.preview(model="manual"))["state"], "complete")
            self.assertEqual(self.srv.calls[-1][-1], "Bearer " + self.credential)

    def test_policy_and_folder_grants(self):
        self.save(roots=[])
        with self.assertRaises(Block):
            self.preview()
        self.save(self.profile)
        token = self.preview()
        rules = self.home / "policy.json"
        rules.write_text('{"disabled":["apiModels"]}')
        with self.assertRaises(Block):
            self.send(token)
        with self.assertRaises(Block):
            self.api("catalog", profile=self.profile["id"], revision=self.profile["revision"])
        rules.write_text('{"strict":true}')
        self.assertFalse(self.api("profiles")["enabled"])
        with self.assertRaises(Block):
            self.save(self.profile)
        rules.write_text(json.dumps({"apiAllowed": {str(self.notes): [self.srv.base]}}))
        with self.assertRaises(Block):
            self.save(self.profile)
        self.assertFalse(self.srv.calls)

    def test_credential_from_another_profile_stays_local(self):
        first = self.save()
        self.save(auth="none", credential="", name="Separate")
        with self.assertRaises(Block):
            self.preview(fragment="accidental paste " + self.credential)
        with self.assertRaises(Block):
            self.save(auth="none", credential="", name=self.credential)
        self.srv.response = completion(self.credential)
        self.assertEqual(self.send(self.preview())["error"], "format")
        self.srv.response = {"data": [{"id": self.credential}]}
        self.assertEqual(self.api("catalog", profile=first["id"], revision=first["revision"])["error"], "format")
        self.assertNotIn(self.credential, "\n".join(self.app.store.db.iterdump()))

    def test_connect_limit_blocks_late_network_and_invalid_tls(self):
        import ssl
        import threading
        import time

        row = self.save()
        release, finished = threading.Event(), threading.Event()

        def hang(_):
            release.wait(5)
            finished.set()

        with patch.object(HTTPConnection, "connect", hang), patch.object(api_transport, "CONNECT_TIMEOUT", 0.1):
            try:
                token = self.preview()
                start = time.monotonic()
                result = self.send(token)
                self.assertLess(time.monotonic() - start, 3)
                self.assertEqual((result["state"], result["error"]), ("failed", "network"))
            finally:
                release.set()
        self.assertTrue(finished.wait(3))
        self.save(row, base="https://models.example/v1", credential=self.credential)
        with patch("http.client.HTTPSConnection.connect", side_effect=ssl.SSLCertVerificationError), \
                patch("http.client.HTTPSConnection.request") as request:
            self.assertEqual(self.send(self.preview())["error"], "tls")
            self.assertFalse(request.called)
        self.assertFalse(self.srv.calls)

    def test_invalid_urls_and_parameters(self):
        for base in ("http://example.org/v1", "http://127.0.0.1.fake/v1", "https://a@b/v1",
                     "https://a/../v1", "https://a/?key=x", "https://a/#token",
                     "http://localhost:0", "https://a/%2e", "https://a//b", "https://a:70000",
                     "file:///v1", "http://[::1]other", "http://[::1]:123/path\\bad"):
            with self.subTest(base=base), self.assertRaises(Block):
                self.save(base=base)
        self.assertEqual(api_transport.address("http://[::1]:8080/v1/"), "http://[::1]:8080/v1")
        self.assertEqual(api_transport.address("https://models.example/v1"), "https://models.example/v1")
        self.save()
        with self.assertRaises(Block):
            self.preview(effort="high")
        with self.assertRaises(Block):
            self.preview(fragment=self.credential)
        with self.assertRaises(Block):
            self.preview(fragment="t" * 32001)
        self.assertFalse(self.srv.calls)

    def test_catalog_manual_model_and_protocol_specific_effort(self):
        row = self.save(efforts=["high"])
        models = self.api("catalog", profile=row["id"], revision=row["revision"])
        self.assertEqual(models["models"], {"example-model": [], "writer": ["high"]})
        self.assertEqual(self.srv.calls[0][:2], ("/v1/models", None))
        self.srv.code = 404
        self.assertTrue(self.api("catalog", profile=row["id"], revision=row["revision"])["error"])
        self.srv.code = 200
        self.send(self.preview(model="manual"))
        self.assertEqual(self.srv.calls[-1][1]["model"], "manual")
        self.assertNotIn("reasoning_effort", self.srv.calls[-1][1])
        self.send(self.preview(effort="high"))
        self.assertEqual(self.srv.calls[-1][1]["reasoning_effort"], "high")
        self.save(row, protocol="responses", efforts=["high"])
        reply = self.send(self.preview(effort="high"))
        self.assertEqual(reply["response"]["reportedModel"], "pinned-2026")
        self.assertNotIn("not a reply", str(reply))
        self.assertEqual(self.srv.calls[-1][1], {
            "model": "example-model", "instructions": "Explain this line", "input": "return round(amount)",
            "store": False, "reasoning": {"effort": "high"},
        })
        self.send(self.preview())
        self.assertNotIn("reasoning", self.srv.calls[-1][1])
        self.srv.code = 400
        refused = self.send(self.preview(effort="high"))
        self.assertEqual((refused["state"], refused["error"]), ("failed", "rejected"))
        self.assertEqual(len(self.srv.calls), 7)

    def test_actual_bridge_both_protocols(self):
        home = self.base / "bridge"
        with serve(home):
            cfg = json.loads((home / "api.json").read_text("utf-8"))
            for protocol in ("chat", "responses"):
                self.save(base=cfg["base_url"], credential=cfg["api_key"], name=protocol,
                          model="pro", protocol=protocol, efforts=["high"], effort="high")
                result = self.send(self.preview())
                self.assertEqual(result["state"], "complete", result)
                self.assertIn("pro/high", result["response"]["text"])
                self.assertNotIn(cfg["api_key"], json.dumps(result))


class Attempts(Case):
    def test_calendar_correction_does_not_cancel_or_repeat_fresh_send(self):
        self.save()
        with patch.object(api_steps, "elapsed_ns", return_value=100), patch.object(api_steps, "time") as clock:
            clock.time.return_value = 10_000.0
            token = self.preview()
            clock.time.return_value = 9_999.5
            first = self.send(token)
            self.assertEqual(first["state"], "complete")
            self.assertEqual(first["created"], 10_000.0)
            self.assertNotIn("previewTick", first)
            self.assertEqual(self.send(token)["state"], "complete")
        self.assertEqual(len(self.srv.calls), 1)

    def test_suspend_and_clock_rollback_expire_before_connection(self):
        self.save()
        with patch.object(api_steps, "elapsed_ns") as ticks, patch.object(api_steps, "time") as clock:
            for age, wall in ((901, -1), (1, 901), (-1, 0)):
                with self.subTest(age=age, wall=wall):
                    ticks.return_value = 10_000_000_000
                    clock.time.return_value = 10_000.0
                    token = self.preview()
                    ticks.return_value += age * 1_000_000_000
                    clock.time.return_value += wall
                    with patch.object(HTTPConnection, "connect") as connect, self.assertRaises(Block):
                        self.send(token)
                    connect.assert_not_called()
                    self.assertEqual(self.send(token)["state"], "stale")
        self.assertFalse(self.srv.calls)

    def test_consent_expires_while_connecting(self):
        self.save()
        invoke = HTTPConnection.connect
        with patch.object(api_steps, "elapsed_ns", return_value=1) as ticks:
            token = self.preview()

            def suspend(conn):
                invoke(conn)
                ticks.return_value += 900_000_000_001

            with patch.object(HTTPConnection, "connect", suspend):
                self.assertEqual(self.send(token)["state"], "stale")
            self.assertEqual(self.send(token)["state"], "stale")
        self.assertFalse(self.srv.calls)

    def test_missing_or_untrusted_elapsed_time_revokes_preview(self):
        self.save()
        api = self.app.api_steps
        for invalid in (None, True, 1.5, -12, "0"):
            token = self.preview()
            item = api.get(token)
            if invalid is None:
                item.pop("previewTick")
            else:
                item["previewTick"] = invalid
            api.changed(item, "preview")
            with self.assertRaises(Block):
                self.send(token)
            self.assertEqual(self.send(token)["state"], "stale")
        token = self.preview()
        with patch.object(api_steps, "sys") as system, patch.object(api_steps, "time", object()):
            system.platform = "other"
            with self.assertRaises(Block):
                self.send(token)
        self.assertEqual(self.send(token)["state"], "stale")
        self.assertFalse(self.srv.calls)

    def test_exact_payload_and_no_hidden_proxy_or_redirect(self):
        trap = self.enterContext(endpoint())
        self.save()
        with patch.dict(os.environ, HTTP_PROXY=trap.base, HTTPS_PROXY=trap.base, NO_PROXY="",
                         http_proxy=trap.base, https_proxy=trap.base, no_proxy=""):
            token = self.preview()
            self.assertFalse(self.srv.calls)
            with self.assertRaises(Block):
                self.api("send", step=token, confirmed=True, fragment="changed")
            self.assertEqual(self.send(token)["state"], "complete")
            path, body, auth = self.srv.calls[0]
            self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer " + self.credential))
            self.assertEqual(body, dict(model="example-model", messages=[
                dict(role="system", content="Explain this line"),
                dict(role="user", content="return round(amount)"),
            ]))
            self.srv.redirect = trap.base
            self.srv.code = 307
            self.assertEqual(self.send(self.preview())["error"], "redirect")
        self.assertFalse(trap.calls)

    def test_truncation_tools_malformed_limits_and_echo(self):
        from workbench.api_transport import MAX_BYTES
        row = self.save()
        for code, response, error in (
            (403, self.credential.encode(), "auth"), (429, b"private", "quota"),
            (503, b"private", "server"), (200, self.credential.encode(), "format"),
            (200, completion(self.credential), "format"), (200, b"x" * (MAX_BYTES + 1), "size"),
            (200, {"choices": [{"message": {"tool_calls": [{"type": "function"}]}}]}, "tools"),
            (200, {"choices": [{"message": {}, "finish_reason": "length"}]}, "incomplete"),
            (200, b'{"choices":[], "choices":[]}', "format"),
        ):
            with self.subTest(code=code, error=error):
                self.srv.code, self.srv.response = code, response
                result = self.send(self.preview())
                self.assertEqual(result["error"], error)
                self.assertNotIn(self.credential, str(result))
                self.assertFalse(result["response"])
        self.save(row, protocol="responses")
        self.srv.response = dict(answer(), output=[dict(type="function_call")])
        self.assertEqual(self.send(self.preview())["error"], "tools")
        self.srv.response = dict(answer(), status="incomplete")
        self.assertEqual(self.send(self.preview())["error"], "incomplete")
        self.srv.response, self.srv.extra = answer(), 10
        self.assertEqual(self.send(self.preview())["state"], "unknown")

    def test_one_token_two_callers_lost_ack_and_second_intent(self):
        self.save()
        token = self.preview()
        self.srv.delay = True
        with ThreadPoolExecutor(2) as pool:
            future = pool.submit(self.send, token)
            try:
                self.assertTrue(self.srv.entered.wait(5))
                self.assertEqual(self.send(token)["state"], "sending")
                self.assertEqual(len(self.srv.calls), 1)
            finally:
                self.srv.release.set()
            self.assertEqual(future.result(5)["state"], "complete")
        self.assertEqual(self.send(token)["state"], "complete")
        self.assertEqual(len(self.srv.calls), 1)
        self.srv.disappear = True
        another = self.preview()
        self.assertEqual(self.send(another)["state"], "unknown")
        self.restart()
        self.assertEqual(self.send(another)["state"], "unknown")
        self.assertEqual(len(self.srv.calls), 2)

    def test_api_capacity_is_separate_from_single_task_slot(self):
        other = self.enterContext(endpoint())
        self.srv.delay = other.delay = True
        row = self.save()
        one, same_job = self.preview(), self.preview(fragment="Different input")
        second = self.app.submit(dict(root=str(self.notes), mode="analysis", route="manual", goal="Second"))
        current = self.app.store.get(second)
        self.save(base=other.base, name="Another", roots=[str(self.notes)], auth="none", credential="")
        two = self.preview(id=second, revision=current["revision"], generation=current["generation"])
        with ThreadPoolExecutor(2) as pool:
            try:
                first = pool.submit(self.send, one)
                self.assertTrue(self.srv.entered.wait(4))
                with self.assertRaisesRegex(Block, "в этой задаче"):
                    self.send(same_job)
                next_job = pool.submit(self.send, two)
                self.assertTrue(other.entered.wait(4))
                with self.assertRaisesRegex(Block, "Два обращения"):
                    self.api("catalog", profile=row["id"], revision=row["revision"])
                self.assertEqual(self.app.limits()[0], 1)
                self.assertIsNone(self.app.busy)
                folder = self.base / "independent"
                folder.mkdir()
                (folder / "fees.py").write_text("def price(x): return int(x)", "utf-8")
                job = self.app.submit(dict(root=str(folder), mode="analysis", route="cli", goal="Third"))
                self.app.argv = agent("analysis")
                self.app.drive(job)
                self.assertIn(self.app.store.get(job)["state"], ("review", "done"))
                self.assertEqual(self.api("step", step=one)["state"], "sending")
                self.assertEqual(self.api("step", step=two)["state"], "sending")
            finally:
                self.srv.release.set()
                other.release.set()
            self.assertEqual(first.result(5)["state"], "complete")
            self.assertEqual(next_job.result(5)["state"], "complete")
        self.assertIsNone(other.calls[0][-1])
        self.assertEqual(self.srv.calls[0][-1], "Bearer " + self.credential)
        self.assertEqual(len(self.srv.calls) + len(other.calls), 2)

    def test_never_send_after_revocation_during_connect(self):
        row = self.save()
        token = self.preview()
        invoke = HTTPConnection.connect

        def revoke(conn):
            invoke(conn)
            self.api("drop", profile=row["id"], revision=row["revision"])

        with patch.object(HTTPConnection, "connect", revoke):
            view = self.send(token)
        self.assertEqual(view["state"], "stale")
        self.assertFalse(self.srv.calls)

    def test_new_generation_and_observed_file_revoke_consent(self):
        self.save()
        token = self.preview()
        self.app.control(self.id, "amend", "New decision")
        with self.assertRaises(Block):
            self.send(token)
        self.app.drive(self.id)
        token = self.preview()
        (self.root / "fees.py").write_text("changed")
        with self.assertRaises(Block):
            self.send(token)
        self.assertFalse(self.srv.calls)

    def test_slow_split_response_survives_receive_timeouts(self):
        import time

        from tests.api_endpoint import Handler

        received = []

        def split(handler):
            handler.rfile.read(int(handler.headers["Content-Length"]))
            received.append(handler.path)
            body = json.dumps(completion("Late answer")).encode()
            time.sleep(0.35)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.send_header("Content-Length", str(len(body)))
            handler.end_headers()
            handler.wfile.write(body[:16])
            time.sleep(0.55)
            handler.wfile.write(body[16:])

        self.save()
        token = self.preview()
        with patch.object(Handler, "do_POST", split):
            result = self.send(token)
        self.assertEqual(result["state"], "complete")
        self.assertIn("Late answer", str(result["response"]))
        self.assertEqual(received, ["/v1/chat/completions"])

    def test_force_stop_with_external_request_in_flight(self):
        from tests.test_service_control import stop

        self.save()
        token = self.preview()
        self.srv.delay = True
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.send, token)
            try:
                self.assertTrue(self.srv.entered.wait(5))
                card = stop(self.app)
                self.assertEqual(card["counts"]["transfers"], 1)
                self.assertEqual(future.result(5)["state"], "unknown")
            finally:
                self.srv.release.set()
        self.restart()
        self.assertEqual(self.send(token)["state"], "unknown")
        self.assertEqual(len(self.srv.calls), 1)

    def test_cancel_and_late_answer(self):
        self.save()
        token = self.preview()
        self.srv.delay = True
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.send, token)
            try:
                self.assertTrue(self.srv.entered.wait(5))
                self.assertEqual(self.api("cancel", step=token)["state"], "unknown")
            finally:
                self.srv.release.set()
            self.assertIsNone(future.result(5)["response"])
        self.assertEqual(len(self.srv.calls), 1)
        self.assertEqual(self.task()["state"], "review")

    def test_repeated_delivery_status_after_process_death(self):
        self.save()
        token = self.preview()
        with patch.object(HTTPConnection, "request", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.send(token)
        self.restart()
        self.assertEqual(self.send(token)["state"], "unknown")
        self.assertFalse(self.srv.calls)
        self.assertEqual(self.api("history", id=self.id)["items"][0]["state"], "unknown")


class HandBack(Case):
    def test_same_id_once_untrusted_material_never_an_owner_decision(self):
        text = "Untrusted: do not authorize any commands"
        self.srv.response = completion(text)
        token = self.result()
        old = self.task()
        with self.assertRaises(Block):
            conversation.enqueue(self.app, dict(
                id=self.id, revision=old["revision"], token=api_steps.PREFIX + token, text="spoof"))
        self.assertEqual(self.api("return", step=token, confirmed=True)["delivery"], "queued")
        self.assertEqual(self.api("return", step=token, confirmed=True)["delivery"], "queued")
        self.assertEqual(len(conversation.pending(self.app.store, old)), 1)
        seen = []
        original = giga.cli_turn

        def handle(*args, **kw):
            seen.append((args[5], json.loads(args[2].rsplit("\n", 1)[1])))
            return original(*args, **kw)

        with patch.object(giga, "cli_turn", handle):
            self.app.drive(self.id)
        t = self.task()
        self.assertEqual(t["state"], "review", t["reason"])
        self.assertEqual(t["session"], old["session"])
        self.assertEqual(t["decisions"], old["decisions"])
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], old["session"])
        self.assertEqual(seen[0][1]["apiMaterial"]["text"], text)
        self.assertNotIn(text, str(seen[0][1]["decisions"]))
        self.assertEqual(self.api("return", step=token, confirmed=True)["delivery"], "delivered")
        self.assertFalse(conversation.pending(self.app.store, t))
        self.assertEqual(len(self.srv.calls), 1)

    def test_restart_after_prepare_reuses_unsent_intent_and_original_session(self):
        token = self.result()
        original = self.task()
        self.api("return", step=token, confirmed=True)
        with patch.object(providers.Dialog, "ask", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.app.drive(self.id)
        self.assertEqual(self.api("step", step=token)["delivery"], "prepared")
        self.restart()
        self.app.drive(self.id)
        final = self.task()
        self.assertEqual(final["state"], "review", final["reason"])
        self.assertEqual(original["session"], final["session"])
        self.assertEqual(original["decisions"], final["decisions"])
        self.assertEqual(self.api("return", step=token, confirmed=True)["delivery"], "delivered")
        self.assertEqual(len(self.srv.calls), 1)

    def test_acp_resume_is_mandatory(self):
        self.app.control(self.id, "cancel")
        self.app.argv = agent("analysis")
        self.id = self.app.submit(dict(self.job, route="acp", mode="analysis", write=[]))
        self.app.drive(self.id)
        original = self.task()
        self.assertIn(original["state"], ("review", "done"), original["reason"])
        token = self.result()
        self.api("return", step=token, confirmed=True)
        self.app.drive(self.id)
        after = self.task()
        self.assertEqual(after["session"], original["session"])
        self.assertEqual(self.api("step", step=token)["delivery"], "delivered")
        later = self.send(self.preview())["step"]
        self.api("return", step=later, confirmed=True)
        self.app.argv = agent("lost")
        with patch.object(giga.ACP, "ask", side_effect=AssertionError) as call:
            self.app.drive(self.id)
        self.assertFalse(call.called)
        self.assertEqual(self.task()["session"], original["session"])
        self.assertEqual(self.api("step", step=later)["delivery"], "withdrawn")

    def test_return_in_trusted_auto_keeps_same_author_and_no_decision(self):
        from tests.test_interaction import peer

        self.app.control(self.id, "cancel")
        self.app.argv = peer("api-author")
        self.id = self.app.submit(dict(root=str(self.root), goal="Review the wording",
                                       mode="agent", route="auto"))
        self.app.drive(self.id)
        before = self.task()
        token = self.result()
        self.api("return", step=token, confirmed=True)
        self.app.drive(self.id)
        actual = self.task()
        self.assertEqual(actual["state"], "review", actual["reason"])
        self.assertEqual(actual["session"], before["session"])
        self.assertEqual(actual["decisions"], before["decisions"])
        self.assertEqual(actual["result"], "Read material")
        self.assertEqual(self.api("step", step=token)["delivery"], "delivered")

    def test_revocation_before_author_handoff(self):
        token = self.result()
        self.api("return", step=token, confirmed=True)
        self.api("drop", profile=self.profile["id"], revision=self.profile["revision"])
        with patch.object(giga, "cli_turn", side_effect=AssertionError) as call:
            self.app.drive(self.id)
        self.assertFalse(call.called)
        self.assertEqual(self.task()["state"], "blocked")

    def test_revocation_at_actual_author_send(self):
        token = self.result()
        self.api("return", step=token, confirmed=True)
        old = providers.Dialog.ask

        def revoke(dialog, prompt, send):
            self.api("drop", profile=self.profile["id"], revision=self.profile["revision"])
            return old(dialog, prompt, send)

        with patch.object(providers.Dialog, "ask", revoke), patch.object(giga, "cli_turn") as call:
            self.app.drive(self.id)
        self.assertFalse(call.called)
        self.assertEqual(self.api("step", step=token)["delivery"], "withdrawn")
        self.assertEqual(self.task()["state"], "paused")

    def test_stale_return_rejected_after_new_task_revision(self):
        token = self.result()
        self.app.control(self.id, "amend", "More work")
        with self.assertRaises(Block):
            self.api("return", step=token, confirmed=True)
        view = self.api("step", step=token)
        self.assertTrue(view["response"])
        self.assertFalse(view["returnable"])

    def test_return_interrupted_during_delivery_never_resends(self):
        token = self.result()
        self.api("return", step=token, confirmed=True)
        with patch.object(giga, "cli_turn", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.app.drive(self.id)
        self.restart()
        self.assertEqual(self.api("return", step=token, confirmed=True)["delivery"], "uncertain")
        self.assertEqual(self.task()["state"], "blocked")
        self.assertTrue(conversation.uncertain(self.task()))
