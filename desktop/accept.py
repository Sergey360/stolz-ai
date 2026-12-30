"""Exercise an actual relocated package using a throwaway profile and no provider."""

import argparse
from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import subprocess
import tarfile
import time
from zipfile import ZipFile

from desktop import trial
from workbench import VERSION
from workbench.desktop_link import Local, Offline
from workbench.engine import Engine


@contextmanager
def relocated(file, root):
    where = root / "Другая папка"
    where.mkdir()
    folder = where / "Stolz AI"
    if file.suffix == ".dmg":
        mount = root / "volume"
        mount.mkdir()
        subprocess.run(
            ["/usr/bin/hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, file],
            check=True, timeout=100,
        )
        app = where / "Stolz AI.app"
        try:
            subprocess.run(
                ["/usr/bin/ditto", mount / "Stolz AI.app", app], check=True, timeout=90,
            )
        finally:
            subprocess.run(["/usr/bin/hdiutil", "detach", mount], check=True, timeout=60)
        bin_dir = app / "Contents/MacOS"
        yield [bin_dir / "StolzAI"], [bin_dir / "stolz"]
    elif file.suffix == ".AppImage":
        # No FUSE on a typical clean CI host. This also tears down the mount
        # simulation between command calls, while the service keeps running.
        image = where / file.name
        shutil.copy2(file, image)
        image.chmod(0o755)
        gui = [image, "--appimage-extract-and-run"]
        yield gui, [*gui, "--cli"]
    elif file.suffix == ".zip":
        with ZipFile(file) as package:
            package.extractall(where)
        yield [folder / "StolzAI.exe"], [folder / "stolz.exe"]
    else:
        with tarfile.open(file) as package:
            package.extractall(where, filter="data")
        yield [folder / "StolzAI"], [folder / "stolz"]


def environment(root):
    dummy = root / "no-python"
    dummy.mkdir()
    env = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(("PYTHON", "STOLZ_", "CARGO", "RUST", "GH_", "GITHUB_"))
    }
    for name in ("python", "python3", "python3.13", "python.exe", "python3.exe"):
        script = dummy / name
        script.write_bytes(b"#!/bin/sh\nexit 91\n")
        script.chmod(0o755)
    system = Path(os.environ["SystemRoot"]) / "System32" if os.name == "nt" else "/usr/bin"
    env.update(
        PATH=os.pathsep.join(map(str, (dummy, system))),
        PYTHONHOME=str(dummy), PYTHONPATH=str(dummy), XDG_DATA_HOME=str(root / "data"),
    )
    return env


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def save_plan(app):
    from workbench import scenarios

    plan = dict(format=1, name="Portable", inputs=[dict(id="p", name="Brief")],
                steps=[dict(id="read", name="Read", mode="manual", needs=["p"],
                            instruction="Review the example")])
    scenarios.handle(app, "studio-save", dict(kind="plan", value=plan))


def previous_profile(directory, expected, console):
    # This function runs in a separate Python process with the pinned previous
    # release on sys.path. Only a disposable profile crosses the version boundary.
    from workbench import scenarios
    from workbench.store import schema_level

    require(VERSION == "2.10.0", "Unexpected previous version.")
    with trial.laboratory(directory, reopen=bool(expected)) as (home, job, server):
        app = server.app
        if not expected:
            save_plan(app)
            old = Local(home)
            answer = subprocess.run(
                [*console, "--window-io", "--existing", "--home", home],
                input=b'{"op":"sync"}\n', capture_output=True, timeout=40, **trial.hidden(),
            )
            require(answer.returncode == 2 and not answer.stdout,
                    "Unexpected reply to incompatible native client.")
            require(old.call("ping")["version"] == VERSION, "Previous service was displaced.")
        else:
            require(job == expected, "Prior version selected a different task.")
        require(schema_level(app.store.db) == 10, "Profile format changed.")
        require(app.store.get(job)["state"] == "done", "Saved task lost.")
        items = scenarios.handle(app, "studio-list", {})["library"]
        require([(row["name"], row["revision"]) for row in items] == [("Portable", 1)],
                "Saved plan missing on previous version.")
        return job


def prior_process(previous, directory, console, env, job=""):
    # The current harness is loaded by absolute path. Its application imports
    # resolve against the separately checked out release, never the active tree.
    launcher = (
        "import runpy, sys; from pathlib import Path; "
        "sys.path.insert(0, sys.argv[1]); "
        "probe = runpy.run_path(sys.argv[2])['previous_profile']; "
        "print(probe(Path(sys.argv[3]), sys.argv[4], sys.argv[5:]))"
    )
    receipt = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c", launcher,
         previous, Path(__file__).resolve(), directory, job, *console],
        env=env, cwd=directory, check=True, stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL, timeout=70, **trial.hidden(),
    )
    result = receipt.stdout.decode("ascii").strip()
    require(bool(result) and (not job or result == job), "Inconsistent rollback.")
    return result


