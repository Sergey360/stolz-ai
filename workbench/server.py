"""Loopback HTTP surface. A per-process token is delivered in a URL fragment only."""

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path

from . import VERSION, conversation, planning, service_shutdown, teams, views, window, workspace
from .engine import safe_error
from .features import project_info
from .giga import check_cli_dialog, check_dialog, probe, wire
from .operations import check_snapshot, context
from .profile import policy, route_disabled, validate
from .runner import Block, child_environment, executable

# Only a palette index is public. Task IDs and window numbers stay off the URL.
WINDOW_ICONS = {
    f"/window-{index}.svg": color
    for index, color in enumerate((
        b"#087c67", b"#536fd2", b"#a65921", b"#9154b8", b"#1676a2", b"#bc4679"
    ))
}
PUBLIC = {
    "/": ("index.html", "text/html"),
    **{
        "/" + name + ".js": (name + ".js", "text/javascript")
        for name in (
            "ui",
            "directories",
            "routing",
            "locale",
            "markdown",
            "settings",
            "readiness",
            "bootstrap",
            "api-models",
            "teams",
            "initiatives",
            "initiative_forms",
            "studio",
            "studio-actions",
            "studio-sharing",
            "studio-run",
            "studio-map",
            "studio-history",
            "studio-materials",
            "views",
            "open-view",
            "open-studio",
            "widgets",
            "tasks",
            "plans",
            "drafts",
        )
    },
    "/style.css": ("style.css", "text/css"),
    "/locale-en.json": ("locale-en.json", "application/json"),
    **{
        "/" + name + ".svg": (name + ".svg", "image/svg+xml")
        for name in ("icon", "mark", "mark-dark")
    },
}


