"""Opaque per-profile event cursors, independent of process lifetime."""

import hmac
import re

from .terminal_protocol import CURSOR, require, valid


def initialize(db):
    # These are additive: no flags on old tasks, no event or message copies.
    # History IDs are global and interleaved. A numerical gap is not evidence
    # of loss. Invalidate only the affected task when its journal is pruned.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS terminal_meta(
            singleton INTEGER PRIMARY KEY CHECK(singleton=1), seed BLOB NOT NULL);
        INSERT OR IGNORE INTO terminal_meta VALUES(1,randomblob(32));
        CREATE TABLE IF NOT EXISTS terminal_epochs(
            id TEXT PRIMARY KEY REFERENCES tasks_v2(id) ON DELETE CASCADE,
            stamp BLOB NOT NULL);
        CREATE TRIGGER IF NOT EXISTS terminal_history_cut AFTER DELETE ON history
        BEGIN
            INSERT OR REPLACE INTO terminal_epochs
                SELECT id,randomblob(16) FROM tasks_v2 WHERE id=OLD.id;
        END;
        CREATE TRIGGER IF NOT EXISTS terminal_history_edit AFTER UPDATE ON history
        BEGIN
            INSERT OR REPLACE INTO terminal_epochs
                SELECT id,randomblob(16) FROM tasks_v2 WHERE id IN (OLD.id, NEW.id);
        END;
    """)


class Log:
    def __init__(self, store, key, node):
        self.db = store.db
        self.key = key
        self.node = node
        seed, stamp = self.db.execute(
            "SELECT seed,(SELECT stamp FROM terminal_epochs WHERE id=?) FROM terminal_meta",
            (key,),
        ).fetchone()
        scope = f"v1/{store.setting('profileId')}/{key}/{node}/".encode("ascii")
        self.mac = hmac.new(seed, scope + (stamp or b""), "sha256")
        self.where = "id=?" + (" AND node=?" if node else "")
        self.params = (key, node) if node else (key,)

    def cursor(self, number):
        mac = self.mac.copy()
        mac.update(number.to_bytes(8, "big"))
        return f"{number:016x}_{mac.hexdigest()}"

    def snapshot(self):
        number = self.db.execute(
            "SELECT COALESCE(MAX(n),0) FROM history WHERE " + self.where, self.params
        ).fetchone()[0]
        return self.cursor(number)

    def page(self, after):
        number = 0
        if after is not None:
            require(
                valid(CURSOR, after) and re.fullmatch("[0-7][0-9a-f]{15}_[0-9a-f]{64}", after),
                "cursor",
            )
            number = int(after[:16], 16)
            require(hmac.compare_digest(self.cursor(number), after), "cursor")
        rows = self.db.execute(
            "SELECT n,at,kind,rev,node FROM history WHERE "
            + self.where
            + " AND n>? ORDER BY n LIMIT 64",
            (*self.params, number),
        )
        events = [
            {
                "id": self.key,
                "node": node,
                "cursor": self.cursor(n),
                "type": kind,
                "revision": rev,
                "at": at,
            }
            for n, at, kind, rev, node in rows
        ]
        return {"items": events, "cursor": events[-1]["cursor"] if events else self.cursor(number)}
