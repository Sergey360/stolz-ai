"""Profile-local destinations shared by the browser and the native client."""

import hmac
import re
import secrets
import time
from itertools import islice
from threading import Lock

from . import preferences
from .paths import Block, folder, identity
from .profile import policy, validate

VERSION = 1
LIFETIME = 15
SESSION_IDLE = 7 * 86400
EXCHANGE = {"view-issue", "view-status", "view-cancel", "view-confirm", "view-studio"}
SHAPE = {
    "picker": (),
    "project": ("project",),
    "task": ("project", "id"),
    "stage": ("project", "id", "node"),
}
UNAVAILABLE = "Цель окна недоступна. Выберите проект или задачу заново."


def base(store):
    return {
        "v": VERSION,
        "profile": store.setting("profileId"),
        "instance": store.epoch,
    }


def key_for(row):
    return preferences.project_key(
        row.get("source") or row["root"], row.get("sourceId") or row["root_id"]
    )


def project_rows(store, key):
    # Include tasks imported without a navigation entry, even past the first page.
    offset = 0
    while True:
        page = store.cards(offset=offset, limit=120)
        yield from (row for row in page if key_for(row) == key)
        if len(page) < 120:
            return
        offset += len(page)


def _hex(value, size=32):
    return (
        isinstance(value, str)
        and len(value) == size
        and bool(re.fullmatch("[0-9a-f]+", value))
    )


class ListingPaths:
    """One read-only page under the store mutex. Never retain across requests."""

    def __init__(self):
        self.roots = {}
        self.projects = {}

    def root_id(self, path):
        if path not in self.roots:
            self.roots[path] = identity(folder(path))
        return self.roots[path]

    def project_key(self, home, path, policy_version):
        scope = (home, path, policy_version)
        if scope not in self.projects:
            self.projects[scope] = preferences.describe(home, path)["key"]
        return self.projects[scope]


def _resolve(store, target, *, full, listing=None):
    if not isinstance(target, dict) or type(target.get("v")) is not int:
        raise Block(UNAVAILABLE)
    kind = target.get("kind")
    if not isinstance(kind, str) or kind not in SHAPE:
        raise Block(UNAVAILABLE)
    header = base(store)
    if any(target.get(k) != v for k, v in header.items()):
        raise Block(UNAVAILABLE)
    fields = SHAPE[kind]
    if kind in ("task", "stage") and "event" in target:
        fields += ("event",)
    if set(target) != {"kind", *header, *fields} or any(
        not _hex(target[name], 64 if name == "project" else 32) for name in fields
    ):
        raise Block(UNAVAILABLE)
    if kind == "picker":
        return
    key = target["project"]
    known = preferences.groups(store)["projects"].get(key)
    if known and known.get("hidden"):
        raise Block(UNAVAILABLE)
    limits, current_policy = policy(store.home)
    if "read" in limits["disabled"]:
        raise Block(UNAVAILABLE)
    if kind == "project":
        if known:
            path = known["root"]
        else:
            row = next(project_rows(store, key), None)
            if not row:
                raise Block(UNAVAILABLE)
            path = row.get("source") or row["root"]
    else:
        task = store.get(target["id"])
        feature = task.get("feature") or {}
        path = feature.get("source") or task["root"]
        if (
            preferences.project_key(path, feature.get("sourceId") or task["root_id"])
            != key
        ):
            raise Block(UNAVAILABLE)
        if kind == "stage" and not any(
            x["id"] == target["node"] for x in (task.get("plan") or {}).get("items", ())
        ):
            raise Block(UNAVAILABLE)
        if "event" in target:
            cards = store.cards([task["id"]])
            if (
                not cards
                or cards[0].get("attention") != target["event"]
                or cards[0].get("delegated")
            ):
                raise Block(UNAVAILABLE)
            if target.get("node", "") != (task.get("focus") or ""):
                raise Block(UNAVAILABLE)
        if full:
            validate(store.home, task, "read")
        elif current_policy != task["policy"]:
            raise Block(UNAVAILABLE)
        else:
            paths = listing if listing is not None else ListingPaths()
            if paths.root_id(task["root"]) != task["root_id"]:
                raise Block(UNAVAILABLE)
    # A full open, edit or navigation never trusts a list-time observation.
    if full or listing is None:
        actual = preferences.describe(store.home, path)["key"]
    else:
        actual = listing.project_key(store.home, path, current_policy)
    if actual != key:
        raise Block(UNAVAILABLE)


