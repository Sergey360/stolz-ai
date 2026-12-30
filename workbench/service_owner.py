"""Lifecycle of the local service. Hold the profile lease through final publication."""

import json
import os
import socket
import stat
import tempfile
from pathlib import Path

from gigacode2api.lock import Lock

from .desktop_link import Local, Offline, registration
from .giga import wire
from .paths import Block, digest, folder, link


def stamp(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or link(st) or st.st_nlink != 1:
        raise Offline()
    fields = [st.st_dev, st.st_ino, st.st_ctime_ns, st.st_mtime_ns, st.st_size]
    if path.name == "service.json":
        # A filesystem can reuse the inode within one clock tick. Bind recovery
        # to the validated endpoint and owner as well, never pass them in argv.
        fields.extend(registration(path.parent))
    return digest(wire(fields))


def prepare_directory(home):
    # A new XDG state directory may not exist yet. Validate the nearest
    # existing ancestor first, including its parents, then the whole path.
    if not home.is_absolute() or ".." in home.parts or str(home).startswith(("//", "\\\\")):
        raise Offline()
    nearest = home
    while nearest.parent != nearest and not os.path.lexists(nearest):
        nearest = nearest.parent
    folder(str(nearest))
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder(str(home))


def acquire(home):
    lock = home / "service.lock"
    stamp(lock)
    return Lock(lock)


def check_previous(home, expected=None):
    """Called under the lease, before opening the database or starting recovery."""
    path = home / "service.json"
    previous = stamp(path)
    if expected is not None and (previous or "") != expected:
        raise Offline()
    if previous:
        client = Local(home)
        try:
            # Only a refused local connection is evidence for stale registration.
            # An answer, timeout or unknown listener always prevents replacement.
            with socket.create_connection(("127.0.0.1", client.owner[0]), timeout=4):
                raise Offline()
        except ConnectionRefusedError:
            pass
        if stamp(path) != previous:
            raise Offline()
    return previous


def publish(path, expected, data):
    """Publish a complete file and reject a changed destination under the lease."""
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=".stolz-", mode="w", encoding="utf-8", delete=False
    ) as handle:
        scratch = Path(handle.name)
        try:
            handle.write(wire(data))
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            scratch.unlink(missing_ok=True)
            raise
    try:
        if stamp(path) != expected:
            raise Offline()
        if expected is not None:
            os.replace(scratch, path)
        elif os.name == "nt":
            os.rename(scratch, path)
        else:
            os.link(scratch, path)
            scratch.unlink()
        return stamp(path)
    finally:
        scratch.unlink(missing_ok=True)


def completed(home, receipt):
    """Observe only a receipt of this stop after all writers released the profile."""
    from contextlib import closing

    if not receipt or not isinstance(receipt, str):
        return False
    try:
        folder(str(home))
        path = home / "service.stopped"
        if not stamp(path) or path.stat().st_size > 128:
            return False
        with closing(acquire(home)):
            return json.loads(path.read_text(encoding="utf-8")) == {"receipt": receipt}
    except (OSError, Block, Offline, ValueError):
        return False


def launch(home, agent, api_variables, *, window, expected, no_browser):
    from contextlib import closing
    import sys
    import webbrowser
    from .engine import Engine
    from .server import Server

    path = home / "service.json"
    home = prepare_directory(home)
    try:
        lease = acquire(home)
    except Block:
        if window:
            # The parent can wait for and authenticate a racing owner itself.
            return
        if not path.is_file():
            raise
        client = Local(home)
        client.call("ping")
        port, token = client.owner
        if not no_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/#{token}")
        return
    with closing(lease):
        previous = check_previous(home, expected if window else None)
        app = Engine(home, agent, api_variables=api_variables, service_lease=lease)
        owned = None
        try:
            with Server(app) as srv:
                owned = publish(path, previous, {"port": srv.server_port, "token": srv.token})
                app.start()
                if not no_browser:
                    webbrowser.open(srv.url)
                elif sys.stdout:
                    print(f"Stolz AI · {srv.origin} · PID {os.getpid()}", flush=True)
                try:
                    srv.serve_forever(poll_interval=0.25)
                except KeyboardInterrupt:
                    pass
        finally:
            app.close()
            if owned and stamp(path) == owned:
                path.unlink()
                if srv.decisions.receipt:
                    ack = home / "service.stopped"
                    publish(ack, stamp(ack), {"receipt": srv.decisions.receipt})
