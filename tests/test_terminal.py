"""The Stolz operator CLI. Never run a real provider or open a personal profile."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from workbench import VERSION, terminal
from workbench import __main__ as program


def launch(home, *args, data=b"", timeout=15):
    return subprocess.run(
        [
            sys.executable,
            "-IB",
            str(Path(__file__).resolve().parents[1] / "run.py"),
            "--home",
            str(home),
            *args,
        ],
        input=data,
        capture_output=True,
        timeout=timeout,
        check=False,
        encoding=None,
        env={**os.environ, "STOLZ_LANG": "ru"},
    )


def cli(*args, body=b"", location=None):
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(body), encoding="utf-8")),
        redirect_stdout(out),
        redirect_stderr(err),
        patch.dict(os.environ, STOLZ_LANG="ru"),
    ):
        code = terminal.run(*terminal.entry(list(args)), location or program.location)
    return code, out.getvalue(), err.getvalue()


class Offline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "Профиль"

    def test_existing_process_contracts(self):
        for name, result, stdout, stderr in (
            ("--version", 0, VERSION, ""),
            ("profile", 0, str(self.home), ""),
            ("status", 1, "", "Сначала запустите приложение"),
            ("stop", 0, '{"stopped":true,"active":false}', ""),
        ):
            with self.subTest(name=name):
                proc = launch(self.home, name)
                self.assertEqual(
                    (proc.returncode, proc.stdout.decode().strip(), proc.stderr.decode().strip()),
                    (result, stdout, stderr),
                )
        self.assertFalse(self.home.exists())

    def test_existing_payloads_and_command_position(self):
        self.home.mkdir()
        (self.home / "service.json").write_text("{}", encoding="utf-8")
        answer = {"id": "Q", "revision": 7, "answers": [{"text": "ok"}]}
        for argv, data, expected in (
            (["new"], {"goal": "first\nsecond"}, ("new", {"goal": "first\nsecond"})),
            (["show", "task"], {}, ("state", {"id": "task"})),
            (["show", "providers"], {}, ("state", {"id": "providers"})),
            (
                ["answer", "tui"],
                answer,
                (
                    "control",
                    {
                        "id": "tui",
                        "op": "answer",
                        "expected": "Q",
                        "revision": 7,
                        "text": answer["answers"],
                    },
                ),
            ),
        ):
            out = io.StringIO()
            with (
                patch.object(sys, "argv", ["stolz", "--home", str(self.home), *argv]),
                patch.object(sys, "stdin", io.StringIO(json.dumps(data))),
                redirect_stdout(out),
                patch.object(program, "request", return_value={"ok": 1}) as fake,
            ):
                program.run()
            self.assertEqual(fake.call_args.args[1:], expected)
            self.assertEqual(out.getvalue().strip(), '{"ok":1}')
        for args in (
            [],
            ["--home", "task", "start"],
            ["api"],
            ["show", "task"],
            ["--home=tui", "profile"],
            ["--home", "providers", "start"],
        ):
            self.assertIsNone(terminal.entry(args))

    def test_help_completions_are_offline(self):
        def forbidden():
            self.fail("profile consulted")

        for group, op, expected in (
            ("task", [], "проекты"),
            ("task", ["send"], "подзадачу"),
            ("tui", [], "stolz task"),
            ("task", ["watch", "--lang", "en"], "cursor"),
        ):
            code, out, err = cli(group, *op, "--help", location=forbidden)
            self.assertEqual((code, err), (0, ""))
            self.assertIn(expected, out)
        for shell in ("bash", "zsh", "fish", "powershell"):
            code, out, err = cli("task", "completion", shell, location=forbidden)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("--request-id", out)
            self.assertNotIn(str(self.home), out)
        proc = launch(self.home, "task", "answer", "--help")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("question.id", proc.stdout.decode())
        proc = launch(self.home, "providers", "--help")
        self.assertEqual((proc.returncode, proc.stderr), (0, b""))
        self.assertIn("stolz providers --json", proc.stdout.decode())
        self.assertFalse(self.home.exists())

    def test_never_prompt_or_connect_without_request_id(self):
        for args in (["new", "--project", "a" * 64], ["send", "b" * 32], ["answer", "b" * 32]):
            with patch.object(terminal, "invoke") as invoke:
                code, out, err = cli("task", *args, "--stdin", "--json")
                self.assertEqual(code, 2)
                self.assertEqual(
                    json.loads(out),
                    {"schemaVersion": 1, "ok": False, "error": {"code": "request_id"}},
                )
                self.assertIn("--request-id", err)
                invoke.assert_not_called()


class ServiceCase(unittest.TestCase):
    def setUp(self):
        from workbench.engine import Engine
        from workbench.server import Server

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.enterContext(patch("workbench.resources.DIRECTORY", self.root / "leases"))
        self.home = self.root / "Тест"
        self.project = self.root / "Папка"
        self.project.mkdir()
        self.start(Engine, Server)

    def start(self, engine, server):
        from contextlib import ExitStack
        from threading import Thread

        self.session = self.enterContext(ExitStack())

        self.app = engine(self.home)
        self.session.callback(self.app.close)
        self.store = self.app.store
        self.srv = server(self.app)
        self.session.callback(self.srv.server_close)
        self.marker = self.home / "service.json"
        self.marker.write_text(
            json.dumps({"port": self.srv.server_port, "token": self.srv.token}), "utf-8"
        )
        self.marker.chmod(0o600)
        thread = Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.session.callback(thread.join)
        self.session.callback(self.srv.shutdown)

    def restart(self):
        # Stop exactly the resources installed by start(), keep the temporary profile.
        self.session.close()
        self.start(type(self.app), type(self.srv))

    def create(self, **args):
        return self.app.submit(
            dict(
                {
                    "root": str(self.project),
                    "mode": "analysis",
                    "route": "manual",
                    "goal": "Прочитай проект",
                },
                **args,
            )
        )

    def call(self, *args, **kwargs):
        return cli("--home", str(self.home), "task", *args, **kwargs)

    def data(self, *args, code=0, **kwargs):
        status, out, err = self.call(*args, "--json", **kwargs)
        self.assertEqual(status, code, (err, out[:150]))
        self.assertEqual(bool(err), bool(code))
        self.assertEqual(len(out.splitlines()), 1)
        value = json.loads(out)
        self.assertEqual((value["schemaVersion"], value["ok"]), (1, code == 0))
        return value["data"] if not code else value["error"]["code"]


class Reading(ServiceCase):
    def test_all_supported_connections_still_reject_unknown_identifiers(self):
        from workbench.terminal_protocol import Fault, projected

        names = ["gigacode", "codex", "qwen", "claude", *(f"api-{i+1}" for i in range(32))]
        entries = [dict(connection=n, status="found", login=False, running=False, canCheck=False)
                   for n in names]
        listing = dict(version=1, ttl=900, entries=entries)
        self.assertEqual(len(projected("providers", listing)["entries"]), len(names))
        for name in ("api-33", "claude-local", "api-1/secret"):
            entries[-1]["connection"] = name
            with self.assertRaises(Fault):
                projected("providers", listing)

    def test_connections_without_secret_or_client_execution(self):
        self.app.api_steps.profiles.save(dict(name="private-label", model="private-model",
            base="https://models.invalid/v1", auth="memory", credential="secret-test", protocol="chat"))
        record = launch(self.home, "providers", "--json")
        self.assertEqual((record.returncode, record.stderr), (0, b""))
        payload = json.loads(record.stdout)
        self.assertEqual((payload["schemaVersion"], payload["ok"]), (1, True))
        result = payload["data"]
        self.assertIn("api-1", [i["connection"] for i in result["entries"]])
        self.assertIn("claude", [i["connection"] for i in result["entries"]])
        code, out, err = cli("--home", str(self.home), "providers", "--lang", "en")
        self.assertEqual(code, 0, err)
        self.assertIn("Connections", out)
        for label in ("private-label", "models.invalid", "secret-test", "private-model", str(self.home)):
            self.assertNotIn(label, out + json.dumps(result))

    def test_real_process_and_hidden_fields(self):
        from workbench.preferences import navigate

        self.assertEqual(self.data("projects"), {"items": []})
        nav = navigate(self.store, {"revision": 0, "action": "add", "root": str(self.project)})
        key = nav["added"]
        self.assertEqual(self.data("projects")["items"], [{"id": key, "name": self.project.name}])
        self.assertEqual(self.data("list", "--project", key), {"items": []})
        uid = self.create()
        task = self.store.get(uid)
        task.update(
            session="123test-hidden",
            result="Пример\nвторая строка",
            reason="Personal",
            state="review",
        )
        self.store.save(task, "result", "untrusted")
        cursor = self.store.cursor()
        record = launch(self.home, "task", "list", "--project", key, "--json")
        self.assertEqual((record.returncode, record.stderr), (0, b""))
        items = json.loads(record.stdout)["data"]["items"]
        self.assertEqual([x["id"] for x in items], [uid])
        self.assertNotIn(task["goal"], record.stdout.decode())
        self.assertEqual(self.data("list", "--waiting")["items"], [])
        current = self.data("show", uid)
        self.assertEqual(
            (current["state"], current["resultStatus"], current["goal"]),
            ("review", "preliminary", "Прочитай проект"),
        )
        for secret in (
            task["session"],
            task["reason"],
            str(self.project),
            self.srv.token,
            "untrusted",
        ):
            self.assertNotIn(secret, str(current))
        self.assertIn("Предварительный ответ", self.call("show", uid)[1])
        self.assertEqual(self.store.cursor(), cursor)
        navigate(self.store, {"revision": 1, "action": "hidden", "key": key, "value": True})
        self.assertEqual(self.data("list")["items"], [])
        self.assertEqual(self.data("projects")["items"], [])
        self.assertEqual(self.data("show", uid, code=4), "missing")

    def test_missing_and_unknown_ids(self):
        key = self.create()
        self.assertEqual(self.data("show", "0" * 32, code=4), "missing")
        self.assertEqual(self.data("show", key, "--node", "b" * 32, code=4), "missing")
        self.assertEqual(self.data("list", "--project", "a" * 64, code=4), "missing")
        self.assertEqual(self.data("show", "title", code=2), "input")
        self.assertEqual(self.data("list", "--jsonl", code=2), "input")
        self.assertNotIn("unknown_flag", self.call("list", "--unknown_flag")[2])
        self.assertEqual(self.call("show", "1" * 32)[1], "")

    def test_wrong_profile_incompatible_or_ambiguous(self):
        from workbench.desktop_link import Refused
        from workbench.runner import Block

        with patch("workbench.desktop_link.Local.call", side_effect=Refused()):
            self.assertEqual(self.data("list", code=3), "incompatible")
        with patch("workbench.desktop_link.Local.call", return_value={"v": True, "data": {}}):
            self.assertEqual(self.data("list", code=3), "incompatible")
        with patch("workbench.desktop_link.Local.call", side_effect=OSError("SensitiveEndpoint")):
            self.assertNotIn("SensitiveEndpoint", self.call("list")[2])
        with patch("workbench.desktop_link.Local.call") as request:
            self.assertEqual(
                cli("task", "projects", location=lambda: (_ for _ in ()).throw(Block("profile")))[
                    0
                ],
                3,
            )
            request.assert_not_called()
        self.assertEqual(self.call("projects", "--home", str(self.home))[0], 3)
        other = self.root / "wrong"
        other.mkdir()
        marker = other / "service.json"
        marker.write_text(
            json.dumps({"port": self.srv.server_port, "token": self.srv.token}), "utf-8"
        )
        marker.chmod(0o600)
        with patch("workbench.terminal_service.handle") as dispatched:
            status, out, err = cli("--home", str(other), "task", "list")
            self.assertEqual((status, out), (3, ""))
            self.assertIn("stolz start --no-browser", err)
            dispatched.assert_not_called()
        self.marker.unlink()
        self.assertEqual(self.data("list", code=3), "unavailable")

    def test_browser_bearer_is_not_a_terminal(self):
        from http.client import HTTPConnection

        conn = HTTPConnection("127.0.0.1", self.srv.server_port, timeout=4)
        self.addCleanup(conn.close)
        conn.request(
            "POST",
            "/api/terminal",
            b'{"v":1,"op":"projects"}',
            {"Authorization": "Bearer " + self.srv.token, "Content-Type": "application/json"},
        )
        self.assertEqual(conn.getresponse().status, 403)

    def test_page_boundary_and_policy(self):
        from workbench import terminal_service
        from workbench.terminal_protocol import Fault

        ids = {self.create() for _ in range(3)}
        with patch.object(terminal_service, "PAGE", 2):
            self.assertEqual({row["id"] for row in self.data("list")["items"]}, ids)
            client = terminal.Client(str(self.home), None)
            first = client.call("list")
            self.create()
            with self.assertRaisesRegex(Fault, "conflict"):
                client.call("list", offset=2, snapshot=first["snapshot"])
        (self.home / "policy.json").write_text(json.dumps({"disabled": ["read"]}), "utf-8")
        self.assertEqual(self.data("projects", code=6), "policy")

    def test_filtered_page_continues_at_first_unread_card(self):
        from workbench import preferences, terminal_service
        from workbench.terminal_protocol import Fault

        other = self.root / "Other"
        other.mkdir()
        visible = []
        for i in range(7):
            visible.insert(0, self.create(goal=f"Visible {i}"))
            self.create(root=str(other), goal="Different project")
        current = self.store.get(visible[2])
        current["policy"] = "stale"
        self.store.save(current)
        visible.pop(2)
        group = preferences.describe(self.home, str(self.project))["key"]
        client = terminal.Client(str(self.home), None)
        with (
            patch.object(terminal_service, "PAGE", 2),
            patch.object(preferences, "describe", wraps=preferences.describe) as description,
        ):
            page = client.listing("ui-tasks", project=group)
            self.assertEqual([item["id"] for item in page["items"]], visible)
            self.assertLessEqual(description.call_count, 6)
            first = client.call("list", project=group)
            (self.home / "policy.json").write_text(json.dumps({"maxWorkers": 1}), "utf-8")
            with self.assertRaisesRegex(Fault, "conflict"):
                client.call("list", project=group, offset=first["next"], snapshot=first["snapshot"])
            self.assertEqual(client.listing("list", project=group)["items"], [])

    def test_project_page_skips_hidden_projects_without_repeating_prefix(self):
        from workbench import preferences, terminal_service

        expected = []
        version = 0
        for i in range(8):
            folder = self.root / f"Space {i}"
            folder.mkdir()
            nav = preferences.navigate(
                self.store, {"revision": version, "action": "add", "root": str(folder)}
            )
            version = nav["revision"]
            if i % 3 == 1:
                hidden = preferences.navigate(
                    self.store,
                    {"revision": version, "action": "hidden", "key": nav["added"], "value": True},
                )
                version = hidden["revision"]
            else:
                expected.append(nav["added"])
        with (
            patch.object(terminal_service, "PAGE", 2),
            patch.object(preferences, "describe", wraps=preferences.describe) as description,
        ):
            page = self.data("projects")
            self.assertEqual([item["id"] for item in page["items"]], expected)
            self.assertEqual(description.call_count, len(expected) + 2)

    def test_listing_observations_do_not_grant_access_to_a_replaced_folder(self):
        from workbench import preferences

        key = self.create()
        nav = preferences.navigate(
            self.store, {"revision": 0, "action": "add", "root": str(self.project)}
        )
        client = terminal.Client(str(self.home), None)
        self.assertEqual(client.listing("list")["items"][0]["id"], key)
        self.project.rename(self.root / "saved-project")
        self.project.mkdir()
        self.assertEqual(client.listing("list")["items"], [])
        self.assertEqual(self.data("show", key, code=4), "missing")
        self.assertEqual(self.data("list", "--project", nav["added"], code=4), "missing")


class Watching(ServiceCase):
    def events(self, key, *args, expected=5):
        code, out, err = self.call("watch", key, *args, "--timeout", "0.025", "--jsonl")
        self.assertEqual(code, expected, (out[:100], err[:120]))
        values = [json.loads(x) for x in out.splitlines()]
        self.assertTrue(all(v["schemaVersion"] == 1 for v in values))
        self.assertTrue(all(v["data"]["id"] == key and v["data"]["cursor"] for v in values[:-1]))
        self.assertEqual(values[-1]["error"]["id"], key)
        return [v["data"] for v in values[:-1]], values[-1]["error"]["code"]

    def test_interleaving_disconnect_restart_and_loss(self):
        key = self.create()
        other = self.create()
        saved = self.data("show", key)["cursor"]
        task = self.store.get(key)
        self.store.save(task, "step", "content not exported")
        self.store.save(self.store.get(other), "step", "elsewhere")
        self.store.save(task, "result", "not a verified result")
        seen = self.store.cursor()
        events, err = self.events(key, "--after", saved)
        self.assertEqual([x["type"] for x in events], ["step", "result"])
        self.assertNotIn("not exported", str(events))
        self.assertEqual(err, "timeout")
        self.assertEqual(self.store.cursor(), seen)
        self.assertEqual(self.events(other, "--after", saved), ([], "cursor"))
        wrong = saved[:-1] + ("0" if saved[-1] != "0" else "1")
        self.assertEqual(self.events(key, "--after", wrong), ([], "cursor"))
        self.restart()
        resumed = self.events(key, "--after", events[0]["cursor"])
        self.assertEqual(resumed, (events[1:], "timeout"))
        with self.store.db:
            self.store.db.execute("DELETE FROM history WHERE id=? AND kind='step'", (key,))
        self.assertEqual(self.events(key, "--after", saved), ([], "cursor"))
        self.assertEqual(self.events(key, "--after", events[-1]["cursor"]), ([], "cursor"))
        fresh = self.data("show", key)["cursor"]
        self.assertNotEqual(fresh, events[-1]["cursor"])
        self.assertEqual(self.events(key, "--after", fresh), ([], "timeout"))

    def test_paging_and_stage_scoping(self):
        key = self.create()
        task = self.store.get(key)
        node = "4" * 32
        task["plan"] = {"items": [{"id": node, "goal": "Read only", "state": "ready"}]}
        self.store.save(task, "plan", "new child")
        before = self.data("show", key, "--node", node)["cursor"]
        with self.store.db:
            self.store.db.executemany(
                "INSERT INTO history(id,at,kind,message,rev,node) VALUES(?,0,'step','event',1,?)",
                [(key, node)] * 66,
            )
        events, err = self.events(key, "--node", node, "--after", before)
        self.assertEqual(
            (len(events), len({x["cursor"] for x in events}), err), (66, 66, "timeout")
        )
        self.assertTrue(all(x["node"] == node for x in events))
        self.assertEqual(self.events(key, "--after", before), ([], "cursor"))

    def test_interrupt_stops_only_viewer(self):
        key = self.create()
        with patch("workbench.terminal.time.sleep", side_effect=KeyboardInterrupt):
            status, out, err = self.call("watch", key, "--jsonl")
        self.assertEqual(status, 130)
        self.assertNotIn("Traceback", err)
        self.assertEqual(json.loads(out.splitlines()[-1])["error"]["code"], "interrupted")
        self.assertEqual(self.store.get(key)["state"], "manual")

    def test_closed_pipe_in_subprocess(self):
        key = self.create()
        child = subprocess.Popen(
            [
                sys.executable,
                "-IB",
                str(Path(__file__).resolve().parents[1] / "run.py"),
                "--home",
                str(self.home),
                "task",
                "watch",
                key,
                "--jsonl",
                "--timeout",
                "1.5",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with child:
            try:
                child.stdout.close()
                self.assertEqual(child.wait(timeout=10), 0, child.stderr.read().decode()[:200])
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertEqual(self.store.get(key)["state"], "manual")

    @unittest.skipIf(os.name == "nt", "POSIX SIGINT")
    def test_real_interrupt_and_resume(self):
        import select
        import signal

        key = self.create()
        with subprocess.Popen(
            [
                sys.executable,
                "-IB",
                str(Path(__file__).resolve().parents[1] / "run.py"),
                "--home",
                str(self.home),
                "task",
                "watch",
                key,
                "--jsonl",
                "--timeout",
                "8",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ) as child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], 6)[0])
                first = json.loads(child.stdout.readline())["data"]
                child.send_signal(signal.SIGINT)
                output, err = child.communicate(timeout=6)
                self.assertEqual(child.returncode, 130)
                self.assertNotIn(b"Traceback", err)
                self.assertEqual(json.loads(output)["error"]["code"], "interrupted")
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertEqual(self.events(key, "--after", first["cursor"]), ([], "timeout"))
        self.assertEqual(self.store.get(key)["state"], "manual")


class Writing(ServiceCase):
    def setUp(self):
        super().setUp()
        from workbench import preferences

        self.group = preferences.navigate(
            self.store, {"revision": 0, "action": "add", "root": str(self.project)}
        )["added"]
        self.store.setting("workspace", {"route": "manual", "connectionId": "manual"})
        self.goal = "Проверь таблицу\n\nВторая строка"
        self.request = "check-task-20261229"
        self.new = ("new", "--project", self.group, "--stdin", "--request-id", self.request)

    def send(self, key, request, node=""):
        return ("send", key, "--stdin", "--request-id", request) + (
            ("--node", node) if node else ()
        )

    def ask(self):
        from workbench import questions

        key = self.create()
        task = self.store.get(key)
        questions.pending(
            task,
            questions.normalized(
                [
                    {
                        "question": "Что включить?",
                        "options": ["Вчера", "Сегодня"],
                        "multiSelect": True,
                    },
                    {"question": "Пояснение"},
                ]
            ),
        )
        self.store.save(task, "question", task["reason"])
        current = self.data("show", key)
        self.assertEqual(len(current["question"]["items"]), 2)
        self.assertEqual(self.data("list", "--waiting")["items"][0]["id"], key)
        doc = {
            "id": current["question"]["id"],
            "revision": current["revision"],
            "answers": [{"choices": [0, 1]}, {"text": "Первая строка\nВторая"}],
        }
        return key, doc

    @staticmethod
    def encoded(obj):
        return json.dumps(obj, ensure_ascii=False).encode()

    def test_create_send_restart_and_request_identity(self):
        row = self.data(*self.new, body=self.goal.encode())
        self.assertTrue(row["accepted"])
        key = row["id"]
        task = self.store.get(key)
        self.assertEqual(
            (task["goal"], task["state"], task["route"], task["withoutSpec"]),
            (self.goal, "manual", "manual", True),
        )
        first = self.send(key, "send-message-001")
        message = b"\xef\xbb\xbf" + "Привет!\r\nПроверь.".encode()
        sent = self.data(*first, body=message)
        self.assertEqual(sent, {"accepted": True, "operation": "send", "id": key, "node": ""})
        self.restart()
        self.assertEqual(self.data(*self.new, body=self.goal.encode()), row)
        self.assertEqual(len(self.store.all()), 1)
        self.assertEqual(self.data(*first, body=message), sent)
        self.assertEqual(self.data(*first, body=b"Changed", code=5), "conflict")
        self.assertEqual(self.data(*self.send(key, self.request), body=message, code=5), "conflict")
        other = self.create()
        self.assertEqual(self.data(*self.send(other, first[-1]), body=message, code=5), "conflict")
        self.assertEqual(self.data("receipt", first[-1]), sent)
        self.assertEqual(self.data("receipt", "unknown-request", code=5), "unknown")
        self.assertEqual(
            self.store.db.execute("SELECT payload FROM inbox").fetchall(), [("Привет!\nПроверь.",)]
        )
        self.store.remove(self.store.get(key))
        self.assertEqual(self.data("receipt", self.request, code=4), "missing")
        self.assertEqual(self.data(*self.new, body=self.goal.encode(), code=4), "missing")

    def test_transport_lost_after_commit_and_receipt_from_another_process(self):
        from workbench.desktop_link import Local

        actual = Local.call
        key, doc = self.ask()
        answer = ("answer", key, "--stdin", "--request-id", "answer-message-001")
        operations = [
            (answer, self.encoded(doc)),
            (self.send(key, "send-message-002"), self.goal.encode()),
            (self.new, b"Another task"),
        ]
        for argv, body in operations:
            with self.subTest(op=argv[0]):

                def lost(connection, endpoint, expected=argv[0], **data):
                    value = actual(connection, endpoint, **data)
                    if data.get("op") == expected:
                        raise ConnectionResetError("untrusted detail")
                    return value

                with patch.object(Local, "call", lost):
                    self.assertEqual(self.data(*argv, body=body, code=5), "unknown")
                self.restart()
                p = launch(self.home, "task", "receipt", argv[-1], "--json")
                self.assertEqual(p.returncode, 0, p.stderr)
                record = json.loads(p.stdout)["data"]
                self.assertEqual(record["operation"], argv[0])
                self.assertEqual(self.data(*argv, body=body), record)
        self.assertEqual(len(self.store.all()), 2)
        task = self.store.get(key)
        self.assertEqual(len(task["decisions"]), 1)
        self.assertIn("Вчера · Сегодня", task["decisions"][0])
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM inbox").fetchone(), (1,))
        self.assertIsNone(self.data("show", key)["question"])
        self.assertEqual(
            self.data(*answer, body=self.encoded(dict(doc, revision=2)), code=5), "conflict"
        )

    def test_old_question_invalid_choice_and_web_decision(self):
        from workbench.server import api

        key, doc = self.ask()
        args = ("answer", key, "--stdin", "--request-id", self.request)
        self.assertEqual(self.data(*self.send(key, self.request), body=b"Yes", code=6), "question")
        for value in (dict(doc, id="f" * 32), dict(doc, revision=5)):
            self.assertEqual(self.data(*args, body=self.encoded(value), code=5), "conflict")
        self.assertEqual(
            self.data(
                *args,
                body=self.encoded(dict(doc, answers=[{"choices": [5]}, {"text": "ok"}])),
                code=2,
            ),
            "answer",
        )
        self.assertEqual(self.data("receipt", self.request, code=5), "unknown")
        api(
            self.srv,
            "control",
            {
                "op": "answer",
                "id": key,
                "revision": doc["revision"],
                "expected": doc["id"],
                "text": doc["answers"],
                "node": "",
                "generation": 0,
                "answerToken": "b" * 32,
            },
        )
        self.assertEqual(self.data(*args, body=self.encoded(doc), code=5), "conflict")
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)

    def test_receipt_failure_is_a_rollback(self):
        key, doc = self.ask()
        self.store.db.execute("""CREATE TRIGGER reject_receipt BEFORE INSERT ON terminal_requests
            BEGIN SELECT RAISE(ABORT, 'receipt unavailable'); END;""")
        args = ("answer", key, "--stdin", "--request-id", self.request)
        self.assertEqual(self.data(*args, body=self.encoded(doc), code=5), "unknown")
        self.assertEqual(self.store.get(key)["question"]["id"], doc["id"])
        self.assertEqual(
            self.store.db.execute("SELECT count(*) FROM answer_receipts").fetchone(), (0,)
        )
        self.assertEqual(self.data(*self.new, body=b"Try", code=5), "unknown")
        self.assertEqual(len(self.store.all()), 1)
        other = self.create()
        self.assertEqual(self.data(*self.send(other, self.request), body=b"Try", code=5), "unknown")
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM inbox").fetchone(), (0,))
        self.store.db.execute("DROP TRIGGER reject_receipt")
        self.assertTrue(self.data(*args, body=self.encoded(doc))["accepted"])

    def test_input_rejected_before_connection(self):
        key = "a" * 32
        with patch("workbench.desktop_link.Local") as client:
            for body in (b"", b"\xff", b" ", b"bad\0", b"x" * 12001, b"x" * 250000):
                self.data(*self.new, body=body, code=2)
            for body in (b"", b'{"answers":', b'{"id":"a","id":"a"}', b"{}", b"\xfe", b"null"):
                self.data("answer", key, "--stdin", "--request-id", self.request, body=body, code=2)
            client.assert_not_called()
        with patch(
            "workbench.desktop_link.Local.call", return_value={"v": 1, "data": {"receipts": False}}
        ) as req:
            self.assertEqual(self.data(*self.new, body=b"Text", code=3), "incompatible")
            self.assertEqual(req.call_count, 1)
            self.assertEqual(req.call_args.kwargs["op"], "hello")

    def test_profile_controls_and_mandatory_spec(self):
        self.assertEqual(
            self.data(*self.new, "--provider", "codex", body=b"Read", code=6), "manual"
        )
        self.store.setting("workspace", {"route": "auto", "connectionId": "gigacode"})
        self.assertEqual(self.data(*self.new, body=b"Read", code=6), "manual")
        self.store.setting("workspace", {"route": "manual", "connectionId": "manual"})
        rules = self.home / "policy.json"
        rules.write_text(
            json.dumps({"projects": {str(self.project): {"requireSpec": True}}}), "utf-8"
        )
        self.assertEqual(self.data(*self.new, body=b"Read", code=6), "spec")
        rules.write_text(json.dumps({"disabled": ["manual"]}), "utf-8")
        self.assertEqual(self.data(*self.new, body=b"Read", code=6), "policy")
        self.assertFalse(self.store.all())

    def subtree(self):
        from workbench import planning, stages

        key = self.create()
        task = self.store.get(key)
        plan = planning.plan(task)
        entry = {
            "id": "d" * 32,
            "goal": "Ответ дочерней задачи",
            "write": [],
            "attempt": 0,
            "state": "ready",
        }
        plan["items"].extend([entry, dict(entry, id="c" * 32)])
        plan["status"] = "approved"
        stages.switch(task, entry)
        self.store.save(task, "phase", "child")
        return key, entry["id"]

    def test_exact_child_and_coordinator(self):
        key, node = self.subtree()
        child = self.data("show", key, "--node", node)
        self.assertEqual(child["goal"], "Ответ дочерней задачи")
        self.assertEqual(self.data("show", key)["goal"], "Прочитай проект")
        self.assertEqual(
            self.data(*self.send(key, self.request, "c" * 32), body=b"Inactive", code=5), "conflict"
        )
        self.assertEqual(
            self.data(*self.send(self.create(), self.request, node), body=b"Foreign", code=4),
            "missing",
        )
        delivered = self.data(*self.send(key, self.request, node), body=b"Exact")
        self.assertEqual(delivered["node"], node)
        self.assertEqual(
            self.data(*self.send(key, self.request), body=b"Exact", code=5), "conflict"
        )
        self.assertEqual(self.data("show", key, "--node", node)["pending"], 1)
        self.assertEqual(self.data("show", key)["pending"], 0)
        self.data(*self.send(key, "send-to-coordinator"), body=b"Parent")
        self.assertIn("Parent", self.store.get(key)["parent"]["decisions"])
        self.assertNotIn("Parent", self.store.get(key)["decisions"])
        self.assertEqual(
            [x["node"] for x in self.store.history(key) if x["kind"] == "queued"], [node, ""]
        )

    def test_child_question_and_removal(self):
        from workbench import questions, removal

        key, node = self.subtree()
        task = self.store.get(key)
        questions.pending(task, questions.normalized([{"question": "Question?"}]))
        self.store.save(task, "question", task["reason"])
        self.assertIsNone(self.data("show", key)["question"])
        current = self.data("show", key, "--node", node)
        doc = self.encoded(
            {
                "id": current["question"]["id"],
                "revision": current["revision"],
                "answers": [{"text": "OK"}],
            }
        )
        args = ("answer", key, "--stdin", "--request-id", self.request)
        self.assertEqual(self.data(*args, body=doc, code=5), "conflict")
        self.assertEqual(self.data(*args, "--node", node, body=doc)["node"], node)
        task = self.store.get(key)
        removal.forget_stage(self.store, task, task["plan"]["items"][0], True)
        self.assertEqual(self.data("receipt", self.request, code=4), "missing")
        self.assertEqual(
            self.store.db.execute("SELECT COUNT(*) FROM terminal_requests").fetchone()[0], 0
        )
        self.assertEqual(self.data(*args, "--node", node, body=doc, code=4), "missing")

    def test_competing_clients_and_simultaneous_replay(self):
        from concurrent.futures import ThreadPoolExecutor

        from workbench.desktop_link import Local
        from workbench.runner import Block
        from workbench.server import api

        key, doc = self.ask()

        def web():
            try:
                api(
                    self.srv,
                    "control",
                    {
                        "op": "answer",
                        "id": key,
                        "revision": doc["revision"],
                        "expected": doc["id"],
                        "text": doc["answers"],
                        "node": "",
                        "generation": 0,
                        "answerToken": "b" * 32,
                    },
                )
                return True
            except Block:
                return False

        def terminal_reply():
            return "data" in Local(self.home).call(
                "terminal", v=1, op="answer", request=self.request, id=key, node="", value=doc
            )

        def create(_):
            return Local(self.home).call(
                "terminal",
                v=1,
                op="new",
                request="repeat-creation",
                project=self.group,
                provider=None,
                value="New",
            )["data"]

        with ThreadPoolExecutor(max_workers=4) as workers:
            futures = [workers.submit(func) for func in (web, terminal_reply)]
            self.assertEqual(sum(f.result() for f in futures), 1)
            rows = list(workers.map(create, range(4)))
        self.assertEqual(len({r["id"] for r in rows}), 1)
        self.assertEqual(len(self.store.get(key)["decisions"]), 1)
        self.assertEqual(len(self.store.all()), 2)


class Safety(ServiceCase):
    def test_terminal_escapes_multiline_unicode_and_secrets(self):
        uid = self.create()
        row = self.store.get(uid)
        row.update(
            goal="Русский e\u0301 界 😃\n\x1b[31mRED\x1b[0m\x9b33m\x1b]0;Title\x07\x1b]52;c;payload\x1b\\X",
            result="\x1b]8;;https://invalid.example\x07Link\x1b]8;;\x07\n\rFake\x08\x1bPcmd\x1b\\"
            "\u202e\x9d0;INVISIBLE\x9c\u2028\u0085\x00End",
            reason="hidden note",
            session="hidden-session",
            memory=["internal"],
            state="done",
        )
        self.store.save(row, "control", "not for export")
        with patch.dict(os.environ, NO_COLOR="1", TERM="dumb"):
            status, out, err = self.call("show", uid, "--plain", "--no-color")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Русский e\u0301 界 😃", out)
        self.assertIn("Link", out)
        for forbidden in (
            "\x1b",
            "\r",
            "\x08",
            "\x00",
            "\u202e",
            "\u2028",
            "\x9b",
            "payload",
            "Title",
            "https:",
            "cmd",
            "INVISIBLE",
            "hidden",
        ):
            self.assertNotIn(forbidden, out)
        raw = self.call("show", uid, "--json")[1]
        self.assertEqual(len(raw.splitlines()), 1)
        self.assertNotRegex(raw, r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028-\u202e]")
        self.assertEqual(json.loads(raw)["data"]["result"], row["result"])
        row.update(
            result="server " + self.srv.token, goal="Authorization: Bearer synthetic-placeholder"
        )
        self.store.save(row)
        value = self.data("show", uid)
        self.assertEqual((value["goal"], value["result"]), ("[redacted]", "[redacted]"))
        self.assertNotIn(self.srv.token, str(value))

    def test_unknown_response_fields_cannot_escape(self):
        from workbench.desktop_link import Local

        actual = Local.call
        key = self.create()

        def expanded(link, endpoint, **data):
            value = actual(link, endpoint, **data)
            extra = {"nativePending": {"session": "never-display"}, "token": "never-display"}
            value["data"].update(extra)
            if data["op"] == "list":
                value["data"]["items"][0].update(extra)
            return value

        with patch.object(Local, "call", expanded):
            self.assertNotIn("never-display", str(self.data("show", key)))
            self.assertNotIn("never-display", str(self.data("list")))

    def test_tty_unavailable_does_not_read_or_open_anything(self):
        with patch("workbench.desktop_link.Local") as client, patch.dict(os.environ, TERM="dumb"):
            proc = cli("tui", "--no-color")
            self.assertEqual((proc[0], proc[1]), (3, ""))
            self.assertIn("stolz task", proc[2])
            client.assert_not_called()
        with patch.object(sys, "stdin") as stream:
            stream.isatty.return_value = True
            with self.assertRaisesRegex(terminal.Fault, "stdin"):
                terminal.read_input("send")
            stream.buffer.read.assert_not_called()
        status, out, err = self.call("new", "--lang=en", "--project", "f" * 64, "--json")
        self.assertEqual(status, 2)
        self.assertIn("request", err)
        self.assertEqual(json.loads(out)["error"]["code"], "request_id")

    def test_rejected_untrusted_metadata_and_text(self):
        from workbench.desktop_link import Local

        key = self.create()
        with patch(
            "workbench.desktop_link.Local.call", side_effect=ValueError("\x1b]52;c;bad\x07")
        ):
            result = self.call("show", key, "--json")
        self.assertEqual(result[0], 3)
        self.assertNotIn("bad", str(result))
        response = Local(self.home).call(
            "terminal",
            v=1,
            op="send",
            id=key,
            node="",
            request="sensitive-data",
            value=self.srv.token,
        )
        self.assertEqual(response.get("error"), "restricted")
        response = Local(self.home).call(
            "terminal",
            v=1,
            op="send",
            id=key,
            node="",
            request="sensitive-data",
            value="Hello",
            allow=True,
        )
        self.assertEqual(response.get("error"), "input")
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM inbox").fetchone()[0], 0)