def profile(root):
    home = root / "Профиль"
    home.mkdir(mode=0o700)
    app = Engine(home)
    try:
        job = trial.seed(app, root)
        save_plan(app)
    finally:
        app.close()
    return home, job


def browser(local, job):
    conn = HTTPConnection("127.0.0.1", local.owner[0], timeout=10)
    try:
        conn.request("GET", "/")
        page = conn.getresponse()
        require(page.status == 200 and b"Stolz" in page.read(), "Missing browser assets.")
        conn.request(
            "POST", "/api/state", json.dumps({"id": job}),
            {"Content-Type": "application/json", "Authorization": "Bearer " + local.owner[1]},
        )
        state = conn.getresponse()
        require(state.status == 200, "Browser state unavailable.")
        require(json.loads(state.read())["current"]["goal"] == trial.GOAL, "Wrong browser job.")
    finally:
        conn.close()


def has_picture(data):
    # Reject black frames, a flat background and window decorations alone.
    if len(data) != 96 * 60 * 3:
        return False
    pixels = list(zip(data[0::3], data[1::3], data[2::3]))
    return (sum(1 for r, g, b in pixels if g > 85 and g - r > 20 and b > 60) >= 5
            and sum(1 for r, g, b in pixels if max(r, g, b) < 70) >= 1000
            and len(set(pixels)) >= 60)


def visible_x11(program, root, env, home):
    """Run only on the dedicated Xvfb display with its own window manager."""
    with subprocess.Popen(
        [*program, "--existing", "--home", home], cwd=root,
        stdin=subprocess.DEVNULL, env=env,
    ) as client:
        try:
            until = time.monotonic() + 30
            while time.monotonic() < until and client.poll() is None:
                found = subprocess.run(
                    ["xdotool", "search", "--onlyvisible", "--name", "Stolz AI$"],
                    capture_output=True, timeout=4,
                ).stdout.split()
                if len(found) == 1 and found[0].isdigit():
                    window = found[0].decode("ascii")
                    frame = subprocess.run(
                        ["import", "-silent", "-window", window, "-resize", "96x60!",
                         "-depth", "8", "rgb:-"],
                        capture_output=True, timeout=6,
                    )
                    if frame.returncode == 0 and has_picture(frame.stdout):
                        subprocess.run(
                            ["xdotool", "windowactivate", "--sync", window, "key", "alt+F4"],
                            check=True, timeout=5,
                        )
                        require(client.wait(timeout=12) == 0, "Window did not close normally.")
                        print("X11: visible application frame and Alt+F4 passed.", flush=True)
                        return
                time.sleep(0.25)
            raise RuntimeError("No visible application frame on the isolated X11 display.")
        finally:
            if client.poll() is None:
                client.kill()


def check_window(program, root, env, home):
    with subprocess.Popen(
        [*program, "--smoke", "--home", home], cwd=root,
        stdin=subprocess.DEVNULL, env=env, **trial.hidden(),
    ) as child:
        try:
            require(child.wait(timeout=75) == 0, "Native window check failed.")
        except subprocess.TimeoutExpired:
            if sys.platform == "darwin" and os.environ.get("GITHUB_ACTIONS") == "true":
                # Report symbols from the main thread of this isolated
                # synthetic process only. Do not retain dumps, paths or values.
                import re
                try:
                    capture = root / "trace"
                    report = subprocess.run(
                        ["/usr/bin/sample", str(child.pid), "1", "5", "-file", capture],
                        timeout=45, capture_output=True,
                    )
                    print("Main thread sample status:", report.returncode, flush=True)
                    if capture.is_file():
                        raw = capture.read_text("utf-8", errors="replace")
                        threads = raw.partition("Call graph:")[2].split("Thread_", 2)
                        if len(threads) > 1:
                            shown = set()
                            for row in threads[1].splitlines()[1:90]:
                                symbol = row.split("(in ", 1)[0].strip("0123456789 +!:|")
                                if not re.fullmatch(r"[a-zA-Z_<>\-+\[\]][\w:()<> +\[\].\-]{2,165}", symbol):
                                    continue
                                if symbol not in shown:
                                    print("Main frame:", symbol, flush=True)
                                    shown.add(symbol)
                except (OSError, subprocess.SubprocessError) as exc:
                    print("Sampling unavailable:", type(exc).__name__, flush=True)
            raise
        finally:
            if child.poll() is None:
                child.kill()


