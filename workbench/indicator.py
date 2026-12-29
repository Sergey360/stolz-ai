"""Neutral event delivery for the current desktop. Only the service touches SQLite."""

import json

from . import preferences
from .paths import Block

DEFAULTS = {"revision": 0, "tray": True, "shortcut": True, "notifications": False}


def settings(store):
    row = store.setting("desktopOptions", default={})
    if not isinstance(row, dict):
        raise Block("Проверьте параметры окна")
    return {
        k: row[k] if type(row.get(k)) is type(v) else v for k, v in DEFAULTS.items()
    }


def configure(store, data):
    with store.mutex:
        if data.get("profile") != store.setting("profileId"):
            raise Block("Профиль окна изменился")
        current = settings(store)
        preferences.compare(current, data.get("revision"))
        key = data.get("key")
        if (
            key not in ("tray", "shortcut", "notifications")
            or type(data.get("value")) is not bool
        ):
            raise Block("Проверьте параметр окна")
        current[key] = data["value"]
        current["revision"] += 1
        return store.setting("desktopOptions", current)


def claim(store, changes):
    """Claim a bounded batch before asking the OS. Never replay a backlog."""
    if not changes or len(changes) > 90:
        return None
    ids = [k for k in changes if k]
    if not ids:
        return None
    marks = ",".join("?" for _ in ids)
    query = f"""SELECT id, stamp, priority, json_extract(body, '$.state')
               FROM cards WHERE id IN ({marks}) AND stamp IS NOT NULL AND seen IS NOT stamp
               AND COALESCE(json_extract(body, '$.delegated'),0) = 0
               ORDER BY priority DESC,modified DESC,id"""
    picked = []
    with store.db as db:
        for key, stamp, priority, state in db.execute(query, ids).fetchall():
            if priority < 2 and state != "done":
                continue
            # This entry is deliberately independent of the read/unread flag.
            # A user can still find the same question after OS delivery fails.
            marker = "notice:" + key
            token = json.dumps(stamp)
            if db.execute(
                "SELECT 1 FROM settings WHERE key=? AND value=?", (marker, token)
            ).fetchone():
                continue
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (marker, token))
            picked.append(
                {
                    "id": key,
                    "event": stamp,
                    "kind": "question"
                    if priority == 4
                    else "result"
                    if state == "done"
                    else "action",
                }
            )
    if len(picked) > 1:
        return {"kind": "batch"}
    return picked[0] if picked else None


def feed(store, data):
    """No titles, paths, response text or history in the system menu."""
    with store.mutex:
        cursor = store.cursor()
        profile = store.setting("profileId")
        if data.get("profile", profile) != profile:
            raise Block("Профиль окна изменился")
        if cursor == data.get("cursor") and not data.get("force"):
            return {"idle": True}
        config = settings(store)
        result = {
            "cursor": cursor,
            "profile": profile,
            "options": config,
            "language": preferences.get(store)["language"],
            "counts": store.attention_counts(),
        }
        result["counts"]["questions"] = store.db.execute(
            "SELECT count(*) FROM cards WHERE priority=4"
        ).fetchone()[0]
        changes = store.changes(data.get("cursor"))
        if data.get("cursor") is not None and (changes is None or len(changes) > 90):
            result["gap"] = True
        if (
            data.get("allow") is True
            and config["notifications"]
            and data.get("revision") == config["revision"]
        ):
            result["notice"] = claim(store, changes)
        return result


def target(store, data):
    """Read-only check. The client's subsequent snapshot must still match."""
    with store.mutex:
        key, stamp = data.get("id"), data.get("event")
        if not key or not stamp or data.get("profile") != store.setting("profileId"):
            return {"current": False}
        cards = store.cards([key])
        return {
            "current": bool(
                cards
                and cards[0].get("attention") == stamp
                and not cards[0].get("delegated")
            )
        }
