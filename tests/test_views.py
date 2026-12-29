"""Window destinations and multi-client regressions in disposable profiles."""

import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from workbench import preferences, views
from workbench.engine import Engine
from workbench.profile import create
from workbench.runner import Block
from workbench.server import Server, api


class WindowsCase(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        # A question can outlive its engine. Keep its ownership in this fixture
        # even when the OS reuses an inode for the next temporary project.
        self.enterContext(patch("workbench.resources.DIRECTORY", self.directory / "owners"))
        self.app = Engine(self.directory / "profile")
        self.addCleanup(self.app.close)
        self.store = self.app.store
        self.srv = Server(self.app)
        self.addCleanup(self.srv.server_close)
        self.project = self.directory / "one" / "Example"
        self.other = self.directory / "two" / "Example"
        for root in (self.project, self.other):
            root.mkdir(parents=True)
        self.first = self.create(self.project)
        self.second = self.create(self.other)
        self.project_key = views.key_for(self.store.cards([self.first["id"]])[0])
        self.picker = dict(views.base(self.store), kind="picker")
        self.group = dict(self.picker, kind="project", project=self.project_key)
        self.task = dict(self.group, kind="task", id=self.first["id"])

    def create(self, directory):
        task = create(
            self.app.home,
            {
                "root": str(directory),
                "mode": "analysis",
                "route": "manual",
                "goal": "Prices",
            },
        )
        self.store.save(task)
        return task

    def request(self, method, **data):
        return api(self.srv, method, data)

    def resolve(self, target):
        return self.request("view-resolve", target=target)


class Addresses(WindowsCase):
    def test_exact_target_before_snapshot(self):
        cursor = self.store.cursor()
        self.assertEqual(self.request("workspace")["windowProtocol"], 1)
        self.assertEqual(self.resolve(self.picker), {"target": self.picker})
        self.assertEqual(self.resolve(self.task), {"target": self.task})
        self.assertEqual(
            self.request("workspace", id=self.task["id"], windowView=self.task)[
                "current"
            ]["id"],
            self.task["id"],
        )
        self.assertEqual(
            [x["id"] for x in self.resolve(self.group)["items"]], [self.first["id"]]
        )
        for bad in (
            dict(self.task, id=self.second["id"]),
            dict(self.task, v=True),
            dict(self.task, instance="a" * 32),
            dict(self.task, profile="b" * 32),
            dict(self.task, node="c" * 32),
            dict(self.picker, root=str(self.project)),
            dict(self.group, project=self.group["project"][:32]),
            dict(self.task, kind=[]),
            dict(self.task, event="f" * 32),
            None,
        ):
            with (
                self.subTest(target=bad),
                self.assertRaisesRegex(Block, views.UNAVAILABLE),
            ):
                self.resolve(bad)
        with self.assertRaises(Block):
            self.request("workspace", id=self.second["id"], windowView=self.task)
        self.assertEqual(self.store.cursor(), cursor)

    def test_same_project_multiple_branches_and_empty_project(self):
        for name in ("red", "blue"):
            task = self.create(self.other)
            task["feature"] = {
                "source": str(self.project),
                "sourceId": self.first["root_id"],
                "branch": name,
            }
            self.store.save(task)
        rows = self.resolve(self.group)["items"]
        self.assertEqual({row.get("branch") for row in rows}, {None, "red", "blue"})
        root = self.directory / "empty"
        root.mkdir()
        nav = preferences.navigate(
            self.store, {"action": "add", "revision": 0, "root": str(root)}
        )
        empty = dict(self.group, project=nav["added"])
        self.assertEqual(self.resolve(empty)["items"], [])
        preferences.navigate(
            self.store,
            {"action": "hidden", "revision": 1, "key": nav["added"], "value": True},
        )
        with self.assertRaises(Block):
            self.resolve(empty)

    def test_node_parent_event_and_removal(self):
        node = uuid.uuid4().hex
        dest = dict(self.task, kind="stage", node=node)
        self.first.update(state="review", plan={"items": [{"id": node}]}, focus=node)
        self.store.save(self.first)
        event = self.store.cards([self.first["id"]])[0]["attention"]
        self.assertEqual(
            self.resolve(dict(dest, event=event))["target"]["event"], event
        )
        self.assertFalse(self.store.cards([self.first["id"]])[0]["seen"])
        with self.assertRaises(Block):
            self.resolve(dict(self.task, event=event))
        with self.assertRaises(Block):
            self.resolve(dict(dest, node="1" * 32))
        self.first.update(focus="", plan={"items": [], "retired": [{"id": node}]})
        self.store.save(self.first)
        with self.assertRaises(Block):
            self.resolve(dest)
        self.store.remove(self.first)
        with self.assertRaises(Block):
            self.resolve(self.task)

    def test_profile_and_replaced_directory(self):
        app = Engine(self.directory / "second-profile")
        self.addCleanup(app.close)
        with self.assertRaises(Block):
            views.check(app.store, self.picker)
        self.project.rename(self.project.with_name("former"))
        self.project.mkdir()
        for target in self.group, self.task:
            with self.assertRaises(Block):
                self.resolve(target)

    def test_common_window_numbers_never_change_jobs(self):
        cursor = self.store.cursor()
        with ThreadPoolExecutor(max_workers=4) as pool:
            labels = list(pool.map(lambda _: self.request("view-register"), range(12)))
        self.assertEqual(sorted(row["number"] for row in labels), list(range(1, 13)))
        self.assertTrue(all(row["instance"] == self.store.epoch for row in labels))
        self.assertEqual(self.store.cursor(), cursor)


class Decisions(WindowsCase):
    def ask(self):
        from .project import fixture, structured_gate, verify_gate

        self.enterContext(structured_gate())
        self.enterContext(verify_gate())
        fixture(self.project)
        key = self.app.submit(
            {
                "root": str(self.project),
                "mode": "analysis",
                "route": "manual",
                "goal": "Prices",
                "change": "add-prices",
            }
        )
        self.app.drive(key, {"op": "ask", "text": "Which date?"})
        task = self.store.get(key)
        return {
            "id": key,
            "op": "answer",
            "node": "",
            "revision": task["revision"],
            "generation": task["generation"],
            "expected": task["question"]["id"],
            "answerToken": uuid.uuid4().hex,
            "text": [{"text": "Today"}],
        }

    def status(self, a):
        return self.request(
            "answer-status",
            id=a["id"],
            node=a["node"],
            token=a["answerToken"],
            expected=a["expected"],
        )["accepted"]

    def test_decision_is_atomic_and_addressed(self):
        a = self.ask()
        b = dict(a, text=[{"text": "Tomorrow"}], answerToken=uuid.uuid4().hex)
        self.assertFalse(self.status(a))

        def attempt(answer):
            try:
                self.request("control", **answer)
                return True
            except Block:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = list(pool.map(attempt, (a, b)))
        self.assertEqual(sum(result), 1)
        winner, loser = (a, b) if result[0] else (b, a)
        self.assertTrue(self.status(winner))
        self.assertFalse(self.status(loser))
        self.assertTrue(attempt(winner))
        self.assertFalse(attempt(dict(winner, text=loser["text"])))
        self.assertFalse(attempt(dict(winner, generation=999)))
        with self.assertRaises(Block):
            self.status(dict(winner, id=self.first["id"]))
        saved = self.store.get(a["id"])
        self.assertEqual(len(saved["decisions"]), 1)
        with self.assertRaises(Block):
            self.request(
                "draft",
                address="task:{}::{}".format(a["id"], a["expected"]),
                revision=0,
                body="Late",
                request="test",
            )
        self.store.remove(saved)
        self.assertFalse(self.status(winner))

    def test_failed_answer_leaves_no_receipt(self):
        a = self.ask()
        with self.assertRaises(Block):
            self.request("control", **dict(a, text=[]))
        self.assertFalse(self.status(a))
        self.assertEqual(self.store.get(a["id"])["question"]["id"], a["expected"])

    def test_new_restrictions_fence_old_editor(self):
        import json

        (self.app.home / "policy.json").write_text(
            json.dumps({"allowedRoots": [str(self.other)]}), "utf-8"
        )
        with self.assertRaises(Block):
            self.request("workspace", id=self.task["id"], windowView=self.task)
        with self.assertRaises(Block):
            self.request(
                "draft",
                address="task:{}::chat".format(self.task["id"]),
                revision=0,
                body="Paused",
                request="local",
            )
        with self.assertRaises(Block):
            self.request(
                "message",
                id=self.task["id"],
                revision=1,
                token=uuid.uuid4().hex,
                text="Must stay local",
            )


class RefusedPost(unittest.TestCase):
    def test_denial_precedes_bounded_discard(self):
        from http.client import HTTPMessage
        from io import BytesIO
        from unittest.mock import Mock, patch

        from workbench.server import Handler
        for lengths, chunked, elapsed, consumed in (
            (["2"], False, 0.0, 2),
            (["2"], False, 0.2, 0),
            (["2", "2"], False, 0.0, 0),
            (["2"], True, 0.0, 0),
            (["800001"], False, 0.0, 0),
            (["invalid"], False, 0.0, 0),
            ([], False, 0.0, 0),
        ):
            with self.subTest(lengths=lengths, chunked=chunked, elapsed=elapsed):
                handler = object.__new__(Handler)
                handler.headers = HTTPMessage()
                for size in lengths:
                    handler.headers["Content-Length"] = size
                if chunked:
                    handler.headers["Transfer-Encoding"] = "chunked"
                handler.connection = Mock()
                handler.rfile = BytesIO(b"{}extra")
                replies = []
                handler.send = lambda code, *_: replies.append((code, handler.rfile.tell()))
                with patch("workbench.server.time") as clock:
                    clock.monotonic.side_effect = [1.0, 1.0 + elapsed]
                    handler.deny_unread()
                self.assertEqual(replies, [(403, 0)])
                self.assertTrue(handler.close_connection)
                self.assertEqual(handler.rfile.tell(), consumed)


class Exchange(WindowsCase):
    def setUp(self):
        super().setUp()
        import threading

        worker = threading.Thread(
            target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}
        )
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(self.srv.shutdown)

    def post(self, path, body, *, token=None, origin=True, host=None, form=False):
        from http.client import HTTPConnection
        from json import dumps

        conn = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=4)
        headers = {
            "Content-Type": "application/x-www-form-urlencoded"
            if form
            else "application/json"
        }
        if origin:
            headers["Origin"] = self.srv.origin if origin is True else origin
        if host:
            headers["Host"] = host
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            conn.request("POST", path, body if form else dumps(body), headers)
            reply = conn.getresponse()
            self.assertEqual(reply.getheader("Cache-Control"), "no-store")
            self.assertIsNone(reply.getheader("Location"))
            return reply.status, reply.read()
        finally:
            conn.close()

    def call(self, endpoint, data, *, token=None, status=200):
        from json import loads

        code, result = self.post(
            "/api/" + endpoint, data, token=token or self.srv.token
        )
        self.assertEqual(code, status)
        return loads(result)

    def ticket(self):
        attempt = uuid.uuid4().hex
        issued = self.call("view-issue", {"target": self.task, "attempt": attempt})
        return {"attempt": attempt}, "attempt=" + attempt + "&ticket=" + issued[
            "ticket"
        ]

    def redeem(self, body, **headers):
        return self.post("/_stolz/open", body, form=True, **headers)

    def test_studio_grant_is_bound_to_desktop_instance_and_consumed_once(self):
        from unittest.mock import patch

        self.call("desktop-studio", {}, status=403)
        self.assertEqual(self.post("/api/desktop-studio", {}, token=self.srv.token, origin=False)[0], 403)
        ticket = self.srv.windows.issue_studio()
        self.call("ping", {}, token=ticket, status=403)
        self.call("view-studio", {}, token=self.srv.token, status=400)
        with self.assertRaises(Block):
            views.Windows().exchange(self.store, "view-studio", {}, ticket)
        for origin in (False, "null", "http://example.invalid"):
            self.assertEqual(self.post("/api/view-studio", {}, token=ticket, origin=origin)[0], 403)
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(
                lambda _: self.post("/api/view-studio", {}, token=ticket), range(2)
            ))
        self.assertEqual(sorted(code for code, _ in outcomes), [200, 400])
        import json
        child = json.loads(next(body for code, body in outcomes if code == 200))["child"]
        self.assertNotIn(child, (ticket, self.srv.token))
        self.assertIn("version", self.call("ping", {}, token=child))
        self.call("view-studio", {}, token=ticket, status=400)
        self.call("desktop-studio", {}, token=child, status=403)
        expired = self.srv.windows.issue_studio()
        with patch.object(views, "time") as clock:
            clock.monotonic.return_value = float("inf")
            self.call("view-studio", {}, token=expired, status=400)

    def test_scoped_form_and_new_client(self):
        import re

        data, body = self.ticket()
        for headers in (
            {"origin": False},
            {"origin": "null"},
            {"origin": "http://localhost:80"},
            {"host": "example.invalid"},
            {"token": self.srv.token},
        ):
            self.assertEqual(self.redeem(body, **headers)[0], 403)
        self.assertEqual(self.redeem(body + "&extra=1")[0], 403)
        self.assertEqual(self.call("view-status", data), {"status": "ready"})
        code, html = self.redeem(body)
        self.assertEqual(code, 200)
        self.assertNotIn(self.srv.token.encode(), html)
        self.assertNotIn(self.task["id"].encode(), html)
        self.assertNotIn(body.encode(), html)
        child = re.search(rb'data-child="(.+?)"', html)[1].decode()
        self.assertEqual(self.redeem(body)[0], 403)
        self.call("workspace", {}, token=child, status=403)
        self.call("view-confirm", data, token=self.srv.token, status=400)
        self.call(
            "view-confirm", {"attempt": uuid.uuid4().hex}, token=child, status=400
        )
        self.assertEqual(
            self.call("view-confirm", data, token=child)["target"], self.task
        )
        self.call("view-confirm", data, token=child, status=400)
        self.call("view-status", data, token=child, status=400)
        self.assertEqual(self.call("view-cancel", data), {"status": "opened"})
        self.assertEqual(
            self.call("workspace", {}, token=child)["profile"], self.task["profile"]
        )
        self.assertEqual(
            self.post("/api/view-status", data, token=self.srv.token, origin=False)[0],
            403,
        )
        self.call("desktop-feed", {}, token=child, status=403)

    def test_atomic_consumption_revoke_and_expiry(self):
        import re
        from unittest.mock import patch

        data, body = self.ticket()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(self.redeem, (body, body)))
        self.assertEqual(sorted(code for code, _ in outcomes), [200, 403])
        child = next(
            re.search(rb'data-child="(.+?)"', html)[1].decode()
            for code, html in outcomes
            if code == 200
        )
        self.assertEqual(self.call("view-cancel", data)["status"], "cancelled")
        self.call("view-confirm", data, token=child, status=400)
        self.call("ping", {}, token=child, status=403)
        data, body = self.ticket()
        self.call("view-cancel", data)
        self.assertEqual(self.redeem(body)[0], 403)
        data, body = self.ticket()
        with patch.object(views, "time") as clock:
            clock.monotonic.return_value = float("inf")
            self.assertEqual(self.redeem(body)[0], 403)
        self.assertEqual(self.call("view-status", data), {"status": "expired"})

    def test_removed_after_issue(self):
        data, body = self.ticket()
        self.store.remove(self.first)
        self.assertEqual(self.redeem(body)[0], 403)
        self.assertEqual(self.call("view-status", data)["status"], "denied")
        self.assertEqual(self.redeem(body)[0], 403)


