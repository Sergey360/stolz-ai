"""SQLite ownership and immutable plan and output records for initiatives."""

import json
import time
import uuid

from . import initiative_plan as plan
from .paths import digest
from .store import compact, require_version

VERSION = 11


def initialize(db):
    # Creation is additive. Fence out older dispatchers only on first approval.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS initiatives (
          id TEXT PRIMARY KEY, project TEXT NOT NULL, rev INTEGER NOT NULL,
          changed REAL NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS initiatives_project ON initiatives(project, changed DESC);
        CREATE INDEX IF NOT EXISTS initiatives_queue ON initiatives(state, changed);
        CREATE TABLE IF NOT EXISTS initiative_members (
          task TEXT PRIMARY KEY REFERENCES tasks_v2(id) ON DELETE CASCADE,
          owner TEXT NOT NULL REFERENCES initiatives(id) ON DELETE CASCADE,
          node TEXT NOT NULL, UNIQUE(owner, node));
        CREATE TABLE IF NOT EXISTS initiative_history (
          owner TEXT NOT NULL REFERENCES initiatives(id) ON DELETE CASCADE,
          version INTEGER NOT NULL, changed REAL NOT NULL, body TEXT NOT NULL,
          PRIMARY KEY(owner,version));
        CREATE TABLE IF NOT EXISTS initiative_materials (
          owner TEXT NOT NULL REFERENCES initiatives(id) ON DELETE CASCADE,
          ref TEXT NOT NULL, node TEXT NOT NULL, version INTEGER NOT NULL,
          changed REAL NOT NULL, body TEXT NOT NULL, PRIMARY KEY(owner,ref),
          UNIQUE(owner,node,version));
        CREATE TABLE IF NOT EXISTS initiative_receipts (
          owner TEXT NOT NULL REFERENCES initiatives(id) ON DELETE CASCADE,
          token TEXT NOT NULL, intent TEXT NOT NULL, PRIMARY KEY(owner,token));
    """)


def create(ident, project):
    return dict(id=plan.key(ident), rev=0, version=0, project=project["key"], root=project["root"],
                state="draft", reason="", cursor="", plan=None, draft=None, accepted={}, transfers={},
                revoked=[], issued={}, review=None, retiring=[], planner=None, changed=0)


def get(db, ident, *, optional=False):
    row = db.execute("SELECT body FROM initiatives WHERE id=?", (plan.key(ident),)).fetchone()
    if optional and not row:
        return None
    plan.ensure(row, "missing")
    return json.loads(row[0])


def membership(db, task):
    row = db.execute("SELECT owner,node FROM initiative_members WHERE task=?", (task,)).fetchone()
    return row or (None, None)


def recent(db, project):
    return [json.loads(row[0]) for row in db.execute(
        "SELECT body FROM initiatives WHERE project=? ORDER BY changed DESC", (project,)
    )]


def write(db, group):
    """The caller owns both the writer mutex and the outer SQLite transaction."""
    rev = group["rev"]
    group.update(rev=rev + 1, changed=time.time())
    values = (group["id"], group["project"], group["rev"], group["changed"], group["state"], compact(group))
    if not rev:
        db.execute("INSERT INTO initiatives VALUES(?,?,?,?,?,?)", values)
    else:
        updated = db.execute("UPDATE initiatives SET project=?,rev=?,changed=?,state=?,body=? "
                             "WHERE id=? AND rev=?", (*values[1:], group["id"], rev))
        plan.ensure(updated.rowcount == 1, "stale")


def save(app, group):
    with app.store.db as db:
        write(db, group)
    app.store.notify()
    app.wake.set()


def version(db, group):
    group["version"] += 1
    write(db, group)
    db.execute("INSERT INTO initiative_history VALUES(?,?,?,?)", (
        group["id"], group["version"], group["changed"], compact(group["plan"])
    ))
    require_version(db, VERSION)


def history(db, group, number):
    plan.ensure(type(number) is int)
    row = db.execute("SELECT changed,body FROM initiative_history WHERE owner=? AND version=?",
                     (group["id"], number)).fetchone()
    plan.ensure(row, "missing")
    return dict(version=number, changed=row[0], plan=json.loads(row[1]))


def new_output(db, group, node, body):
    count, size = db.execute("SELECT COUNT(*),coalesce(sum(length(body)),0) FROM initiative_materials "
                             "WHERE owner=?", (group["id"],)).fetchone()
    plan.ensure(count < 2000 and size + len(compact(body)) < 32_000_000, "limit")
    number = db.execute("SELECT coalesce(max(version),0)+1 FROM initiative_materials WHERE owner=? AND node=?",
                        (group["id"], node)).fetchone()[0]
    ref = uuid.uuid4().hex
    db.execute("INSERT INTO initiative_materials VALUES(?,?,?,?,?,?)", (
        group["id"], ref, node, number, time.time(), compact(body)
    ))
    return dict(ref=ref, version=number, signature=digest(compact(body["content"])))


def output(db, group, ref):
    row = db.execute("SELECT node,version,changed,body FROM initiative_materials WHERE owner=? AND ref=?",
                     (group["id"], plan.key(ref))).fetchone()
    plan.ensure(row, "missing")
    return dict(ref=ref, node=row[0], version=row[1], changed=row[2], **json.loads(row[3]))


def outputs(db, group, ident):
    return [dict(ref=r[0], version=r[1], changed=r[2]) for r in db.execute(
        "SELECT ref,version,changed FROM initiative_materials WHERE owner=? AND node=? ORDER BY version DESC",
        (group["id"], ident),
    )]


def repeated(db, group, data):
    token = plan.key(data.get("token"))
    intent = digest(json.dumps(data, sort_keys=True))
    row = db.execute("SELECT intent FROM initiative_receipts WHERE owner=? AND token=?",
                     (group["id"], token)).fetchone()
    plan.ensure(not row or row[0] == intent, "stale")
    return row is not None


def receipt(db, group, data):
    db.execute("INSERT INTO initiative_receipts VALUES(?,?,?)",
               (group["id"], plan.key(data.get("token")), digest(json.dumps(data, sort_keys=True))))


def removed(db, task):
    """Keep the unsatisfied obligation, clear authority and stop scheduling before the FK cascade."""
    owner, node = membership(db, task)
    if not owner:
        return
    group = get(db, owner)
    group["accepted"].pop(node, None)
    group["issued"].pop(node, None)
    group["transfers"].pop(node, None)
    group.update(reason="removed", review=None, serial=False)
    if group["state"] == "running":
        group["state"] = "paused"
    write(db, group)
