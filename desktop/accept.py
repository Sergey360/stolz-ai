"""Exercise an actual relocated package using a throwaway profile and no provider."""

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


def profile(root):
    home = root / "Профиль"
    home.mkdir(mode=0o700)
    app = Engine(home)
    try:
        job = trial.seed(app, root)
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


def exercise(file, directory):
    root = directory.resolve(strict=True)
    env = environment(root)
    home, job = profile(root)
    marker = home / "service.json"
    with relocated(file, root) as (program, console):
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
            print("Embedded runtime, saved job, owner, browser and version isolation passed.", flush=True)
            subprocess.run(
                [*program, "--smoke", "--home", home],
                check=True, cwd=root, timeout=60, stdin=subprocess.DEVNULL,
                env=env, **trial.hidden(),
            )
            require(owner.call("ping")["version"] == VERSION, "Service changed after window exit.")
            state = json.loads(cli("--home", home, "show", job))
            require(state["current"]["state"] == "done" and len(state["tasks"]) == 1,
                    "Unexpected work after the window closed.")
            stop()
            reopened = cli("--window-io", "--home", home, data=b'{"op":"sync"}\n')
            require(json.loads(reopened)["value"]["current"]["id"] == job, "History lost.")
        finally:
            stop()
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
    require(os.environ["GITHUB_REF_NAME"] == "packaging/" + VERSION, "Wrong release.")
    file = select(Path("incoming"), os.environ["EXPECTED"], os.environ["EXTENSION"])
    with tempfile.TemporaryDirectory() as test:
        exercise(file, Path(test))
    destination = Path("accepted")
    destination.mkdir()
    file.rename(destination / file.name)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print(f"version={VERSION}", file=out)


if __name__ == "__main__":
    main()