class NativePool(WindowsCase):
    def setUp(self):
        super().setUp()
        from desktop.session import WindowPool

        self.calls = []
        self.pool = WindowPool(self)

    def call(self, endpoint, **data):
        from workbench.desktop_link import Refused
        from workbench.workspace import error_code

        self.calls.append(endpoint)
        try:
            return self.request(endpoint, **data)
        except Block as exc:
            raise Refused(error_code(str(exc))) from None

    def send(self, lane, serial, op="sync", *, generation=1, **values):
        return self.pool.act(dict(op=op, channel=[lane, generation, serial], **values))

    def test_single_poll_many_selections_and_late_message(self):
        from workbench.desktop_link import Refused

        preferences.navigate(
            self.store, {"action": "open", "revision": 0, "id": self.second["id"]}
        )
        left = self.send(10, 1, cycle=1)
        right = self.send(20, 1, target=self.task, cycle=1)
        group = self.send(30, 1, target=self.group, cycle=1)
        blank = self.send(40, 1, target=self.picker, cycle=1)
        self.assertEqual(self.calls.count("workspace"), 1)
        self.assertEqual(self.calls.count("desktop-content"), 2)
        self.assertEqual(left["current"]["id"], self.second["id"])
        self.assertEqual(right["current"]["id"], self.first["id"])
        self.assertEqual(group["projectItems"][0]["id"], self.first["id"])
        self.assertIsNone(blank["current"])
        self.assertEqual(
            {f["window"]["number"] for f in (left, right, blank, group)}, {1, 2, 3, 4}
        )
        self.assertEqual(preferences.groups(self.store)["last"], self.second["id"])
        for lane in (10, 20, 30, 40):
            self.assertTrue(self.send(lane, 2, cycle=2)["idle"])
        self.assertEqual(self.calls.count("workspace"), 2)
        self.assertEqual(self.calls.count("desktop-content"), 2)
        self.first.update(state="done", result="Revised")
        self.store.save(self.first)
        first = self.send(10, 3, cycle=3)
        second = self.send(20, 3, cycle=3)
        self.assertEqual(self.calls.count("workspace"), 3)
        self.assertEqual(self.calls.count("desktop-content"), 3)
        self.assertEqual(second["current"]["result"], "Revised")
        self.assertEqual(first["current"]["id"], self.second["id"])
        self.send(20, 4, "close-window")
        with self.assertRaises(Refused):
            self.send(20, 5, "save")
        new = self.send(20, 1, generation=2, target=self.picker)
        self.assertIsNone(new["current"])
        with self.assertRaises(Refused):
            self.send(20, 1, generation=2, target=self.task)
        self.assertEqual(len(self.pool.windows), 4)

    def test_explicit_switch_updates_hint_without_redirecting_open_windows(self):
        self.send(1, 1, target=self.task)
        self.send(2, 1, target=self.picker)
        self.assertFalse(preferences.groups(self.store)["last"])
        selected = self.send(2, 2, "select", id=self.second["id"])
        self.assertEqual(preferences.groups(self.store)["last"], self.second["id"])
        self.assertEqual(selected["current"]["id"], self.second["id"])
        self.assertEqual(self.send(1, 2, force=True)["current"]["id"], self.first["id"])
        self.assertEqual(self.send(3, 1)["current"]["id"], self.second["id"])
        self.send(2, 3, "window-go", target=self.task)
        self.assertEqual(preferences.groups(self.store)["last"], self.first["id"])
        self.assertEqual(
            self.send(3, 2, force=True)["current"]["id"], self.second["id"]
        )

    def test_expired_explicit_view_does_not_restore_last(self):
        preferences.navigate(
            self.store, {"action": "open", "revision": 0, "id": self.second["id"]}
        )
        result = self.send(1, 1, target=dict(self.task, instance="old"))
        self.assertIsNone(result["current"])
        self.assertTrue(result["unavailable"])
        result = self.send(1, 2, "window-go", target=self.task)
        self.assertEqual(result["current"]["id"], self.first["id"])
        self.store.remove(self.first)
        result = self.send(1, 3)
        self.assertIsNone(result["current"])
        self.assertTrue(result["unavailable"])
        self.assertEqual(result["target"]["kind"], "picker")

    def test_only_visible_exact_event_is_read(self):
        from workbench.desktop_link import Refused

        self.first.update(state="done", result="Ready")
        self.store.save(self.first)
        item = self.send(1, 1, target=self.task)["current"]
        self.assertEqual(self.store.attention_counts()["unread"], 1)
        with self.assertRaises(Refused):
            self.send(
                1, 2, "shown", id=item["id"], event=item["event"], address="another"
            )
        self.send(
            1, 3, "shown", id=item["id"], event=item["event"], address=item["address"]
        )
        self.assertEqual(self.store.attention_counts()["unread"], 0)

    def test_stalled_lane_catches_up_after_multiple_ticks(self):
        for lane in (1, 2):
            self.send(lane, 1, target=self.task, cycle=1)
        for turn in (2, 3, 4):
            self.first.update(state="done", result=str(turn))
            self.store.save(self.first)
            self.send(1, turn, cycle=turn)
        resumed = self.send(2, 2, cycle=4)
        self.assertEqual(resumed["current"]["result"], "4")
        self.assertEqual(self.calls.count("workspace"), 4)
        self.assertTrue(resumed["reset"])

    def test_pinned_root_active_child_and_other_preview_are_separate(self):
        from unittest.mock import patch

        from workbench.desktop_link import Refused

        from .project import fixture, structured_gate, verify_gate
        from .test_runtime import agent

        self.enterContext(structured_gate())
        self.enterContext(verify_gate())
        self.enterContext(
            patch("workbench.resources.DIRECTORY", self.directory / "claims")
        )
        self.app.argv = agent("analysis")
        fixture(self.project, 2)
        key = self.app.submit(
            {
                "root": str(self.project),
                "mode": "analysis",
                "route": "cli",
                "change": "add-prices",
                "split": "auto",
                "goal": "Review all prices",
            }
        )
        self.app.drive(key)
        self.app.drive(key)
        record = self.store.get(key)
        active = record["focus"]
        other = record["plan"]["items"][1]["id"]
        root = dict(self.task, id=key)
        left = self.send(1, 1, target=root)["current"]
        right = self.send(2, 1, target=dict(root, kind="stage", node=active))["current"]
        preview = self.send(3, 1, target=dict(root, kind="stage", node=other))[
            "current"
        ]
        self.assertTrue(left["coordinator"])
        self.assertEqual(left["goal"], "Review all prices")
        self.assertEqual(left["address"], f"task:{key}::chat")
        self.assertEqual(right["address"], f"task:{key}:{active}:chat")
        self.assertEqual(preview["focus"], other)
        self.assertEqual(preview["address"], "")
        self.assertNotIn("event", left)
        self.assertNotIn("event", preview)
        self.assertIn("event", right)
        with self.assertRaises(Refused):
            self.send(
                3,
                2,
                "save",
                address="",
                revision=record["revision"],
                body="X",
                draftRevision=0,
            )
        self.assertEqual(self.store.get(key)["focus"], active)

    def test_stale_hidden_project_cannot_receive_an_editor_write(self):
        from workbench.desktop_link import Refused

        nav = preferences.navigate(
            self.store, {"action": "add", "revision": 0, "root": str(self.project)}
        )
        current = self.send(1, 1, target=self.task)["current"]
        preferences.navigate(
            self.store,
            {
                "action": "hidden",
                "revision": nav["revision"],
                "key": self.project_key,
                "value": True,
            },
        )
        with self.assertRaises(Refused):
            self.send(
                1,
                2,
                "save",
                address=current["address"],
                revision=current["revision"],
                body="Unsent",
                draftRevision=0,
            )
        self.assertTrue(self.send(1, 3)["unavailable"])
        self.assertEqual(self.request("draft", address=current["address"])["body"], "")

    def test_browser_cannot_read_the_desktop_slice(self):
        from http.client import HTTPConnection

        from .test_native_window import serve

        with serve(self.srv):
            connection = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=4)
            self.addCleanup(connection.close)
            connection.request(
                "POST",
                "/api/desktop-content",
                b"{}",
                {
                    "Origin": self.srv.origin,
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.srv.token,
                },
            )
            self.assertEqual(connection.getresponse().status, 403)
