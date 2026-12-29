"""CLI and desktop launcher for the same local controller."""

import argparse
import json
import os
import sys
import tempfile
import webbrowser
from http.client import HTTPConnection
from pathlib import Path

from . import VERSION
from .giga import probe, wire
from .runner import Block


def default_profile(base, current="GigaAISDLC", previous="AgentWorkbench"):
    """Never start an empty profile over an existing user's policy."""
    choices = (base / current, base / previous)
    present = []
    for path in choices:
        try:
            path.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            raise Block(
                "Не удалось определить доступность профиля. Укажите --home."
            ) from None
        if not path.is_dir() or path.is_symlink() or path.is_junction():
            raise Block("Укажите профиль через --home. Нужен отдельный каталог.")
        present.append(path)
    if len(present) == 2:
        raise Block("Найдены оба профиля. Укажите нужный каталог через --home.")
    return present[0] if present else choices[0]


def location():
    if os.name == "nt":
        return default_profile(Path(os.environ["LOCALAPPDATA"]))
    if sys.platform == "darwin":
        return default_profile(Path.home() / "Library/Application Support")
    return default_profile(
        Path(os.getenv("XDG_STATE_HOME", Path.home() / ".local/state")),
        "giga-ai-sdlc",
        "agent-workbench",
    )


def request(info, endpoint, data):
    c = HTTPConnection("127.0.0.1", info["port"], timeout=200)
    try:
        c.request(
            "POST",
            "/api/" + endpoint,
            wire(data).encode(),
            {
                "Content-Type": "application/json",
                "Authorization": "Bearer " + info["token"],
            },
        )
        r = c.getresponse()
        value = json.loads(r.read())
        if r.status != 200:
            raise Block(value.get("error", "Нет соединения с локальной службой"))
        return value
    finally:
        c.close()


