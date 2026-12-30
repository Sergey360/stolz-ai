"""DC04–DC05: single-use decisions, shutdown barriers and local completion receipts."""

import json
import secrets
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

from desktop.session import StopControl
from workbench import conversation, questions, resources, service_owner, service_shutdown
from workbench.desktop_link import ENDPOINT, Local, Refused, Offline
from workbench.engine import Engine
from workbench.paths import Block, digest
from workbench.server import Server
from workbench.store import schema_level


def proposal(app):
    return {"profile": app.store.setting("profileId")}


def confirm(app, offer):
    return dict(proposal(app), ticket=offer["ticket"], interrupt=offer["busy"], confirmed=True)


def stop(app):
    # Test the service transition without starting an extra HTTP server.
    with Server(app) as srv, patch.object(srv, "shutdown"):
        offer = srv.decisions.choose(srv, proposal(app))
        srv.decisions.choose(srv, confirm(app, offer))
        return offer


class ServiceControl(unittest.TestCase):
    def setUp(self):
        area = self.enterContext(tempfile.TemporaryDirectory())
        self.base = Path(area).resolve()
        self.enterContext(patch.object(resources, "DIRECTORY", self.base / "leases"))
        self.home = self.base / "state"
        self.root = self.base / "site"
        self.root.mkdir()
        self.job = dict(root=str(self.root), goal="Synthetic question", mode="analysis", route="cli")

    def test_decision_is_owner_work_and_time_specific(self):
        with closing(Engine(self.home)) as app, Server(app) as srv:
            decide = srv.decisions.choose
            ask = proposal(app)
            idle = decide(srv, ask)
            self.assertFalse(idle["busy"])
            key = app.submit(self.job)
            with self.assertRaises(Block):
                decide(srv, confirm(app, idle))
            first = decide(srv, ask)
            self.assertEqual(first["counts"]["waiting"], 1)
            self.assertNotIn(key, str(first))
            app.control(key, "cancel")
            app.submit(self.job)
            with self.assertRaises(Block):
                decide(srv, confirm(app, first))
            with self.assertRaises(Block):
                decide(srv, dict(profile="another"))
            expired = confirm(app, decide(srv, ask))
            with patch.object(time, "monotonic", return_value=time.monotonic() + 180):
                with self.assertRaises(Block):
                    decide(srv, expired)
            wrong = confirm(app, decide(srv, ask))
            with self.assertRaises(Block):
                decide(srv, dict(wrong, interrupt=False))
            with self.assertRaises(Block):
                decide(srv, wrong)
            other = service_shutdown.Decisions()
            with self.assertRaises(Block):
                other.choose(srv, confirm(app, decide(srv, ask)))
            with self.assertRaises(Block):
                app.shutdown_idle()
            self.assertFalse(app.shutdown.is_set())
            with app.admission():
                fresh = confirm(app, decide(srv, ask))
            with app.admission(), self.assertRaises(Block):
                decide(srv, fresh)
            self.assertFalse(app.closing)

    def test_successive_sends_with_identical_counts_invalidate_decision(self):
        with closing(Engine(self.home)) as app, Server(app) as srv:
            decide, ask = srv.decisions.choose, proposal(app)
            task = app.store.get(app.submit(self.job))
            task.update(state="running", worker="same",
                        turn=dict(step=1, phase="sending", at=100.0, role="author"))
            app.store.save(task)
            for change in (dict(step=2), dict(role="repair"), dict(at=120.0)):
                before = decide(srv, ask)
                task["turn"].update(change)
                app.store.save(task)
                self.assertEqual(before["counts"], decide(srv, ask)["counts"])
                with self.assertRaises(Block):
                    decide(srv, confirm(app, before))
                self.assertFalse(app.shutdown.is_set())

    def test_busy_restart_holds_queue_question_and_uncertain_message(self):
        with closing(Engine(self.home)) as app:
            queue, waiting, sending = (app.submit(self.job) for _ in range(3))
            task = app.store.get(waiting)
            questions.pending(task, questions.normalized([{"question": "Next?", "options": ["A", "B"]}]))
            task.update(state="blocked")
            question = task["question"]["id"]
            app.store.save(task)
            token = secrets.token_hex(16)
            job = app.store.get(sending)
            job.update(state="running", delivery=dict(phase="sending", tokens=[token]))
            with app.store.db as db:
                db.execute("INSERT INTO inbox(token,id,node,rev,payload,state,at) VALUES (?,?,?,?,?,?,?)",
                           (token, sending, "", 1, "Hello", "sending", time.time()))
            app.store.save(job)
            card = stop(app)
            self.assertEqual(card["counts"]["messages"], 1)
            self.assertTrue(app.shutdown.is_set())
            self.assertEqual(schema_level(app.store.db), 14)
            with self.assertRaises(Block):
                app.submit(self.job)
        with closing(Engine(self.home)) as again:
            self.assertEqual(again.store.get(queue)["state"], "paused")
            self.assertEqual(again.store.get(waiting)["question"]["id"], question)
            self.assertFalse(again.store.get(waiting)["question"]["auto"])
            self.assertEqual(conversation.find(again.store, token)["state"], "uncertain")
            self.assertEqual(again.store.get(sending)["state"], "blocked")
            self.assertFalse(again.store.setting(service_shutdown.BARRIER))
            self.assertFalse(again.store.all("queued"))
            again.control(queue, "resume")
            self.assertEqual(again.store.get(queue)["state"], "queued")

    def test_lost_reply_is_checked_but_never_replayed(self):
        from unittest.mock import Mock

        client = Mock(home=self.home)
        key = secrets.token_hex(24)
        client.call.side_effect = [dict(ticket=key, busy=True, counts={}), Offline()]
        channel = StopControl(client)
        self.assertNotIn("ticket", channel.act({"op": "preview-stop", "profile": "owner"}))
        confirm_stop = {"op": "confirm-stop", "interrupt": True}
        with patch.object(service_owner, "completed", return_value=True) as read:
            self.assertTrue(channel.act(confirm_stop)["stopped"])
            read.assert_called_once_with(self.home, digest(key))
            with self.assertRaises(Refused):
                channel.act(confirm_stop)
            self.assertTrue(channel.act({"op": "check-stop"})["stopped"])
        self.assertEqual(client.call.call_count, 2)

    @contextmanager
    def serving(self):
        owners = []

        def capture(app):
            owners.append(Server(app))
            return owners[-1]

        with patch("workbench.server.Server", capture), ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(service_owner.launch, self.home, None, {},
                                 window=True, expected="", no_browser=True)
            until = time.monotonic() + 12
            while not (self.home / "service.json").is_file():
                if result.done():
                    result.result()
                    self.fail("service disappeared")
                if time.monotonic() > until:
                    self.fail("service registration")
                time.sleep(0.02)
            try:
                yield Local(self.home), result
            finally:
                if not result.done() and owners:
                    owners[0].shutdown()
                result.result(14)

    def test_web_cannot_use_stop_control_and_idle_keeps_schema(self):
        with closing(Engine(self.home)) as app:
            original = schema_level(app.store.db)
            selector = proposal(app)
        with self.serving() as (client, result):
            port, token = client.owner
            for origin in (None, f"http://127.0.0.1:{port}"):
                with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
                    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
                    if origin:
                        headers["Origin"] = origin
                    conn.request("POST", "/api/desktop-power", json.dumps(selector).encode(), headers)
                    self.assertEqual(conn.getresponse().status, 403)
            control = StopControl(client)
            self.assertFalse(control.act(dict(op="preview-stop", **selector))["busy"])
            ack = control.act(dict(op="confirm-stop", interrupt=False))
            result.result(8)
            self.assertTrue(ack["stopped"] or control.act({"op": "check-stop"})["stopped"])
        with closing(Engine(self.home)) as app:
            self.assertEqual(schema_level(app.store.db), original)

    def test_valid_view_session_cannot_request_a_stop_even_after_handshake(self):
        with closing(Engine(self.home)) as app, Server(app) as srv:
            view = secrets.token_urlsafe(32)
            srv.windows.sessions[view] = time.monotonic() + 30
            self.assertTrue(srv.windows.authorized(view))
            with ThreadPoolExecutor(max_workers=1) as pool:
                peer = pool.submit(srv.serve_forever)
                try:
                    with closing(HTTPConnection("127.0.0.1", srv.server_port, timeout=4)) as conn:
                        conn.request("GET", ENDPOINT, headers={"X-Stolz-Nonce": secrets.token_hex(32)})
                        handshake = conn.getresponse()
                        self.assertEqual(handshake.status, 200)
                        handshake.read()
                        conn.request("POST", "/api/desktop-power", json.dumps(proposal(app)).encode(),
                                     {"Content-Type": "application/json", "Authorization": "Bearer " + view})
                        self.assertEqual(conn.getresponse().status, 403)
                    self.assertFalse(srv.decisions.offers)
                finally:
                    srv.shutdown()
                    peer.result(5)

    def test_no_success_until_writer_finishes_and_lease_is_released(self):
        with closing(Engine(self.home)) as app:
            key = app.submit(self.job)
            selector = proposal(app)
        started, release = threading.Event(), threading.Event()

        def slow_writer(engine, task, locks, manual=None):
            started.set()
            try:
                engine.shutdown.wait(10)
                release.wait(10)
                with engine.store.mutex:
                    task.update(state="queued", reason="Stopped after writing")
                    engine.store.save(task)
                    engine.active.pop(task["id"])
            finally:
                resources.release(locks, keep=False)

        with patch.object(Engine, "_execute", slow_writer), self.serving() as (client, result):
            self.assertTrue(started.wait(6))
            control = StopControl(client)
            card = control.act(dict(op="preview-stop", **selector))
            self.assertEqual(card["counts"]["running"], 1)
            try:
                self.assertFalse(control.act(dict(op="confirm-stop", interrupt=True))["stopped"])
                self.assertFalse(result.done())
                with self.assertRaises(Block):
                    service_owner.acquire(self.home)
            finally:
                release.set()
            result.result(12)
            self.assertTrue(control.act({"op": "check-stop"})["stopped"])
        with closing(Engine(self.home)) as app:
            self.assertEqual(app.store.get(key)["state"], "paused")

    def test_no_marker_alone_and_stale_receipt_are_not_success(self):
        home = self.home
        home.mkdir()
        self.assertFalse(service_owner.completed(home, "wanted"))
        service_owner.publish(home / "service.stopped", None, {"receipt": "old"})
        self.assertFalse(service_owner.completed(home, "wanted"))
        with closing(service_owner.acquire(home)):
            self.assertFalse(service_owner.completed(home, "old"))
