"""Single SQLite writer. A task row is the only scheduling unit, including its plan."""

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from gigacode2api.files import digest
from gigacode2api.lock import Lock

from .runner import Block


SESSION_INDEX = """CREATE TABLE IF NOT EXISTS session_owners(
    stamp TEXT NOT NULL,id TEXT NOT NULL REFERENCES tasks_v2(id) ON DELETE CASCADE,
    node TEXT NOT NULL, PRIMARY KEY(stamp,id,node))"""


def schema_level(db):
    level = db.execute("PRAGMA user_version").fetchone()[0]
    if level not in (0, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16):
        raise Block("Нужна служба, совместимая с версией профиля")
    return level


def require_version(db, level):
    if level and db.execute("PRAGMA user_version").fetchone()[0] < level:
        db.execute(f"PRAGMA user_version={level}")


def profile_version(key):
    return {"codex": 6, "qwen": 7}.get(key, 0)


def compact(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def load_task(body):
    from .planning import remember_external_targets

    task = json.loads(body)
    remember_external_targets(task)
    return task


def summary(task):
    keys = (
        "id",
        "created",
        "updated",
        "state",
        "mode",
        "route",
        "root",
        "root_id",
        "steps",
        "revision",
        "focus",
        "change",
        "lastRun",
    )
    item = {key: task[key] for key in keys if key in task}
    item.update(
        goal=(task.get("parent") or task)["goal"][:512], reason=task["reason"][:360]
    )
    if task.get("question"):
        item.update(
            questionId=task["question"]["id"], delegated=task["question"]["auto"]
        )
    # A pulse, draft save or unrelated checkbox is not a new question/result.
    state = task["state"]
    waiting = bool(task.get("question") and not item["delegated"])
    priority = (
        4
        if waiting
        else 3
        if state in ("blocked", "planning")
        else 2
        if state == "review"
        else 1
        if state in ("done", "paused")
        else 0
    )
    if priority:
        proof = (task.get("proofs") or [{}])[-1].get("snapshot")
        event = (
            item.get("questionId")
            or proof
            or [task.get("generation"), task.get("reason")]
        )
        identity = [task["id"], state, task["revision"], task.get("focus"), event]
        item["attention"] = hashlib.sha256(compact(identity).encode()).hexdigest()[:32]
        item["priority"] = priority
    if task.get("feature"):
        f = task["feature"]
        item.update(branch=f["branch"], source=f["source"], sourceId=f.get("sourceId"))
    if task.get("focus"):
        item["stage"] = task["goal"][:160]
    return item


class Store:
    def __init__(self, home, *, service_lease=None):
        self.home = Path(home).resolve()
        self.home.mkdir(mode=0o700, parents=True, exist_ok=True)
        # A launched service holds the same lease until its final receipt is durable.
        lock_path = self.home / "service.lock"
        if service_lease is not None and (
            not isinstance(service_lease, Lock) or service_lease.f.closed
            or not os.path.samestat(os.fstat(service_lease.f.fileno()), lock_path.lstat())
        ):
            raise Block("Не подтверждён владелец профиля")
        self.lock = None if service_lease is not None else Lock(lock_path)
        self.mutex = threading.RLock()
        self.epoch = uuid.uuid4().hex
        self.ticks = deque(maxlen=1024)
        self.seq = 0
        path = self.home / "workbench.sqlite"
        legacy = path.exists()
        try:
            self.db = sqlite3.connect(path, check_same_thread=False)
            self._open(legacy)
            # Additive index: no answer text, and no new task execution state.
            self.db.execute("""CREATE TABLE IF NOT EXISTS answer_receipts(
                token TEXT PRIMARY KEY, id TEXT NOT NULL REFERENCES tasks_v2(id) ON DELETE CASCADE,
                node TEXT NOT NULL, question TEXT NOT NULL, intent TEXT NOT NULL,
                UNIQUE(id,node,question))""")
            from .terminal_history import initialize

            from .terminal_requests import initialize as initialize_requests

            initialize(self.db)
            initialize_requests(self.db)
            from .terminal_forms import initialize as initialize_forms

            initialize_forms(self.db)
            from .initiative_store import initialize as initialize_initiatives

            initialize_initiatives(self.db)
        except BaseException:
            if hasattr(self, "db"):
                self.db.close()
            if self.lock is not None:
                self.lock.close()
            raise

    def _open(self, legacy):
        db = self.db
        level = schema_level(db)
        db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA secure_delete=ON;
            PRAGMA foreign_keys=ON;
        """)
        if level:
            columns = {row[1] for row in db.execute("PRAGMA table_info(cards)")}
            needs_index = not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='session_owners'"
            ).fetchone()
            if needs_index or not {"searchable", "priority"} <= columns:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    if "priority" not in columns:
                        db.execute(
                            "ALTER TABLE cards ADD COLUMN priority INTEGER NOT NULL DEFAULT 0"
                        )
                        db.execute("ALTER TABLE cards ADD COLUMN stamp TEXT")
                        db.execute(
                            "CREATE INDEX card_priority ON cards(priority DESC,modified DESC,id)"
                        )
                        db.execute(
                            "CREATE INDEX card_unread ON cards(priority) WHERE stamp IS NOT NULL AND seen IS NOT stamp"
                        )
                    if "searchable" not in columns:
                        db.execute(
                            "ALTER TABLE cards ADD COLUMN searchable TEXT NOT NULL DEFAULT ''"
                        )
                    db.execute(SESSION_INDEX)
                    for (body,) in db.execute("SELECT body FROM tasks_v2"):
                        task = json.loads(body)
                        self._card(task)
                        self._remember_sessions(task, history=True)
            return

        # A previous dispatcher must fail before it can read queued roots as flat jobs.
        # The rename, old-reader fence and summaries commit in one migration.
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS jobs (
              id TEXT PRIMARY KEY, created REAL NOT NULL, modified REAL NOT NULL,
              state TEXT NOT NULL, body TEXT NOT NULL);
            ALTER TABLE jobs RENAME TO tasks_v2;
            CREATE VIEW jobs AS SELECT 'Stolz AI 2 required' AS upgrade_required;
            CREATE INDEX eligible ON tasks_v2(state,modified);
            CREATE TABLE IF NOT EXISTS history (
              n INTEGER PRIMARY KEY, id TEXT NOT NULL, at REAL NOT NULL,
              kind TEXT NOT NULL, message TEXT NOT NULL, rev INTEGER NOT NULL);
            ALTER TABLE history ADD COLUMN node TEXT NOT NULL DEFAULT '';
            CREATE INDEX IF NOT EXISTS history_job ON history(id, n);
            CREATE TABLE IF NOT EXISTS feature_trees(id TEXT PRIMARY KEY, phase TEXT, body TEXT);
            CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE cards(
              id TEXT PRIMARY KEY REFERENCES tasks_v2(id) ON DELETE CASCADE,
              modified REAL NOT NULL, body TEXT NOT NULL, seen TEXT,priority INTEGER NOT NULL DEFAULT 0,stamp TEXT,searchable TEXT NOT NULL);
            CREATE INDEX card_time ON cards(modified DESC,id);
            CREATE INDEX card_priority ON cards(priority DESC,modified DESC,id);
            CREATE INDEX card_unread ON cards(priority) WHERE stamp IS NOT NULL AND seen IS NOT stamp;
            CREATE TABLE inbox(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT UNIQUE NOT NULL,
              id TEXT NOT NULL REFERENCES tasks_v2(id) ON DELETE CASCADE,
              node TEXT NOT NULL, rev INTEGER NOT NULL, payload TEXT NOT NULL,
              state TEXT NOT NULL, at REAL NOT NULL);
            CREATE INDEX inbox_job ON inbox(id,state,seq);
            CREATE TABLE drafts(
              address TEXT PRIMARY KEY, rev INTEGER NOT NULL, body TEXT NOT NULL,
              request TEXT, changed REAL NOT NULL);
            CREATE TABLE results(
              n INTEGER PRIMARY KEY, id TEXT NOT NULL REFERENCES tasks_v2(id) ON DELETE CASCADE,
              rev INTEGER NOT NULL, node TEXT NOT NULL, at REAL NOT NULL, body TEXT NOT NULL);
            CREATE INDEX result_job ON results(id,n);
            PRAGMA user_version=2;
        """)
        with db:
            db.execute(SESSION_INDEX)
            if legacy:
                db.execute(
                    "INSERT OR IGNORE INTO settings VALUES('legacyProfile','true')"
                )
            for (row,) in db.execute("SELECT body FROM tasks_v2"):
                task = json.loads(row)
                if (
                    legacy
                    and "scopeChoice" not in task
                    and not (
                        task.get("question")
                        or task.get("nativePending")
                        or task.get("inflight")
                    )
                ):
                    if task["state"] in ("queued", "manual", "review") and not task.get(
                        "change"
                    ):
                        task.update(
                            state="planning",
                            reason="Для продолжения выберите изменение OpenSpec.",
                        )
                    elif task["state"] == "review":
                        task.update(
                            state="paused",
                            reason="Прежний результат сохранён. Проверьте условия OpenSpec.",
                        )
                    db.execute(
                        "UPDATE tasks_v2 SET state=?,body=? WHERE id=?",
                        (task["state"], compact(task), task["id"]),
                    )
                self._card(task)
                self._remember_sessions(task, history=True)
            db.execute(
                "INSERT INTO settings VALUES('profileId',?)",
                (compact(uuid.uuid4().hex),),
            )

    def notify(self, key=None):
        with self.mutex:
            self.seq += 1
            self.ticks.append((self.seq, key))

    def cursor(self):
        return dict(epoch=self.epoch, seq=self.seq)

    def changes(self, cursor):
        """A missing or invalid cursor always requests a fresh bounded snapshot."""
        with self.mutex:
            if isinstance(cursor, dict) and cursor.get("epoch") == self.epoch:
                seq = cursor.get("seq")
                if type(seq) is int and self.seq - len(self.ticks) <= seq <= self.seq:
                    return {k for n, k in self.ticks if n > seq}
            return None

    def setting(self, key, value=None, default=None):
        with self.mutex, self.db:
            if value is not None:
                self.db.execute(
                    "INSERT OR REPLACE INTO settings VALUES (?,?)",
                    (key, json.dumps(value)),
                )
                if key == "providerTeams" and any(
                    role.get("connection") == "claude" for item in value["items"].values()
                    for role in item["roles"].values()
                ):
                    require_version(self.db, 12)
                if key == "apiModels" and any(
                        v.get("actions") or v.get("billing") or v["protocol"] not in ("chat", "responses")
                        for v in value.values()):
                    require_version(self.db, 12)
                if key == "apiModels" and any(v.get("features") for v in value.values()):
                    require_version(self.db, 10)
                if key.startswith("directories:"):
                    require_version(self.db, 15)
                if key == "workspace":
                    require_version(self.db, profile_version(value.get("connectionId")))
                self.notify()
            row = self.db.execute(
                "SELECT value FROM settings WHERE key=?", (key,)
            ).fetchone()
            return json.loads(row[0]) if row else default

    def feature(self, info, phase):
        with self.mutex, self.db:
            self.db.execute(
                "INSERT OR REPLACE INTO feature_trees VALUES (?,?,?)",
                (info["key"], phase, json.dumps(info)),
            )

    def features(self):
        with self.mutex:
            return [
                (phase, json.loads(payload))
                for phase, payload in self.db.execute(
                    "SELECT phase,body FROM feature_trees WHERE phase!='released'"
                )
            ]

    def close(self):
        self.db.close()
        if self.lock is not None:
            self.lock.close()

    def get(self, key):
        with self.mutex:
            row = self.db.execute(
                "SELECT body FROM tasks_v2 WHERE id=?", (key,)
            ).fetchone()
            if not row:
                raise Block("Задача не найдена")
            return load_task(row[0])

    def all(self, state=None):
        with self.mutex:
            return [
                load_task(row[0])
                for row in self.db.execute(
                    "SELECT body FROM tasks_v2 "
                    + ("WHERE state=? " if state else "")
                    + "ORDER BY modified DESC",
                    (state,) if state else (),
                )
            ]

    def _card(self, t):
        card = summary(t)
        searchable = "\n".join(
            str(card.get(k) or "")
            for k in (
                "goal",
                "root",
                "source",
                "branch",
                "stage",
                "change",
                "reason",
                "state",
            )
        ).casefold()
        self.db.execute(
            """INSERT INTO cards(id,modified,body,priority,stamp,searchable) VALUES(?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET modified=excluded.modified,body=excluded.body,
                  priority=excluded.priority,stamp=excluded.stamp,searchable=excluded.searchable""",
            (
                t["id"],
                t["updated"],
                compact(card),
                card.get("priority", 0),
                card.get("attention"),
                searchable,
            ),
        )

    def _remember_sessions(self, t, *, history=False):
        """Keep opaque owners in the same commit, including suspended dialogs."""
        rows = {}
        if t.get("session"):
            rows[digest(t["session"])] = t.get("focus", "")
        if history:
            parent = t.get("parent") or {}
            if parent.get("session"):
                rows[digest(parent["session"])] = ""
            plan = t.get("plan") or {}
            for entry in [*plan.get("items", []), *plan.get("retired", [])]:
                sid = (entry.get("dialog") or {}).get("session")
                if sid:
                    rows[digest(sid)] = entry["id"]
            for former in t.get("used_sessions", []):
                rows.setdefault(former, "retired")
        if rows:
            self.db.executemany(
                "INSERT OR IGNORE INTO session_owners(stamp,id,node) VALUES(?,?,?)",
                ((token, t["id"], node) for token, node in rows.items()),
            )

    def retired(self, kind, stamp):
        with self.mutex:
            return self.db.execute(
                "SELECT 1 FROM settings WHERE key=?", (kind + ":" + stamp,)
            ).fetchone() is not None

    def check_owner(self, t, sid, *, required=False):
        """A removed dialog must never become the session of a new task."""
        with self.mutex:
            if self.retired("retiredSession", digest(sid)):
                raise Block("Этот ID принадлежал удалённой задаче")
            rows = self.db.execute(
                "SELECT id,node FROM session_owners WHERE stamp=? LIMIT 2", (digest(sid),)
            ).fetchall()
            if rows and rows != [(t["id"], t.get("focus", ""))]:
                raise Block("Этот ID уже принадлежит другой задаче или этапу")
            if required and not rows:
                raise Block("Не подтверждён владелец прежнего диалога")

    @staticmethod
    def _event(body, seen):
        item = json.loads(body)
        if item.get("attention"):
            item["seen"] = seen == item["attention"]
        return item

    def cards(self, keys=None, *, offset=0, limit=120, search="", pending=False):
        with self.mutex:
            if keys is not None:
                if not keys:
                    return []
                query = "WHERE id IN (" + ",".join("?" for _ in keys) + ")"
                args = tuple(keys)
            elif search:
                query = "WHERE instr(searchable,?)>0" + (
                    " AND priority>=2" if pending else ""
                )
                args = (search.strip().casefold(),)
            else:
                query, args = "", ()
            return [
                self._event(row, seen)
                for row, seen in self.db.execute(
                    "SELECT body,seen FROM cards "
                    + query
                    + " ORDER BY modified DESC,id LIMIT ? OFFSET ?",
                    (*args, limit, offset),
                )
            ]

    def attention_counts(self):
        with self.mutex:
            pending = self.db.execute(
                "SELECT count(*) FROM cards WHERE priority>=2"
            ).fetchone()[0]
            unread = self.db.execute(
                "SELECT count(*) FROM cards WHERE stamp IS NOT NULL AND seen IS NOT stamp"
            ).fetchone()[0]
            return dict(pending=pending, unread=unread)

    def attention(self, *, offset=0, limit=120):
        """Unresolved problems survive reading, even beyond the first task page."""
        with self.mutex:
            return [
                self._event(body, seen)
                for body, seen in self.db.execute(
                    """SELECT body,seen FROM cards WHERE priority>=2 OR (priority=1 AND seen IS NOT stamp)
                   ORDER BY priority DESC,modified DESC,id LIMIT ? OFFSET ?""",
                    (limit, offset),
                )
            ]

    def mark_read(self, key, token):
        with self.mutex, self.db:
            rows = self.cards([key])
            if not rows or not token or rows[0].get("attention") != token:
                raise Block("Событие устарело. Откройте актуальную задачу.")
            self.db.execute("UPDATE cards SET seen=? WHERE id=?", (token, key))
            self.notify(key)

    def history(self, key, before=None, after=None, limit=300):
        with self.mutex:
            bounds = [key]
            where = "WHERE id=?"
            for op, value in (("<", before), (">", after)):
                if value is not None:
                    if type(value) is not int or not 0 <= value < 2**63:
                        raise Block("Недопустимый номер события")
                    where += " AND n" + op + "?"
                    bounds.append(value)
            if type(limit) is not int or not 1 <= limit <= 301:
                raise Block("Недопустимый размер страницы")
            order = "ASC" if after is not None else "DESC"
            rows = [
                dict(n=n, at=t, kind=k, text=m, rev=r, node=node)
                for n, t, k, m, r, node in self.db.execute(
                    "SELECT n,at,kind,message,rev,node FROM history "
                    + where
                    + " ORDER BY n "
                    + order
                    + " LIMIT ?",
                    (*bounds, limit),
                )
            ]
            return rows if after is not None else rows[::-1]

    def page(self, key, before=None, after=None):
        with self.mutex:
            rows = self.history(key, before, after, 61)
            items = rows[:60] if after is not None else rows[-60:]
            count = self.db.execute(
                "SELECT COUNT(*) FROM history WHERE id=?", (key,)
            ).fetchone()[0]
            return dict(items=items, more=len(rows) > 60, total=count)

    def result_page(self, key, before=None):
        with self.mutex:
            if before is not None and (
                type(before) is not int or not 0 < before < 2**63
            ):
                raise Block("Недопустимый номер результата")
            rows = self.db.execute(
                "SELECT n,at,rev,node,body FROM results WHERE id=? AND n<? ORDER BY n DESC LIMIT 6",
                (key, before or 2**63 - 1),
            ).fetchall()
            return dict(
                more=len(rows) > 5,
                items=[
                    dict(n=n, at=at, rev=rev, node=node, **json.loads(body))
                    for n, at, rev, node, body in rows[:5]
                ],
            )

    def archive(self, t):
        if not t.get("result") and not t.get("proofs"):
            return
        from .memo import summary as progress

        data = dict(
            text=t["result"],
            proofs=t["proofs"],
            modified=list(t["modified"]),
            decisions=t["decisions"][-10:],
            memory=progress(t),
            state=t["state"],
            models=t.get("appliedModels", {}),
        )
        if t.get("reviewStep"):
            from .pipeline import receipt

            data["review"] = receipt(t["reviewStep"])
        # Staged in the same commit as the mutation that replaces the result.
        t.setdefault("_archive", []).append(
            (t["revision"], t.get("focus", ""), compact(data))
        )

    def save(self, t, kind=None, msg=None, *, mutation=None, event_node=None, acknowledge=None):
        with self.mutex, self.db:
            self.write_task(t, kind, msg, mutation=mutation, event_node=event_node, acknowledge=acknowledge)

    def write_task(self, t, kind=None, msg=None, *, mutation=None, event_node=None, acknowledge=None):
        """Caller owns the mutex and transaction, including batches of new initiative roots."""
        if self.retired("removedTask", digest(t["id"])):
            raise Block("Задача удалена")
        if mutation:
            mutation(self.db)
        # Never downgrade a profile while saving a new task. Older dispatchers
        # cannot interpret a pending verification or a guarded continuation.
        required = 4 if t.get("turn") or t.get("checkRunning") else (
            3 if t.get("reviewer", {}).get("enabled") else 0
        )
        connection = t.get("connection", {})
        if t.get("routing"):
            require_version(self.db, 16)
        if t.get("directories"):
            require_version(self.db, 15)
        require_version(self.db, 8 if t.get("team") else max(required, profile_version(connection.get("id"))))
        staged = t.pop("_archive", [])
        for rev, node, body in staged:
            self.db.execute(
                "INSERT INTO results(id,rev,node,at,body) VALUES(?,?,?,?,?)",
                (t["id"], rev, node, time.time(), body),
            )
        t["updated"] = time.time()
        if t.get("released"):
            self.db.execute(
                "UPDATE feature_trees SET phase='released' WHERE id=? AND phase='removing'",
                (t["id"],),
            )
        if t.get("feature") and kind == "user" and t["generation"] == 0:
            self.db.execute(
                "UPDATE feature_trees SET phase='ready',body=? WHERE id=? AND phase='creating'",
                (json.dumps(t["feature"]), t["id"]),
            )
        self.db.execute(
            """INSERT INTO tasks_v2 VALUES (?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET modified=excluded.modified,
            state=excluded.state,body=excluded.body""",
            (
                t["id"],
                t["created"],
                t["updated"],
                t["state"],
                json.dumps(t, ensure_ascii=False),
            ),
        )
        if kind:
            self.db.execute(
                "INSERT INTO history(id,at,kind,message,rev,node) VALUES (?,?,?,?,?,?)",
                (
                    t["id"],
                    t["updated"],
                    kind,
                    msg,
                    t["revision"],
                    t.get("focus", "") if event_node is None else event_node,
                ),
            )
        self._card(t)
        self._remember_sessions(t)
        # Acknowledgements reference the job row, including a just-created job.
        # A failed receipt rolls back the job, history and inbox together.
        if acknowledge:
            acknowledge(self.db, t["id"])
        self.notify(t["id"])

    def remove(self, task):
        key = task["id"]
        with self.mutex:
            if self.get(key).get("studioReservation"):
                raise Block("Сначала сверьте незавершённый видеозаказ в сценарии.")
            db = self.db
            reset = False
            with db:
                from .initiative_store import removed

                removed(db, key)
                self._remember_sessions(task, history=True)
                db.execute(
                    "INSERT OR IGNORE INTO settings SELECT 'retiredSession:' || stamp,'true' "
                    "FROM session_owners WHERE id=?", (key,)
                )
                db.execute("INSERT INTO settings VALUES(?, 'true')", ("removedTask:" + digest(key),))
                if task.get("submitted"):
                    db.execute("INSERT INTO settings VALUES(?, 'true')",
                               ("removedSubmit:" + digest(task["submitted"]),))
                db.execute("DELETE FROM settings WHERE key=?", ("notice:" + key,))
                row = db.execute("SELECT value FROM settings WHERE key='navigation'").fetchone()
                if row:
                    nav = json.loads(row[0])
                    if nav.get("last") == key:
                        nav.update(last="", revision=nav["revision"] + 1)
                        db.execute("UPDATE settings SET value=? WHERE key='navigation'", (compact(nav),))
                        reset = True
                self.db.execute("DELETE FROM tasks_v2 WHERE id=?", (key,))
                self.db.execute("DELETE FROM history WHERE id=?", (key,))
                self.db.execute(
                    "DELETE FROM feature_trees WHERE id=? AND phase='released'", (key,)
                )
                self.db.execute(
                    "DELETE FROM drafts WHERE address LIKE ?", ("task:" + key + ":%",)
                )
            self.notify(key)
            if reset:
                self.notify()
            # The removal is already committed. A busy reader can delay WAL
            # cleanup but cannot roll back the deleted card.
            try:
                return self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
            except sqlite3.Error:
                return False
