"""Resource leases across controllers belonging to the same OS user."""

import json
import os
import sqlite3
import tempfile
import uuid
from contextlib import closing
from pathlib import Path
from .paths import digest, folder, identity
from .store import Lock
from .runner import Block

# Keep ownership separate from the temporary lease. Only opaque resource keys,
# the owner's namespace and task id are stored in this per-user directory.
DIRECTORY = Path.home() / ".stolz-ai" / "ownership"


def namespace(home):
    return digest(os.path.normcase(str(home)))


def retained(t):
    if (
        t.get("studioReservation")
        or t.get("nativePending")
        or t.get("checkRunning")
        or t.get("turnUnknown")
        or t.get("inflight")
        or t.get("packageIntent")
        or (t.get("compaction") or {}).get("state") in ("sending", "unknown")
        or t.get("syncIntent")
        or (t.get("delivery") or {}).get("phase") in ("sending", "uncertain")
    ):
        return True
    if t["state"] == "cancelled":
        return False
    return bool(
        t.get("question")
        or t.get("pendingCheck")
        or t.get("resumeTurn")
        or (
            t.get("reviewer", {}).get("enabled")
            and t["state"] != "done"
            and (
                t.get("reviewStep") or t.get("reviewFiles") or t.get("formatCorrection")
            )
        )
        or t.get("focus")
        or t.get("recovered")
        or (t.get("plan") or {}).get("status") in ("approved", "integrating")
    )


def database():
    root = DIRECTORY
    root.mkdir(exist_ok=True, mode=0o700, parents=True)
    folder(str(root))
    path = root / "owners.db"
    if path.is_symlink() or path.exists() and not path.is_file():
        raise Block("Проверьте хранилище владельцев ресурсов")
    return sqlite3.connect(path, timeout=1)


def release_owner(home, task):
    """Call only after the durable transition resolving the last outstanding effect."""
    if retained(task) or not (DIRECTORY / "owners.db").exists():
        return
    with closing(database()) as db, db:
        db.execute(
            "DELETE FROM reservations WHERE profile=? AND task=?",
            (namespace(home), task["id"]),
        )


def recover(store):
    """Close the crash window after a terminal save but before releasing the reservation."""
    if not (DIRECTORY / "owners.db").exists():
        return
    with closing(database()) as db, db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='reservations'"
        ).fetchone():
            return
        profile = namespace(store.home)
        for (key,) in db.execute(
            "SELECT task FROM reservations WHERE profile=?", (profile,)
        ).fetchall():
            try:
                task = store.get(key)
            except Block:
                if not store.retired("removedTask", digest(key)):
                    continue
                task = {"state": "cancelled"}
            if not retained(task) and task["state"] != "running":
                db.execute(
                    "DELETE FROM reservations WHERE profile=? AND task=?",
                    (profile, key),
                )


class Lease(list):
    reservation = None


def write_paths(task):
    return ({task["root"], (task.get("parent") or task)["note"]}
            | {r["path"] for r in task.get("directories", []) if r["mode"] == "write"}) - {""}


def claims(task):
    """Exclusive keys, plus nonexclusive ancestor keys. Never record private paths."""
    exact = set()
    above = set()

    def physical(p):
        return digest(str(identity(p)))

    for path in write_paths(task):
        p = Path(path)
        exact.add(digest(os.path.normcase(str(p))))
        exact.add(digest(physical(p.parent) + "/" + p.name.casefold()))
        if p.exists():
            exact.add(physical(p))
        above.update(physical(a) for a in p.parents)
    feature = task.get("feature") or {}
    for key in feature.get("resources", []):
        exact.add(digest("shared/" + key))
    if task["check"]:
        exact.add(digest("check/" + task["check"]))
    return exact, above


def acquire(task, home=None, *, hold=False):
    """Reserve before executing and keep the OS lock until every live writer exits."""
    root = DIRECTORY
    exact, above = claims(task)
    locks = Lease()
    own = (namespace(home), task["id"]) if home else None
    try:
        with closing(database()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS owners(id TEXT PRIMARY KEY,keys TEXT,parents TEXT)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS reservations(profile TEXT,task TEXT,keys TEXT,parents TEXT,PRIMARY KEY(profile,task))"
            )
            db.execute("BEGIN IMMEDIATE")
            for profile, key, keys, parents in db.execute(
                "SELECT profile,task,keys,parents FROM reservations"
            ):
                if own == (profile, key):
                    continue
                required = json.loads(keys)
                if exact.intersection(
                    required + json.loads(parents)
                ) or above.intersection(required):
                    raise Block("Ресурс закреплён за другой задачей до сверки")
            rows = db.execute("SELECT id,keys,parents FROM owners").fetchall()
            for uid, keys, parents in rows:
                if not (
                    exact.intersection(json.loads(keys) + json.loads(parents))
                    or above.intersection(json.loads(keys))
                ):
                    continue
                holder = Lock(root / (uuid.UUID(uid).hex + ".lease"))
                holder.close()
                db.execute("DELETE FROM owners WHERE id=?", (uid,))
            # Keep previous-version locks for compatibility with existing controllers.
            for path in sorted(write_paths(task)):
                locks.append(
                    Lock(
                        Path(tempfile.gettempdir()).resolve()
                        / ("aw-owner-" + digest(os.path.normcase(path)))
                    )
                )
            if hold and own:
                locks.reservation = own
                db.execute(
                    "INSERT OR REPLACE INTO reservations VALUES(?,?,?,?)",
                    (*own, json.dumps(sorted(exact)), json.dumps(sorted(above))),
                )
            uid = uuid.uuid4().hex
            locks.append(Lock(root / (uid + ".lease")))
            db.execute(
                "INSERT INTO owners VALUES(?,?,?)",
                (uid, json.dumps(sorted(exact)), json.dumps(sorted(above))),
            )
        return locks
    except (Block, sqlite3.OperationalError):
        for lock in locks:
            lock.close()
        return None
    except BaseException:
        for lock in locks:
            lock.close()
        raise


def release(locks, *, keep=True):
    if not locks:
        return
    path = Path(locks[-1].f.name)
    for lock in locks:
        lock.close()
    try:
        with closing(sqlite3.connect(path.parent / "owners.db", timeout=0.4)) as db, db:
            db.execute("DELETE FROM owners WHERE id=?", (path.stem,))
            if not keep and locks.reservation:
                db.execute(
                    "DELETE FROM reservations WHERE profile=? AND task=?",
                    locks.reservation,
                )
        path.unlink(missing_ok=True)
    except (OSError, sqlite3.Error):
        # Recovery checks the kernel lease when a conflicting request arrives.
        pass