def run():
    if "task" in sys.argv[1:] or "tui" in sys.argv[1:]:
        from . import terminal

        target = terminal.entry(sys.argv[1:])
        if target:
            code = terminal.run(*target, location)
            if code:
                raise SystemExit(code)
            return
    # Keep profile selection usable without importing the entire controller in a window helper.
    from .api_profiles import take_variables
    from .engine import Engine
    from .server import Server, offline_example

    api_variables = take_variables()
    if os.name != "nt":
        os.umask(0o077)
    parser = argparse.ArgumentParser(
        prog="stolz", description="Stolz AI",
        epilog="stolz task --help  ·  stolz tui --help",
    )
    parser.add_argument("--home", type=Path, help="Личный каталог Stolz AI")
    parser.add_argument("--agent", type=Path, help="Путь к установленному GigaCode")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--window-owner", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--port", type=int, default=8765, help="Порт команды api на 127.0.0.1"
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument(
        "command",
        nargs="?",
        default="start",
        choices=[
            "start",
            "profile",
            "api",
            "api-models",
            "models",
            "status",
            "stop",
            "stop-dialog",
            "shortcuts",
            "setup-policy",
            "doctor",
            "self-test",
            "training",
            "new",
            "feature",
            "workers",
            "signed-in",
            "release-tree",
            "check-index",
            "show",
            "pause",
            "resume",
            "cancel",
            "refresh",
            "amend",
            "answer",
            "context",
            "manual",
            "delete",
            "example",
            "delivery-test",
            "parallel-test",
            "parallel-live",
            "accept",
        ],
    )
    parser.add_argument("key", nargs="?", default="")
    a = parser.parse_args()
    if a.window_owner and (a.command != "start" or not a.no_browser or not a.home):
        parser.error("--window-owner requires a specific headless start")
    if a.command == "setup-policy":
        if a.key or a.agent:
            parser.error("setup-policy accepts only an optional --home")
        from .owner_policy import setup

        return setup(a.home)
    home = (a.home or location()).resolve()
    if a.command == "profile":
        print(home)
        return
    agent = [str(a.agent.resolve(strict=True))] if a.agent else None
    if a.command == "training":
        from .training import create

        print(create(a.key))
        return
    if a.command == "shortcuts":
        from .shortcuts import setup

        print("Stolz AI ·", setup(home, agent))
        return
    if a.command == "api":
        from .local_api import serve

        serve(home, agent, a.port)
        return
    if a.command == "api-models":
        from .local_api import show_models

        show_models(home)
        return
    if a.command in ("parallel-test", "parallel-live"):
        from .parallel import exercise

        print(wire(exercise(home, a.command == "parallel-live", agent)))
        return
    if a.command == "delivery-test":
        from .delivery import lab

        print(wire(lab()))
        return
    if a.command == "self-test":
        import shutil
        from importlib.resources import files
        from .server import PUBLIC

        with tempfile.TemporaryDirectory() as h:
            app = Engine(Path(h))
            try:
                key = offline_example(app)
                t = app.store.get(key)
                assets = files("workbench").joinpath("static")
                resources = {filename for filename, _ in PUBLIC.values()} | {
                    "stolz.icns",
                    "stolz.ico",
                }
                if t["state"] != "done" or not all(
                    assets.joinpath(name).is_file() for name in resources
                ):
                    raise Block(
                        "Не удалось выполнить пример или получить ресурсы рабочей области"
                    )
                # Test the deployable archive without network access or a browser runtime.
                messages = json.loads(
                    assets.joinpath("locale-en.json").read_text(encoding="utf-8")
                )
                if not all(
                    messages.get(key)
                    for key in ("inbox", "settings", "markRead", "example", "new")
                ):
                    raise Block("Не удалось загрузить локальный каталог перевода")
                tmp = Path(t["root"]).parent
                if tmp.parent == Path(
                    tempfile.gettempdir()
                ).resolve() and tmp.name.startswith("aw-example-"):
                    shutil.rmtree(tmp)
                print("Stolz AI", VERSION, "OK")
            finally:
                app.close()
        return
    if a.command == "doctor":
        from .profile import pinned_command, policy, route_disabled
        from .runner import executable

        home.mkdir(parents=True, mode=0o700, exist_ok=True)
        p, version = policy(home)

        def check():
            current, actual = policy(home)
            if actual != version or route_disabled(current, "acp"):
                raise Block(
                    "Проверьте разрешение на диагностику ACP в локальной политике"
                )
            if current["strict"]:
                pinned_command(current.get("isolatedAgent"))

        check()
        argv = (
            pinned_command(p.get("isolatedAgent"))
            if p["strict"]
            else agent or [executable("gigacode")]
        )
        with tempfile.TemporaryDirectory(dir=home) as h:
            print(wire(probe(argv, h, check=check)))
        return
    marker = home / "service.json"
    if a.command != "start":
        if not marker.exists():
            if a.command in ("stop", "stop-dialog"):
                if sys.stdout:
                    print(wire(dict(stopped=True, active=False)))
                return
            raise Block("Сначала запустите приложение")
        info = json.loads(marker.read_text("utf-8"))
        if a.command in ("stop", "stop-dialog"):
            if a.command == "stop-dialog":
                from .shortcuts import notify_stop

                request(info, "can-stop", {})
                if not notify_stop(
                    "Остановить свободную службу Stolz AI?\n" + str(home)
                ):
                    return
            response = request(info, "quit", {"confirmed": True})
            if sys.stdout:
                print(wire(response))
            return
        action = {"status": "state", "show": "state"}.get(a.command, a.command)
        payload = {"id": a.key}
        if action in ("models", "signed-in"):
            payload = {"connectionId": a.key or "gigacode"}
        elif action == "feature":
            payload = {"root": a.key}
        elif action == "workers":
            payload = {"count": int(a.key)}
        elif action == "delete":
            preview = request(info, "remove-preview", payload)
            if preview.get("reason"):
                raise Block("Удаление недоступно. Откройте задачу в приложении.")
            print(wire({"project": preview["root"], "task": preview["title"]}))
            print("Задача, переписка и черновики будут удалены. Файлы проекта сохранятся.")
            if input("Введите ID удаляемой задачи для подтверждения > ").strip() != a.key:
                return
            action = "remove"
            payload.update(token=preview["token"], history="delete")
        elif action == "release-tree":
            payload.update(op="releaseTree", revision=int(input("Редакция фичи > ")))
            action = "control"
        if action in (
            "pause",
            "resume",
            "cancel",
            "amend",
            "answer",
            "refresh",
            "accept",
        ):
            if action == "accept":
                payload["revision"] = int(input("Редакция для ручной приёмки > "))
                payload["expected"] = input("Полный SHA-256 снимка из show > ").strip()
            if action == "answer":
                answer = json.load(sys.stdin)
                payload.update(
                    op=action,
                    expected=answer["id"],
                    revision=answer["revision"],
                    text=answer["answers"],
                )
            else:
                payload.update(
                    op=action, text=sys.stdin.read() if action == "amend" else ""
                )
            action = "control"
        elif action == "new":
            payload = json.load(sys.stdin)
        elif action == "manual":
            payload["action"] = json.load(sys.stdin)
        print(wire(request(info, action, payload)))
        return
    if a.window_owner and os.path.lexists(marker):
        # The window helper must prove an existing owner itself, even when two
        # processes raced to start it. Never send a bearer as a side effect here.
        return
    try:
        app = Engine(home, agent, api_variables=api_variables)
    except Block:
        if a.window_owner or not marker.is_file():
            raise
        info = json.loads(marker.read_text("utf8"))
        request(info, "ping", {})
        url = f"http://127.0.0.1:{info['port']}/#{info['token']}"
        if not a.no_browser:
            webbrowser.open(url)
        return
    owned_marker = None
    try:
        with Server(app) as srv:
            with marker.open("x" if a.window_owner else "w", encoding="utf-8") as file:
                owned_marker = os.fstat(file.fileno())
                file.write(wire({"port": srv.server_port, "token": srv.token}))
            app.start()
            if not a.no_browser:
                webbrowser.open(srv.url)
            elif sys.stdout:
                print(f"Stolz AI · {srv.origin} · PID {os.getpid()}", flush=True)
            try:
                srv.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                pass
    finally:
        try:
            if owned_marker and marker.exists() and os.path.samestat(owned_marker, marker.lstat()):
                marker.unlink(missing_ok=True)
        finally:
            app.close()


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        run()
    except Exception as e:
        from .engine import safe_error

        msg = safe_error(e)
        if "stop-dialog" in sys.argv and os.name != "nt":
            from .shortcuts import notify_stop

            try:
                notify_stop("", message=msg)
            except Exception:
                if sys.stderr:
                    print(msg, file=sys.stderr)
        elif sys.stderr:
            print(msg, file=sys.stderr)
        elif os.name == "nt":
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, msg, "Stolz AI", 16)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
