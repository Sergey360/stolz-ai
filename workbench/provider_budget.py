"""The local worker, the run's attempt count and the provider's daily pool are distinct."""

import re
import time
import uuid

from .paths import Block, digest
from .store import require_version

INVALID = "Проверьте общую квоту, число запросов и денежный предел."
LIMIT = "Недостаточно запросов в общей квоте. Проверьте незавершённые списания."
PRICE = "Для обязательного денежного предела нужна подтверждённая максимальная стоимость запроса."


def initialize(db):
    db.execute("""CREATE TABLE IF NOT EXISTS external_usage(
        token TEXT PRIMARY KEY, pool TEXT NOT NULL, stamp INTEGER NOT NULL,
        state TEXT NOT NULL, usd TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS usage_day ON external_usage(pool, state, stamp)")
    db.execute("""CREATE TABLE IF NOT EXISTS usage_reviews(
        token TEXT PRIMARY KEY REFERENCES external_usage(token) ON DELETE CASCADE,
        receipt TEXT UNIQUE NOT NULL, label TEXT NOT NULL, created REAL NOT NULL)""")


def config(settings, other):
    if settings is None:
        return None
    if not isinstance(settings, dict) or set(settings) - {"group", "daily", "maxUsd"}:
        raise Block(INVALID)
    group = settings.get("group")
    daily = settings.get("daily")
    maximum = settings.get("maxUsd", "")
    if (not isinstance(group, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,47}", group)
            or type(daily) is not int or not 1 <= daily <= 1000000
            or not isinstance(maximum, str)
            or maximum and not re.fullmatch(r"(?:0|[1-9]\d{0,6})(?:\.\d{1,6})?", maximum)):
        raise Block(INVALID)
    result = dict(group=group.lower(), daily=daily, maxUsd=maximum)
    for row in other:
        saved = row.get("billing")
        if saved and saved["group"] == result["group"] and saved != result:
            raise Block("Для одной группы укажите одинаковые пределы во всех подключениях.")
    return result


def view(db, settings):
    day = int(time.time()) // 86400
    used, held = db.execute(
        "SELECT count(CASE WHEN state='spent' AND stamp=? THEN 1 END), "
        "count(CASE WHEN state IN ('held','unknown') THEN 1 END) FROM external_usage WHERE pool=?",
        (day, digest(settings["group"]))).fetchone()
    return dict(**settings, held=held, spent=used, left=max(0, settings["daily"] - held - used),
                day=day, price="unknown")


def check(db, settings, count=1):
    if settings:
        if settings["maxUsd"]:
            # Model identifiers, post-paid receipts and output token limits are not price guarantees.
            raise Block(PRICE)
        status = view(db, settings)
        if count > status["left"]:
            raise Block(LIMIT)
        return status


def reserve(db, settings, token):
    """Call under the store mutex, immediately before sending. Never release on a timeout."""
    if settings:
        status = check(db, settings)
        row = db.execute("INSERT OR IGNORE INTO external_usage VALUES(?,?,?,'held',NULL)",
                         (token, digest(settings["group"]), status["day"]))
        if row.rowcount != 1:
            raise Block(LIMIT)
        if not token.startswith("studio:"):
            # Never include credentials, assignments or task content in a budget receipt.
            db.execute("INSERT INTO usage_reviews VALUES(?,?,?,?)",
                       (token, uuid.uuid4().hex, settings["group"], time.time()))
        require_version(db, 12)


def settle(db, token, usage=None):
    db.execute("UPDATE external_usage SET state='spent', usd=? WHERE token=? AND state IN ('held','unknown')",
               ((usage or {}).get("usd"), token))
    db.execute("DELETE FROM usage_reviews WHERE token=?", (token,))


def interrupted(db, token=None):
    """Only orphaned calls are reviewable. Studio has its own recovery state machine."""
    db.execute("UPDATE external_usage SET state='unknown' WHERE state='held' "
               "AND token IN (SELECT token FROM usage_reviews) AND (? IS NULL OR token=?)", (token, token))


def reviews(db):
    rows = db.execute("SELECT token, receipt, label, created FROM usage_reviews JOIN external_usage USING(token) "
                      "WHERE state='unknown' ORDER BY created,receipt LIMIT 100")
    return [dict(kind=token.partition(":")[0], receipt=receipt, group=group, created=at)
            for token, receipt, group, at in rows]


def checked(db, request):
    if request.get("reviewed") is True and isinstance(request.get("receipt"), str):
        row = db.execute("SELECT token FROM usage_reviews JOIN external_usage USING(token) "
                         "WHERE receipt=? AND state='unknown'", (request["receipt"],)).fetchone()
        if row:
            # Account for a possibly billed attempt on its original UTC day. Never replay it.
            settle(db, row[0])
            return dict(ok=True)
    raise Block("Обновите список и подтвердите сверку запроса.")


def reviewed_calls(db, calls):
    for item in calls:
        kind, _, token = item["id"].partition("/")
        prefix = "step:" if kind == "api" else "role:doc:" if item["role"] == "documentation" else "role:"
        settle(db, prefix + token)


def claim(store, settings, token, send_intent):
    """Charge only once the pre-send checks and the intent succeed, under the same mutex."""
    if not settings:
        return send_intent()
    with store.db as db:
        reserve(db, settings, token)
    try:
        send_intent()
    except Exception:
        # The transport hasn't been handed the credential or prompt yet.
        with store.db as db:
            db.execute("DELETE FROM usage_reviews WHERE token=?", (token,))
            db.execute("DELETE FROM external_usage WHERE token=? AND state='held'", (token,))
        raise


def checkpoint(db, run):
    """Same transaction as the first outgoing attempt or its authoritative reconciliation."""
    if not run["attempts"]:
        return
    entry = run["attempts"][-1]
    settings = entry["assignment"].get("billing")
    if not settings or not entry.get("sent"):
        return
    token = "studio:" + entry["id"]
    if entry["state"] == "sending" and not entry.get("reserved"):
        reserve(db, settings, token)
        entry["reserved"] = True
    if entry.get("reserved") and entry["state"] in ("received", "rejected", "reconciled", "discarded"):
        settle(db, token, (entry.get("actual") or {}).get("usage"))
