"""Versioned local library and transactional checkpoints. Run inputs are never library fields."""

import json
import time
import uuid

from . import blueprints as bp, resources
from . import materials as mat, provider_budget, studio_actions as ops, studio_media
from . import studio_origins as origins
from .paths import Block
from .store import compact, require_version

VERSION = 10
END = ("done", "stopped")
PENDING = ("sending", "unknown", "remote", "polling", "remotePaused")
CHANGED = "Запуск изменился в другом окне. Обновите его перед действием."
UNCLEAR = "У шага нет подтверждённого ответа. Сверьте результат у получателя."


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS scenario_library (
          id TEXT, revision INTEGER, kind TEXT, name TEXT, changed REAL, body TEXT,
          PRIMARY KEY(id, revision));
        CREATE TABLE IF NOT EXISTS scenario_runs (
          id TEXT PRIMARY KEY, rev INTEGER, task TEXT REFERENCES tasks_v2(id) ON DELETE CASCADE,
          changed REAL, state TEXT, name TEXT, body TEXT);
        CREATE INDEX IF NOT EXISTS scenario_queue ON scenario_runs(state, changed);
        CREATE INDEX IF NOT EXISTS scenario_jobs ON scenario_runs(task, changed DESC);
        CREATE TABLE IF NOT EXISTS scenario_materials (
          run TEXT REFERENCES scenario_runs(id) ON DELETE CASCADE, ref TEXT, payload BLOB,
          PRIMARY KEY(run, ref));
    """)
    ops.initialize(db)
    origins.initialize(db)


def version(value):
    if any(v.get("connection") == "claude" for v in value.get("members", {}).values()):
        return ops.VERSION
    rows = value.get("inputs", []) + value.get("steps", [])
    return ops.VERSION if any(r.get("operation") or r["type"] in ops.MEDIA for r in rows) else VERSION


def safe(app, data):
    if app.api_steps.profiles.contains_key(data):
        raise Block("Уберите ключ подключения из сценария и материалов.")


def library(db):
    # Only current revisions are needed for the picker. Earlier copies remain addressable.
    rows = db.execute(
        "SELECT id, revision, kind, name FROM scenario_library AS a WHERE revision="
        "(SELECT max(b.revision) FROM scenario_library AS b WHERE a.id=b.id) ORDER BY changed DESC")
    return [dict(id=i, revision=v, kind=k, name=n) for i, v, k, n in rows]


def record(db, ref, *, latest=False):
    row = db.execute("SELECT revision, kind, body FROM scenario_library WHERE id=? " +
                     ("ORDER BY revision DESC LIMIT 1" if latest else "AND revision=?"),
                     (ref["id"],) if latest else (ref["id"], ref["revision"])).fetchone()
    if not row or latest and row[0] != ref.get("revision"):
        raise Block(bp.STALE)
    result = dict(id=ref["id"], revision=row[0], kind=row[1], value=json.loads(row[2]))
    if info := origins.lookup(db, result).get("shared"):
        result["shared"] = info
    return result


def save_library(app, data):
    db = app.store.db
    kind = bp.choice(data["kind"], ("plan", "bindings"))
    value = (bp.blueprint if kind == "plan" else bp.bindings)(data["value"])
    safe(app, value)
    rid = uuid.uuid4().hex
    revision, old = 1, None
    if data.get("id"):
        old = record(db, data, latest=True)
        if old["kind"] != kind:
            raise Block(bp.STALE)
        rid, revision = old["id"], old["revision"] + 1
    elif len(library(db)) >= 256:
        raise Block("Освободите место в библиотеке сценариев.")
    context = origins.context_for_save(app, data, value, old) if kind == "plan" else {}
    if old and value == old["value"] and context == origins.lookup(db, old):
        return old
    with db:
        db.execute("INSERT INTO scenario_library VALUES(?,?,?,?,?,?)",
                   (rid, revision, kind, value["name"], time.time(), compact(value)))
        origins.store(db, rid, revision, context)
        require_version(db, version(value))
    app.store.notify()
    result = dict(id=rid, revision=revision, kind=kind, value=value)
    if "shared" in context:
        result["shared"] = context["shared"]
    return result


def drop(app, data):
    db = app.store.db
    if data.get("confirmed") is not True:
        raise Block("Подтвердите удаление всех версий из библиотеки.")
    item = record(db, data, latest=True)
    with db:
        db.execute("DELETE FROM scenario_library WHERE id=?", (item["id"],))
    app.store.notify()
    return {"ok": True}


def reference(db, data, kind, value):
    ref = data.get(kind + "Ref")
    if not ref:
        return None
    bp.fields(ref, ("id", "revision"))
    row = record(db, ref)
    if row["kind"] != kind or row["value"] != value:
        raise Block(bp.STALE)
    return ref


def read(db, rid):
    row = db.execute("SELECT body FROM scenario_runs WHERE id=?", (rid,)).fetchone()
    if not row:
        raise Block("Этот запуск недоступен.")
    return json.loads(row[0])


def recent(db, task=None, *, offset=0):
    if type(offset) is not int or offset < 0:
        raise Block(CHANGED)
    rows = db.execute(
        "SELECT id, rev, task, changed, state, name FROM scenario_runs " +
        ("WHERE task=? " if task else "") + "ORDER BY changed DESC LIMIT 60 OFFSET ?",
        (task, offset) if task else (offset,))
    return [dict(id=i, rev=v, task=t, changed=c, state=s, name=n) for i, v, t, c, s, n in rows]


def receipts(db, task):
    """Only public step labels and addresses from the current conversation, never material bytes."""
    rows = db.execute(
        "SELECT body FROM scenario_runs WHERE task=? ORDER BY changed DESC LIMIT 6", (task["id"],))
    result = []
    for (body,) in rows:
        run = json.loads(body)
        if run["owner"]["node"] != task.get("focus", ""):
            continue
        steps = []
        for step in run["plan"]["steps"]:
            ident = step["id"]
            ref = run["selected"].get(ident)
            if ref or ident == run["step"]:
                assignment = run["recipients"][ident]
                steps.append(dict(mode=step["mode"], instruction=(step["instruction"] or step["name"])[:180],
                                  name=assignment.get("label"), model=assignment.get("model", {}).get("id"),
                                  version=run["materials"][ref]["version"] if ref else None))
        result.append(dict(id=run["id"], name=run["plan"]["name"], state=run["state"], steps=steps[-3:]))
    return result


def load_material(db, run, ref):
    row = db.execute("SELECT payload FROM scenario_materials WHERE run=? AND ref=?",
                     (run["id"], ref)).fetchone()
    if not row or len(row[0]) != run["materials"][ref]["size"]:
        raise Block("Выбранная версия недоступна.")
    return row[0]


def describe(run, *, compact_view=False):
    # No opaque owner tokens, prompts from the parent, CLI sessions, grants or server-side seals.
    result = {k: run[k] for k in ("id", "rev", "task", "changed", "state", "step", "reason",
                                   "selected", "pendingApproval", "calls", "limit", "pause", "planRef", "bindingsRef")}
    result["name"] = run["plan"]["name"]
    if run.get("trial"):
        result["trial"] = True
    if not compact_view:
        if "share" in run:
            result["shared"] = run["share"]["origin"]
            result["reviewed"] = run["share"]["approved"]
        attempts = []
        for attempt in run["attempts"]:
            current = dict(attempt, assignment=dict(attempt["assignment"]))
            current["assignment"].pop("authRef", None)
            attempts.append(current)
        result.update(plan=run["plan"], bindings=run["bindings"], materials=run["materials"],
                      recipients=run["recipients"], attempts=attempts, feedback=run["feedback"],
                      changes=run.get("changes", []))
    return result


def write(db, run, additions=()):
    if run["state"] not in PENDING:
        run.pop("mediaHold", None)
    provider_budget.checkpoint(db, run)
    rev = run["rev"]
    run["rev"] = rev + 1
    run["changed"] = time.time()
    data = (run["id"], run["rev"], run["task"], run["changed"],
            run["state"], run["plan"]["name"], compact(run))
    if rev:
        row = db.execute("UPDATE scenario_runs SET rev=?,task=?,changed=?,state=?,name=?,body=? "
                         "WHERE id=? AND rev=?", (*data[1:], run["id"], rev))
        if row.rowcount != 1:
            raise Block(CHANGED)
    else:
        db.execute("INSERT INTO scenario_runs VALUES(?,?,?,?,?,?,?)", data)
    for ref, payload in additions:
        studio_media.write(db, run["id"], ref, payload)
    require_version(db, max(version(run["plan"]), version(run["bindings"])))


def save(app, run, additions=(), mutation=None):
    if additions and any(isinstance(v, studio_media.Spool) for _, v in additions):
        # A single staged version may be referenced twice in one transaction. Count both copies.
        moving = {v for _, v in additions if isinstance(v, studio_media.Spool)}
        studio_media.quota(app, sum(len(v) for _, v in additions), exclude=run["id"], moving=moving)
    task = None
    if run["task"] and run["state"] not in PENDING and run.pop("heldTree", False):
        task = app.store.get(run["task"])
        if task.get("studioReservation") != run["id"]:
            raise Block(CHANGED)
        del task["studioReservation"]
    with app.store.db as db:
        write(db, run, additions)
        if mutation:
            mutation(db)
        if task:
            app.store.write_task(task)
    if task:
        resources.release_owner(app.home, task)
    app.store.notify(run["task"])
    app.wake.set()


def selected(run, step):
    refs = run["selected"]
    if any(n not in refs or n in run["pendingApproval"] for n in step["needs"]):
        raise Block(bp.POSITION)
    return {n: refs[n] for n in step["needs"]}


def current(run, ident=None):
    ident = ident or run["step"]
    for row in run["plan"]["steps"]:
        if row["id"] == ident and row["enabled"]:
            return row
    raise Block(bp.POSITION)


def invalidate(run):
    """Only dependants of superseded inputs lose their active result, in topological order."""
    for row in run["plan"]["steps"]:
        ref = run["selected"].get(row["id"])
        if ref and any(run["selected"].get(source) != used
                       for source, used in run["materials"][ref]["uses"].items()):
            del run["selected"][row["id"]]
    run["pendingApproval"] = {k: v for k, v in run["pendingApproval"].items() if run["selected"].get(k) == v}


def attach(run, ident, value, uses, source):
    if (len(run["materials"]) >= 300
            or sum(m["size"] for m in run["materials"].values()) + len(value.data) > mat.MAX_RUN):
        raise Block("Достигнут лимит материалов запуска. Начните новый запуск.")
    ref = uuid.uuid4().hex
    number = 1 + sum(m["origin"] == ident for m in run["materials"].values())
    run["materials"][ref] = dict(origin=ident, version=number, uses=uses, by=source, at=time.time(),
                                  size=len(value.data), **value.meta)
    run["selected"][ident] = ref
    invalidate(run)
    return ref, value.data


def advance(run, *, hold=False):
    """The first unresolved step always wins, regardless of available worker slots."""
    unfilled = next((s for s in run["plan"]["steps"] if s["enabled"] and
                     (s["id"] not in run["selected"] or s["id"] in run["pendingApproval"])), None)
    if unfilled and unfilled["id"] in run["pendingApproval"]:
        run.update(step=unfilled["id"], reason="", pause=False, state="approval")
    elif unfilled:
        run.update(step=unfilled["id"], reason="", pause=False, state="paused" if hold else
                   "waiting" if unfilled["mode"] == "manual" else "ready")
    else:
        run.update(state="done", pause=False, reason="", step="")


def requires_approval(row):
    return row["next"] == "ask" or bool(row["accept"]) or row["mode"] == "author" or row["type"] == "evidence"


def accept(run, row, attempt, payload, actual=None):
    if attempt["uses"] != selected(run, row):
        raise Block(CHANGED)
    value = payload if isinstance(payload, mat.Value) else mat.generated(row["type"], payload)
    if value.meta["type"] != row["type"]:
        raise Block(mat.OUTPUT)
    ops.output_check(row, value)
    addition = attach(run, row["id"], value, attempt["uses"], attempt["id"])
    attempt.update(state="received", result=addition[0], actual=actual or {}, finished=time.time())
    run["feedback"].pop(row["id"], None)
    # The author may have read the project. Its answer needs the owner's explicit release.
    if requires_approval(row):
        run["pendingApproval"][row["id"]] = addition[0]
        run.update(state="approval", pause=False, reason="", step=row["id"])
    else:
        advance(run, hold=run["pause"])
    return addition