def pick():
    if os.name == "nt":
        ps = (
            Path(os.environ["SystemRoot"])
            / "System32/WindowsPowerShell/v1.0/powershell.exe"
        )
        argv = [
            str(ps),
            "-NoProfile",
            "-STA",
            "-Command",
            "[Console]::OutputEncoding=[Text.Encoding]::UTF8; Add-Type -AssemblyName System.Windows.Forms;"
            "$f=New-Object Windows.Forms.FolderBrowserDialog; $f.ShowNewFolderButton=$false;"
            "if($f.ShowDialog() -eq 'OK') { [Console]::Write($f.SelectedPath) }",
        ]
    elif sys.platform == "darwin":
        argv = ["/usr/bin/osascript", "-e", "POSIX path of (choose folder)"]
    else:
        argv = [executable("zenity"), "--file-selection", "--directory"]
    p = subprocess.run(
        argv,
        capture_output=True,
        env=child_environment(),
        timeout=180,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return p.stdout.decode("utf-8-sig").strip() if p.returncode == 0 else ""


def brief(t):
    entry = {
        k: t[k]
        for k in (
            "id",
            "created",
            "updated",
            "goal",
            "state",
            "mode",
            "route",
            "root",
            "steps",
            "reason",
            "revision",
        )
    }
    if t.get("feature"):
        entry.update(branch=t["feature"]["branch"], source=t["feature"]["source"])
    return entry


def details(app, key, *, paged=False):
    t = app.store.get(key)
    data = {
        k: v
        for k, v in t.items()
        if k
        not in (
            "session",
            "used_sessions",
            "inflight",
            "reads",
            "memory",
            "workspace",
            "nativePending",
            "turn",
            "pendingCheck",
            "turnUnknown",
            "checkRunning",
            "resumeTurn",
            "interruptedAt",
            "nativeVersion",
            "formatCorrection",
            "reviewFiles",
            "reviewStep",
            "pendingSources",
            "consultation",
            "answerVersion",
            "delegated",
            "plan",
            "parent",
            "packageIntent",
            "delivery",
            "submitted",
            "window",
            "pendingWindow",
            "requestHash",
            "beforeInbox",
            "previousState",
            "previousReason",
            "syncIntent",
            "syncHistory",
            "routing",
            "routingReceipts",
            "handoff",
            "authorEpoch",
            "routingHistory",
            "directoryChange",
            "directories",
        )
    }
    from . import memo, review, turns

    data["turn"] = turns.public(t, policy(app.home)[0])
    data["apiSteps"] = app.api_steps.activity(key)
    from .scenario_store import receipts

    with app.store.mutex:
        data["scenarios"] = receipts(app.store.db, t)
    if t.get("team"):
        data["team"] = teams.task_view(t)

    if t.get("reviewStep"):
        data["reviewStep"] = review.public(t)
    data["progress"] = memo.summary(t)
    cfg = t.get("consultation") or {}
    data["libraries"] = {k: v["name"] for k, v in cfg.get("libraries", {}).items()}
    data["preferences"] = list(cfg.get("preferences", {}))
    data["readCount"] = len(t["reads"])
    data["uncertain"] = (
        bool(
            t.get("nativePending")
            or turns.uncertain(t)
            or t.get("inflight")
            or t.get("packageIntent")
            or conversation.uncertain(t)
            or window.uncertain(t)
        )
        and t["state"] != "running"
    )
    data["queue"] = conversation.pending(app.store, t)
    data["reasonCode"] = workspace.error_code(t["reason"]) if t["reason"] else ""
    if not paged:
        data["history"] = app.store.history(key)
    data["plan"] = planning.public(t)
    data["syncIntent"] = {
        k: v for k, v in (t.get("syncIntent") or {}).items() if k in ("nonce", "task")
    } or None
    data["lastMark"] = (t.get("syncHistory") or [None])[-1]
    data["rootGoal"] = planning.root(t)["goal"]
    data["rootWrite"] = planning.root(t)["write"]
    data["window"] = window.view(t)
    data["rootDecisions"] = planning.root(t)["decisions"]
    data["rootWithdrawn"] = planning.root(t).get("withdrawnDecisions", {})
    source = t.get("feature") or {}
    data["projectKey"] = workspace.preferences.project_key(
        source.get("source", t["root"]), source.get("sourceId", t["root_id"])
    )
    if t.get("routing"):
        from . import routing

        data["routing"] = routing.configured(t)
    if t.get("directories"):
        data["directories"] = workspace.directories.public(t["directories"])
    data["legacy"] = "connection" not in t
    data["nativeBusy"] = bool((t.get("nativePending") or {}).get("calls"))
    data["sessionHint"] = (t["session"] or "")[:8]
    data["waiting"] = app.waiting.get(key, "") if t["state"] == "queued" else ""
    # Native proofs describe the instant of verification. Do not traverse
    # a large working tree on every UI poll.
    if t["state"] == "done" and not t.get("released") and t["route"] != "auto":
        try:
            validate(app.home, t)
            check_snapshot(t)
        except Exception as e:
            data["stale"] = safe_error(e)
    if group := app.initiatives.summary(key):
        data["initiative"] = group
    return data


def offline_example(app):
    """Run a local scripted exercise without credentials, network or custom launchers."""
    settings = workspace.preferences.get(app.store)
    limits, _ = policy(app.home)
    if limits.get("requiredCheck"):
        raise Block(
            "Учебный пример доступен в отдельном профиле без обязательной внешней команды"
        )
    english = settings["language"] == "en"
    base = Path(tempfile.mkdtemp(prefix="aw-example-")).resolve()
    project, notes = base / "service", base / "work"
    project.mkdir()
    notes.mkdir()
    (project / "fees.py").write_text(
        "def price(x):\n    return int(x)\n", encoding="utf-8"
    )
    demo = dict(
        root=str(project),
        note=str(notes / "review.md"),
        write=["fees.py"],
        route="manual",
        mode="code",
        goal=(
            "Tutorial · Fix price rounding and record the result"
            if english
            else "Учебный пример · Исправить округление и сохранить выводы"
        ),
    )
    report = (
        """## Rounding in `fees.py`

The author replaced `int(x)` with `round(x)`. A separate local check parsed the function and compared it with the expected structure.

| Example | Before | After |
| --- | ---: | ---: |
| 1.6 | 1 | 2 |
| 2.1 | 2 | 2 |

### What to inspect

1. Open **Changes** in the task details to see both edits, including `work/review.md`.
2. Open **Checks** to see how the local checker accepted the result.

This is a scripted exercise. Halfway rounding still needs a business rule."""
        if english
        else """## Округление в `fees.py`

Исполнитель заменил `int(x)` на `round(x)`. Отдельная локальная проверка разобрала функцию и сравнила её структуру с ожидаемой.

| Пример | Было | Стало |
| --- | ---: | ---: |
| 1,6 | 1 | 2 |
| 2,1 | 2 | 2 |

### Что посмотреть

1. Откройте **Изменения** в сведениях о задаче. Там видны обе правки, включая запись в `work/review.md`.
2. В разделе **Проверки** посмотрите, на чём основана приёмка.

Роли показаны по учебному сценарию. Для округления ровно половины нужно отдельное бизнес-правило."""
    )
    key = app._submit(demo, exercise="tutorial")
    for act in (
        dict(op="read", path="fees.py"),
        dict(op="replace", path="fees.py", old="int(x)", new="round(x)"),
        dict(op="write", path="@note", text="`price(x)` → `round(x)`\n"),
        dict(op="finish", text=report),
    ):
        app.drive(key, act)
    return key


def api(server, method, data):
    app = server.app
    if method == "quit":
        if data.get("confirmed") is not True:
            raise Block("Подтвердите остановку локальной службы")
        app.shutdown_idle()
        threading.Thread(target=server.shutdown, daemon=True).start()
        return {"ok": True}
    if method == "can-stop":
        app.idle()
        return {"idle": True}
    reading = method in ("ping", "state", "workspace", "desktop-feed", "desktop-content",
                         "desktop-target", "tasks", "history", "attention", "view-resolve",
                         "message-status", "answer-status", "submit-status")
    with app.admission(reading=reading):
        return dispatch(server, method, data)


def dispatch(server, method, data):
    app = server.app
    if method.startswith("handoff-"):
        from . import handoff

        return handoff.handle(app, method, data)
    if method.startswith("initiative-"):
        return app.initiatives.handle(method, data)
    if method.startswith("bootstrap-"):
        return app.bootstrap.handle(method, data)
    if method.startswith("readiness-"):
        return app.readiness.handle(method, data)
    if method.startswith("studio-"):
        from . import scenarios

        return scenarios.handle(app, method, data)
    if method == "teams" or method.startswith("team-"):
        return teams.handle(app, method, data)
    if method.startswith("api-"):
        return app.api_steps.handle(method, data)
    if method == "terminal":
        from .terminal_service import handle

        return handle(server, data)
    if method == "desktop-studio":
        target = ""
        if data:
            if set(data) != {"handoff"} or not views._hex(data["handoff"]):
                raise Block(views.UNAVAILABLE)
            target = app.store.get(data["handoff"])["id"]
        return {"ticket": server.windows.issue_studio(target), "port": server.server_port}
    if method == "view-register":
        return server.windows.assign(app.store)
    if method == "view-resolve":
        return views.resolve(app.store, data.get("target"), offset=data.get("offset", 0))
    if method == "models":
        return app.providers.resolve(
            dict(route="cli", connectionId=data.get("connectionId", "gigacode"))
        ).catalog()
    if method == "feature":
        return project_info(app.home, data["root"])
    if method == "check-index":
        from . import resources
        from .integration import review_index

        with app.store.mutex:
            t = app.store.get(data["id"])
            locks = resources.acquire(t, app.home)
            if not locks:
                raise Block("Проверяемая фича занята")
        try:
            result = review_index(app.home, t)
            current = app.store.get(t["id"])
            if (
                current["generation"] != t["generation"]
                or current["state"] != "done"
                or current["revision"] != t["revision"]
                or conversation.pending(app.store, current)
            ):
                raise Block("Во время проверки изменилась редакция задачи")
            return result
        finally:
            resources.release(locks)
    if method == "workers":
        app.configure(data["count"])
        return {"workers": app.limits()[0]}
    if method == "signed-in":
        app.signed_in(data.get("connectionId", "gigacode"))
        return {"ok": True}
    if method == "state":
        tasks = [brief(t) for t in app.store.all()]
        p, _ = policy(app.home)
        return dict(
            tasks=tasks,
            current=details(app, data["id"]) if data.get("id") else None,
            strict=p["strict"],
            limit=p["maxSteps"],
            maxRestarts=p["maxRestarts"],
            fault=app.fault,
            busy=app.busy,
            active=dict(app.active),
            workers=app.limits()[0],
            maxWorkers=p["maxWorkers"],
            login=app.login,
            pendingTrees=[
                info
                for phase, info in app.store.features()
                if phase in ("creating", "removing", "inspect")
            ],
            version=VERSION,
            home=str(app.home),
            turnSeconds=p["turnSeconds"],
            disabled=p["disabled"],
        )
    if method == "new":
        return {"id": app.submit(data)}
    if method == "answer-status":
        from .questions import receipt

        return {"accepted": receipt(
            app.store, data.get("token"), data.get("id"), data.get("node"), data.get("expected")
        )}
    if method == "control":
        app.control(
            data["id"],
            data["op"],
            data.get("text", ""),
            data.get("revision"),
            data.get("expected"),
            generation=data.get("generation"),
            node=data.get("node"),
            answer_token=data.get("answerToken"),
        )
        return {"ok": True}
    if method == "select":
        return {"path": pick()}
    if method in ("probe", "dialog"):
        route = data.get("route", "acp") if method == "dialog" else "acp"
        if route not in ("acp", "cli"):
            raise Block("Неизвестный способ проверки")
        if method == "dialog" and data.get("sendSynthetic") is not True:
            raise Block("Проверьте параметры диагностики")
        with app.store.mutex:
            prefs, version = policy(app.home)
            if app.busy or route_disabled(prefs, route):
                raise Block(
                    "Диагностика недоступна при активной задаче или запрете этого режима"
                )
            command = app.agent()
            app.diagnostic = True

        def check():
            if app.shutdown.is_set():
                raise Block("Служба останавливается")
            current, actual = policy(app.home)
            if (
                actual != version
                or route_disabled(current, route)
                or app.agent() != command
            ):
                raise Block("Полномочия диагностики изменились. Проверка остановлена.")

        try:
            with tempfile.TemporaryDirectory(dir=app.home) as directory:
                check()
                if method == "probe":
                    return probe(command, directory, check=check)
                verify = check_cli_dialog if route == "cli" else check_dialog
                return verify(command, directory, check, min(180, prefs["turnSeconds"]))
        finally:
            with app.store.mutex:
                app.diagnostic = False
            app.wake.set()
    if method == "example":
        if app.busy:
            raise Block("Дождитесь окончания активного шага")
        return {"id": offline_example(app)}
    if method == "manual":
        return {"result": app.drive(data["id"], data["action"])}
    if method == "context":
        t = app.store.get(data["id"])
        if t["route"] != "manual" or t["state"] != "manual":
            raise Block("Контекст доступен только в автономном ручном режиме")
        return {"context": context(app.home, t)}
    if method in ("desktop-feed", "desktop-options", "desktop-target"):
        from . import indicator

        return {
            "desktop-feed": indicator.feed,
            "desktop-options": indicator.configure,
            "desktop-target": indicator.target,
        }[method](app.store, data)
    if method == "ping":
        return {"version": VERSION}
    return workspace.api(app, method, data)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def setup(self):
        super().setup()
        self.connection.settimeout(12)

    def send(self, code, body, mime="application/json", *, launcher=False):
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin" if launcher else "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            ("default-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action "
             + self.server.origin + "/_stolz/open")
            if launcher else
            "default-src 'self'; frame-ancestors 'none'; "
            "object-src 'none'; form-action 'none'; base-uri 'none'; connect-src 'self'; img-src 'self' blob:; media-src blob:",
        )
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.headers.get("Host") != self.server.authority or hasattr(self, "window_until"):
            return self.send(404, b"{}")
        if self.path == "/_stolz/window/1":
            from .desktop_link import handshake

            return handshake(self)
        if self.path in ("/_stolz/studio", "/_stolz/projects"):
            return self.send(
                200,
                b'<!doctype html><meta charset="utf-8"><title>Stolz AI</title>'
                b'<body>Stolz AI<script type="module" src="/open-studio.js"></script></body>',
                "text/html",
            )
        if self.path == "/_stolz/launcher":
            # The sole form lives in a scriptless, same-origin frame. The main
            # document retains form-action 'none' even for local destinations.
            return self.send(
                200,
                b'<!doctype html><meta charset="utf-8"><title>Stolz AI</title>'
                b'<form action="/_stolz/open" target="_blank" method="post" rel="noopener" autocomplete="off">'
                b'<input type="hidden" name="attempt"><input type="hidden" name="ticket"></form>',
                "text/html", launcher=True,
            )
        if self.path in WINDOW_ICONS:
            mark = files("workbench").joinpath("static", "icon.svg").read_bytes()
            icon = mark.replace(b"#103834", WINDOW_ICONS[self.path]).replace(b"#50D5B4", b"#F5FBFA")
            return self.send(200, icon, "image/svg+xml")
        if self.path not in PUBLIC:
            return self.send(404, b"{}")
        name, mime = PUBLIC[self.path]
        return self.send(
            200, files("workbench").joinpath("static", name).read_bytes(), mime
        )

    def deny_unread(self, body=b"{}", mime="application/json"):
        # Reply before touching the untrusted body. On Windows, closing while
        # the client still sends its POST can reset the socket and lose the 403.
        self.close_connection = True
        self.send(403, body, mime)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,6}", lengths[0])
        ):
            return
        remaining = int(lengths[0])
        if remaining > 800000:
            return
        deadline = time.monotonic() + 0.1
        try:
            while remaining:
                timeout = deadline - time.monotonic()
                if timeout <= 0:
                    break
                self.connection.settimeout(timeout)
                chunk = self.rfile.read1(min(remaining, 16384))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass  # The response was already sent. Never interpret or retry.

    def begin_window(self):
        failure = (
            '<!doctype html><meta charset="utf-8"><title>Stolz AI</title>'
            '<p>Окно не подключено. Откройте его заново из Stolz AI.</p>'
            '<p>Window not connected. Reopen it from Stolz AI.</p>'
        ).encode()
        size = self.headers.get("Content-Length", "")
        if (
            hasattr(self, "window_until")
            or self.headers.get_all("Host") != [self.server.authority]
            or self.headers.get_all("Origin") != [self.server.origin]
            or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            or self.headers.get("Sec-Fetch-Mode", "navigate") != "navigate"
            or self.headers.get("Sec-Fetch-Dest", "document") != "document"
            or self.headers.get_content_type() != "application/x-www-form-urlencoded"
            or self.headers.get_all("Content-Length") != [size]
            or not re.fullmatch("[0-9]{1,3}", size)
            or "Transfer-Encoding" in self.headers
            or "Authorization" in self.headers
        ):
            return self.deny_unread(failure, "text/html")
        fields = re.fullmatch(rb"attempt=([0-9a-f]{32})&ticket=([A-Za-z0-9_-]{43})", self.rfile.read(int(size)))
        if not fields:
            return self.send(403, failure, "text/html")
        attempt, ticket = (part.decode("ascii") for part in fields.groups())
        try:
            with self.server.app.admission():
                child = self.server.windows.redeem(self.server.app.store, attempt, ticket)
        except (Block, OSError):
            return self.send(403, failure, "text/html")
        page = (
            '<!doctype html><html><head><meta charset="utf-8"><title>Stolz AI</title>'
            f'<meta id="connection" data-attempt="{attempt}" data-child="{child}">'
            '<script type="module" src="/open-view.js"></script></head>'
            '<body><p>Stolz AI</p></body></html>'
        )
        self.send(200, page.encode(), "text/html")

    def do_POST(self):
        if self.path == "/_stolz/open":
            return self.begin_window()
        if self.path in (
            "/api/desktop-feed", "/api/desktop-options", "/api/desktop-target",
            "/api/desktop-content", "/api/terminal", "/api/desktop-studio", "/api/desktop-power",
        ) and (
            not hasattr(self, "window_until") or "Origin" in self.headers
        ):
            return self.deny_unread()
        if hasattr(self, "window_until"):
            self.close_connection = True
            if time.monotonic() > self.window_until:
                return self.deny_unread()
        method = self.path[5:]
        auth = self.headers.get("Authorization", "")
        token = auth[7:] if re.fullmatch("Bearer [a-zA-Z0-9_-]{43}", auth) else ""
        if (
            self.headers.get_all("Host") != [self.server.authority]
            or self.headers.get_all("Origin", []) not in ([], [self.server.origin])
            or self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")
            or not self.path.startswith("/api/")
            or self.headers.get_all("Authorization") != [auth]
            or not token
            or method in ("terminal", "desktop-studio", "desktop-power")
            and not hmac.compare_digest(token, self.server.token)
            or method in views.EXCHANGE and self.headers.get("Origin") != self.server.origin
            or not (
                hmac.compare_digest(token, self.server.token)
                # Each of these exchanges validates a dedicated single-use key below.
                or method in ("view-confirm", "view-studio")
                or self.server.windows.authorized(token)
            )
        ):
            return self.deny_unread()
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if (
                not (2 <= size <= 800000)
                or self.headers.get_content_type() != "application/json"
            ):
                raise Block("Некорректный запрос")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise Block("Ожидался JSON-объект")
            if method == "desktop-power":
                # Intentionally absent from api()/dispatch(): neither a view
                # token, a web request nor a nested terminal call can stop work.
                value = self.server.decisions.choose(self.server, data)
            elif method in views.EXCHANGE:
                with self.server.app.admission():
                    value = self.server.windows.exchange(self.server.app.store, method, data, token)
            else:
                value = api(self.server, method, data)
            self.send(200, wire(value).encode())
        except Exception as exc:
            msg = safe_error(exc)
            self.send(
                400, wire({"error": msg, "code": workspace.error_code(msg)}).encode()
            )


class Server(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, app):
        super().__init__(("127.0.0.1", 0), Handler)
        self.app = app
        self.authority = f"127.0.0.1:{self.server_port}"
        self.origin = "http://" + self.authority
        self.token = secrets.token_urlsafe(32)
        self.windows = views.Windows()
        self.decisions = service_shutdown.Decisions()

    @property
    def url(self):
        return self.origin + "/#" + self.token

    def handle_error(self, *_):
        pass