def exercise(file, directory, *, x11=False, previous=None):
    root = directory.resolve(strict=True)
    env = environment(root)
    with relocated(file, root) as (program, console):
        if previous is not None:
            data = root / "Профиль"
            data.mkdir(mode=0o700)
            home = data / "profile"
            job = prior_process(previous, data, console, env)
            print("2.10.0 profile saved. Incompatible client refused.", flush=True)
        else:
            home, job = profile(root)
        marker = home / "service.json"

        def cli(*args, data=b""):
            return subprocess.run(
                [*console, *args], input=data, stdout=subprocess.PIPE,
                timeout=60, check=True, cwd=root, env=env, **trial.hidden(),
            ).stdout

        def stop():
            if marker.exists():
                cli("--home", home, "stop")
                until = time.monotonic() + 10
                while marker.exists() and time.monotonic() < until:
                    time.sleep(0.05)
                require(not marker.exists(), "Service did not finish.")

        require(cli("--version").decode().strip() == VERSION, "Incorrect command version.")
        cli("self-test")
        try:
            response = cli("--window-io", "--home", home, data=b'{"op":"sync"}\n')
            require(json.loads(response)["value"]["current"]["id"] == job, "Wrong profile.")
            owner = Local(home)
            incompatible = Local(home)
            incompatible.version = "incompatible"
            try:
                incompatible.call("ping")
            except Offline:
                pass
            else:
                raise RuntimeError("The incompatible client unexpectedly connected.")
            subprocess.run(
                [*program, "--web", "--home", home, "--no-browser", "start"],
                check=True, timeout=30, cwd=root, env=env, **trial.hidden(),
            )
            browser(owner, job)
            plans = owner.call("studio-list")["library"]
            require([(p["name"], p["revision"]) for p in plans] == [("Portable", 1)],
                    "Library was not preserved.")
            print("Embedded runtime, saved job, owner, browser and version isolation passed.", flush=True)
            check_window(program, root, env, home)
            if x11:
                visible_x11(program, root, env, home)
            require(owner.call("ping")["version"] == VERSION, "Service changed after window exit.")
            state = json.loads(cli("--home", home, "show", job))
            require(state["current"]["state"] == "done" and len(state["tasks"]) == 1,
                    "Unexpected work after the window closed.")
            stop()
            reopened = cli("--window-io", "--home", home, data=b'{"op":"sync"}\n')
            require(json.loads(reopened)["value"]["current"]["id"] == job, "History lost.")
        finally:
            stop()
        if previous is not None:
            prior_process(previous, data, console, env, job)
            print("2.10.0 reopened the original task and plan at format 10.", flush=True)
        if file.suffix != ".AppImage":
            # Negative checks modify only the disposable extracted copy.
            refuse_damage(console[0], root, env)
    print("Native window rendered. CLI, close, stop and reopen passed.", flush=True)


def refuse_damage(console, root, env):
    folder = console.parent
    if sys.platform == "darwin":
        folder = folder.parent / "Resources"
    marker = folder / "Stolz.build"
    require(not (folder / "python.txt").exists(), "Machine-local binding.")
    require((folder / "THIRD-PARTY/Rust.txt").is_file(), "Missing third-party notices.")

    def reject():
        status = subprocess.run(
            [console, "--version"], cwd=root, env=env, timeout=12, capture_output=True,
            **trial.hidden(),
        )
        require(status.returncode == 1 and b"incompatible" in status.stderr, "Unsafe fallback.")

    original = marker.read_bytes()
    marker.write_text(VERSION + " wrong-architecture\n", "ascii")
    reject()
    marker.write_bytes(original)
    file = folder / "Stolz.pyz"
    moved = file.rename(root / "outside.pyz")
    reject()
    if os.name != "nt":
        file.symlink_to(moved)
        reject()


def select(source, target, suffix):
    from desktop import build, portable

    current = portable.PLATFORMS[build.target(sys.platform, platform.machine())]
    require(current == target, "Wrong acceptance platform.")
    require("." + suffix in portable.formats(current, None, None), "Unexpected format.")
    name = f"Stolz-AI-{current}.{suffix}"
    matches = list(source.rglob(name))
    require(len(matches) == 1 and matches[0].is_file() and not matches[0].is_symlink()
            and matches[0].resolve().is_relative_to(source.resolve()), "Ambiguous package.")
    return matches[0].resolve(strict=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--x11", action="store_true", help="Check a dedicated Xvfb display")
    args = parser.parse_args()
    require(args.x11 == (sys.platform == "linux"), "Linux acceptance needs a dedicated X11 display.")
    previous = Path("previous").resolve(strict=True)
    require(os.environ["GITHUB_REF_NAME"] == "packaging/" + VERSION, "Wrong release.")
    file = select(Path("incoming"), os.environ["EXPECTED"], os.environ["EXTENSION"])
    with tempfile.TemporaryDirectory() as test:
        exercise(file, Path(test), x11=args.x11, previous=previous)
    destination = Path("accepted")
    destination.mkdir()
    file.rename(destination / file.name)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"version={VERSION}", file=out)


if __name__ == "__main__":
    main()