def check(store, target, *, full=True, listing=None):
    """No fallback by name, by path or by last use. Never echo an untrusted target."""
    with store.mutex:
        try:
            _resolve(store, target, full=full, listing=listing)
        except (Block, OSError, KeyError, TypeError, ValueError):
            raise Block(UNAVAILABLE) from None
        return dict(target)


def resolve(store, target, *, offset=0):
    from .workspace import card

    if type(offset) is not int or not 0 <= offset < 2**31:
        raise Block(UNAVAILABLE)
    with store.mutex:
        result = {"target": check(store, target)}
        if target["kind"] == "project":
            rows = list(
                islice(project_rows(store, target["project"]), offset, offset + 121)
            )
            result.update(items=[card(row) for row in rows[:120]], more=len(rows) > 120)
        return result


class Windows:
    """The presentation number never grants access. One sequence per running profile."""

    def __init__(self):
        self.lock = Lock()
        self.serial = 0
        self.studio = {}
        self.attempts = {}
        self.sessions = {}

    def assign(self, store):
        with store.mutex, self.lock:
            self.serial += 1
            return dict(base(store), number=self.serial)

    def expire(self, now):
        for ticket, (deadline, _) in list(self.studio.items()):
            if deadline <= now:
                del self.studio[ticket]
        for attempt, record in list(self.attempts.items()):
            if record["until"] <= now:
                del self.attempts[attempt]
        for token, deadline in list(self.sessions.items()):
            if deadline <= now:
                del self.sessions[token]

    def authorized(self, token):
        if not token:
            return False
        with self.lock:
            now = time.monotonic()
            if now >= self.sessions.get(token, 0):
                self.sessions.pop(token, None)
                return False
            self.sessions[token] = now + SESSION_IDLE
            return True

    def issue_studio(self, task=""):
        # Only the single-use grant travels in the URL. Resolve the task after exchange.
        with self.lock:
            now = time.monotonic()
            self.expire(now)
            if len(self.studio) >= 16 or len(self.sessions) >= 256:
                raise Block(UNAVAILABLE)
            ticket = secrets.token_urlsafe(32)
            self.studio[ticket] = (now + LIFETIME, task)
            return ticket

    def exchange(self, store, method, data, token):
        if method == "view-studio":
            with self.lock:
                now = time.monotonic()
                self.expire(now)
                pending = self.studio.pop(token, None) if not data else None
                if not pending or len(self.sessions) >= 256:
                    raise Block(UNAVAILABLE)
                child = secrets.token_urlsafe(32)
                self.sessions[child] = now + SESSION_IDLE
                return {"child": child, **({"task": pending[1]} if pending[1] else {})}
        attempt = data.get("attempt")
        if not _hex(attempt) or not token:
            raise Block(UNAVAILABLE)
        with store.mutex, self.lock:
            now = time.monotonic()
            self.expire(now)
            row = self.attempts.get(attempt)
            if method == "view-issue":
                if row or len(self.attempts) >= 512 or len(self.sessions) >= 256:
                    raise Block(UNAVAILABLE)
                target = check(store, data.get("target"))
                ticket = secrets.token_urlsafe(32)
                self.attempts[attempt] = {
                    "owner": token,
                    "target": target,
                    "until": now + LIFETIME,
                    "status": "ready",
                    "ticket": ticket,
                }
                return {"ticket": ticket, "attempt": attempt, "ttl": LIFETIME}
            if method == "view-confirm":
                if (
                    not row
                    or row["status"] != "pending"
                    or not hmac.compare_digest(token, row["child"])
                    or len(self.sessions) >= 256
                ):
                    raise Block(UNAVAILABLE)
                target = check(store, row["target"])
                self.sessions[row.pop("child")] = now + SESSION_IDLE
                row.update(status="opened", until=now + LIFETIME)
                return {"target": target}
            if not row:
                return {"status": "expired"}
            if not hmac.compare_digest(row["owner"], token):
                raise Block(UNAVAILABLE)
            if method == "view-cancel" and row["status"] != "opened":
                del self.attempts[attempt]
                return {"status": "cancelled"}
            return {"status": row["status"]}

    def redeem(self, store, attempt, ticket):
        # Consume before validation. Only this call can move "ready" to "pending".
        with store.mutex, self.lock:
            self.expire(time.monotonic())
            row = self.attempts.get(attempt)
            if (
                not row
                or row["status"] != "ready"
                or not hmac.compare_digest(row["ticket"], ticket)
            ):
                raise Block(UNAVAILABLE)
            del row["ticket"]
            row["status"] = "denied"
            check(store, row["target"])
            row.update(status="pending", child=secrets.token_urlsafe(32))
            return row["child"]
