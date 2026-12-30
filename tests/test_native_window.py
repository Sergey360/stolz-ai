"""Synthetic native channel with the same service used in the browser."""

import json
import os
import secrets
import socket
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from workbench import VERSION
from workbench import desktop_link as link
from workbench.engine import Engine
from workbench.server import Server


@contextmanager
def serve(server):
    with server:
        worker = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.025}
        )
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join(timeout=3)


class Channel(unittest.TestCase):
    def setUp(self):
        stack = tempfile.TemporaryDirectory()
        self.addCleanup(stack.cleanup)
        self.base = Path(stack.name).resolve()
        claims = patch("workbench.resources.DIRECTORY", self.base / "claims")
        claims.start()
        self.addCleanup(claims.stop)
        self.home = self.base / "profile"
        self.app = Engine(self.home)
        self.addCleanup(self.app.close)
        self.srv = self.enterContext(serve(Server(self.app)))
        self.marker = self.home / "service.json"
        self.register(self.marker, self.srv.server_port)

    def register(self, path, port):
        path.write_text(json.dumps({"port": port, "token": self.srv.token}), "utf-8")
        os.chmod(path, 0o600)

    def test_start_rejects_bad_owner_and_non_refusal(self):
        from desktop.session import connect

        with patch("desktop.session.subprocess.Popen") as start:
            original = connect(self.home, start=True)
            self.assertEqual(original.owner, (self.srv.server_port, self.srv.token))
            with patch.object(link.Local, "call", side_effect=TimeoutError), self.assertRaises(TimeoutError):
                connect(self.home, start=True)
            self.srv.token = secrets.token_urlsafe(32)
            with self.assertRaises(link.Offline):
                connect(self.home, start=True)
            start.assert_not_called()

    def test_busy_or_replaced_registration_stays_intact(self):
        from workbench.service_owner import check_previous, launch, publish, stamp

        old = stamp(self.marker)
        with self.assertRaises(link.Offline):
            check_previous(self.home, old)
        # A stopped port alone must not authorize recovery through another owner's lease.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.marker.unlink()
        self.register(self.marker, port)
        expected = stamp(self.marker)
        with self.assertRaises(link.Offline):
            check_previous(self.home, old)
        launch(self.home, None, {}, window=True, expected=expected, no_browser=True)
        self.assertEqual(link.registration(self.home)[0], port)
        with self.assertRaises(link.Offline):
            publish(self.marker, old, {"port": self.srv.server_port})
        self.assertEqual(link.registration(self.home)[0], port)
        os.link(self.marker, self.home / "extra")
        with self.assertRaises(link.Offline):
            stamp(self.marker)

    def test_changed_registration_with_identical_file_metadata(self):
        from workbench.service_owner import check_previous, publish, stamp

        self.register(self.marker, 33440)
        metadata = self.marker.lstat()
        previous = stamp(self.marker)
        original = Path.lstat

        def same_metadata(path, *args, **kwargs):
            return metadata if path == self.marker else original(path, *args, **kwargs)

        with patch.object(Path, "lstat", same_metadata), patch(
            "workbench.service_owner.socket.create_connection",
            side_effect=AssertionError("must not probe a replacement owner"),
        ):
            self.assertEqual(stamp(self.marker), previous)
            for port, token in ((33441, self.srv.token), (33440, secrets.token_urlsafe(32))):
                with self.subTest(port=port):
                    self.marker.write_text(json.dumps(dict(port=port, token=token)), "utf-8")
                    self.assertNotEqual(stamp(self.marker), previous)
                    with self.assertRaises(link.Offline):
                        check_previous(self.home, previous)
                    with self.assertRaises(link.Offline):
                        publish(self.marker, previous, dict(port=33442, token=self.srv.token))
                    self.assertEqual(link.registration(self.home), (port, token))

    def test_browser_and_native_clients(self):
        from workbench.__main__ import request

        session = link.Local(self.home)
        self.assertEqual(session.call("ping"), {"version": VERSION})
        self.assertEqual(
            request(json.loads(self.marker.read_text()), "ping", {}),
            {"version": VERSION},
        )
        with self.assertRaises(link.Refused):
            session.call("not-an-operation")

    def test_moved_marker_or_changed_instance_never_followed(self):
        other = self.base / "other"
        other.mkdir()
        self.register(other / "service.json", self.srv.server_port)
        with self.assertRaises(link.Offline):
            link.Local(other).call("ping")
        session = link.Local(self.home)
        with patch.object(session, "version", "0.0.0"), self.assertRaises(link.Offline):
            session.call("ping")
        self.srv.token = secrets.token_urlsafe(32)
        self.register(self.marker, self.srv.server_port)
        with self.assertRaises(link.Offline):
            session.call("ping")
        self.assertEqual(link.Local(self.home).call("ping")["version"], VERSION)

    def test_browser_cannot_request_a_proof(self):
        request = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=3)
        self.addCleanup(request.close)
        request.request(
            "GET",
            link.ENDPOINT,
            headers={
                "X-Stolz-Nonce": secrets.token_hex(32),
                "Origin": self.srv.origin,
            },
        )
        result = request.getresponse()
        self.assertEqual(result.status, 403)
        self.assertIsNone(result.getheader("X-Stolz-Proof"))
        result.read()

    def test_unknown_listener_receives_no_bearer_or_payload(self):
        seen = []

        class Fake(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                seen.append((self.command, self.path, self.headers["Authorization"]))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Stolz-Proof", "a" * 64)
                self.end_headers()

            do_POST = do_GET

        with serve(HTTPServer(("127.0.0.1", 0), Fake)) as mimic:
            self.register(self.marker, mimic.server_port)
            with self.assertRaises(link.Offline):
                link.Local(self.home).call("message", text="unreleased")
        self.assertEqual(seen, [("GET", link.ENDPOINT, None)])

    def task(self, state="done"):
        from desktop.session import Session
        from workbench import preferences, questions

        src = self.base / "Demo"
        src.mkdir()
        key = self.app.submit(
            {"root": str(src), "goal": "Оценка", "mode": "analysis", "route": "cli"}
        )
        task = self.app.store.get(key)
        task.update(state=state, result="OK")
        if state == "blocked":
            questions.pending(
                task,
                questions.normalized(
                    [{"question": "День?", "options": ["Вчера", "Сегодня"]}]
                ),
            )
        self.app.store.save(task, "result", "end")
        preferences.navigate(
            self.app.store, {"revision": 0, "action": "add", "root": str(src)}
        )
        preferences.navigate(
            self.app.store, {"revision": 1, "action": "open", "id": key}
        )
        client = Session(link.Local(self.home))
        frame = client.act({"op": "sync"})
        self.assertEqual(frame["current"]["id"], key)
        self.assertEqual(frame["tasks"][0]["projectName"], "Demo")
        self.assertTrue(client.act({"op": "sync"})["idle"])
        result = {"address": frame["current"]["address"], "revision": task["revision"]}
        return client, frame, result

    def test_follow_up_only_once_and_shared_draft(self):
        session, frame, dest = self.task()
        other = link.Local(self.home)
        saved = session.act(dict(dest, op="save", body="Вчера", draftRevision=0))
        self.assertEqual(other.call("draft", address=dest["address"])["body"], "Вчера")
        sent = dict(dest, op="send", body="Сегодня", draftRevision=saved["revision"])
        self.assertTrue(session.act(sent)["accepted"])
        with self.assertRaises(link.Refused):
            session.act(sent)
        update = session.act({"op": "sync"})
        self.assertEqual(update["current"]["queued"], ["Сегодня"])
        self.assertEqual(len(update["events"]["items"]), 1)
        self.assertEqual(other.call("draft", address=dest["address"])["body"], "")
        self.assertNotIn("root", frame["tasks"][0])

    def test_draft_conflict_and_question_identity(self):
        session, frame, dest = self.task("blocked")
        reply = json.dumps([{"choices": [1], "text": "Утром"}])
        external = link.Local(self.home)
        external.call(
            "draft", address=dest["address"], revision=0, body=reply, request="external"
        )
        with self.assertRaises(link.Refused):
            session.act(dict(dest, op="send", body=reply, draftRevision=0))
        with self.assertRaises(link.Refused):
            session.act(
                dict(
                    dest,
                    op="send",
                    address=dest["address"] + "x",
                    body=reply,
                    draftRevision=1,
                )
            )
        self.assertTrue(
            session.act(dict(dest, op="send", body=reply, draftRevision=1))["accepted"]
        )
        key = frame["current"]["id"]
        task = self.app.store.get(key)
        self.assertIn("Сегодня", task["decisions"][-1])
        self.assertIn("Утром", task["decisions"][-1])
        self.assertFalse(task.get("question"))

    def test_settings_and_new_chat_keep_project_admission(self):
        session, frame, _ = self.task()
        project = frame["projects"][0]["key"]
        updated = session.act(
            {"op": "settings", "language": "en", "scale": 150, "revision": 0}
        )
        self.assertEqual(updated["settings"]["scale"], 150)
        new = session.act({"op": "compose", "key": project})["current"]
        result = session.act(
            {
                "op": "send",
                "body": "Когда?",
                "address": new["address"],
                "revision": new["revision"],
                "draftRevision": 0,
            }
        )
        item = self.app.store.get(result["created"])
        self.assertEqual(
            (item["goal"], item["mode"], item["route"]), ("Когда?", "analysis", "cli")
        )
        self.assertTrue(item["withoutSpec"])
        (self.home / "policy.json").write_text('{"requireSpec":true}', "utf8")
        with self.assertRaises(link.Refused):
            session.act({"op": "compose", "key": project})

    def test_lost_reply_is_never_replayed(self):
        from unittest.mock import Mock

        client, _frame, dest = self.task()
        original = client.call

        def lose(method, **payload):
            result = original(method, **payload)
            if method == "message":
                raise OSError("channel lost")
            return result

        client.call = Mock(side_effect=lose)
        with self.assertRaises(OSError):
            client.act(dict(dest, op="send", body="Question", draftRevision=0))
        self.assertTrue(client.act(dict(dest, op="draft"))["unknown"])
        self.assertEqual(client.act({"op": "sync"})["current"]["queued"], ["Question"])

    def test_burst_overflow_and_previous_page(self):
        session, frame, _ = self.task()
        key = frame["current"]["id"]
        task = self.app.store.get(key)
        for i in range(84):
            self.app.store.save(task, "read", f"Entry {i}")
        view = session.act({"op": "sync"})
        items = view["events"]["items"]
        self.assertTrue(view["reset"])
        self.assertEqual(len(items), 60)
        self.assertEqual(items[-1]["text"], "Entry 83")
        first = session.act(
            {
                "op": "events",
                "address": view["current"]["address"],
                "revision": view["current"]["revision"],
                "before": items[0]["n"],
            }
        )
        self.assertEqual(first["items"][-1]["text"], "Entry 23")
        self.assertFalse(first["more"])
        self.assertTrue(session.act({"op": "sync"})["idle"])

    def test_new_chat_rejects_unconfirmed_external_recipient_or_direct_access(self):
        session, frame, _ = self.task()
        key = frame["projects"][0]["key"]
        for connection, route in (
            ("gigacode", "auto"),
            ("manual", "manual"),
            ("qwen", "cli"),
            ("codex", "cli"),
        ):
            session.settings.update(connectionId=connection, route=route)
            with self.assertRaises(link.Refused):
                session.act({"op": "compose", "key": key})
        self.assertEqual(session.task["id"], frame["current"]["id"])

    def test_scale_does_not_invalidate_own_new_chat(self):
        session, frame, _ = self.task()
        key = frame["projects"][0]["key"]
        new = session.act({"op": "compose", "key": key})["current"]
        address = new["address"]
        session.act(
            {
                "op": "save",
                "body": "Вопрос",
                "address": address,
                "revision": new["revision"],
                "draftRevision": 0,
            }
        )
        changed = session.act(
            {"op": "settings", "language": "en", "scale": 125, "revision": 0}
        )
        self.assertEqual(changed["current"]["address"], address)
        self.assertEqual(changed["words"]["send"], "Send")
        self.assertTrue(
            session.act(
                {
                    "op": "send",
                    "body": "Вопрос",
                    "address": address,
                    "revision": changed["current"]["revision"],
                    "draftRevision": 1,
                }
            )["accepted"]
        )

    def test_receipt_requires_an_explicit_clear_and_original_revision(self):
        session, _frame, dest = self.task()
        external = link.Local(self.home)

        def save(body, revision=0):
            return external.call(
                "draft",
                address=dest["address"],
                revision=revision,
                body=body,
                request="pending-send-" + secrets.token_hex(16),
            )

        save("Первое")
        self.assertTrue(session.act(dict(dest, op="draft"))["unknown"])
        with self.assertRaises(link.Refused):
            session.act(dict(dest, op="send", body="Первое", draftRevision=1))
        save("Второе", 1)
        with self.assertRaises(link.Refused):
            session.act(dict(dest, op="resolve", draftRevision=1))
        self.assertEqual(session.act(dict(dest, op="draft"))["body"], "Второе")
        session.act(dict(dest, op="resolve", draftRevision=2))
        self.assertEqual(session.act(dict(dest, op="draft"))["body"], "")
        self.assertEqual(session.task["queued"], [])

    def test_marker_shape(self):
        for port, token in (
            (True, self.srv.token),
            (70000, self.srv.token),
            (80, "invalid"),
        ):
            self.marker.write_text(json.dumps({"port": port, "token": token}), "utf-8")
            with self.assertRaises(link.Offline):
                link.Local(self.home)
