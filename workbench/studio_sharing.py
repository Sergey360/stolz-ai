"""Local file exchange. Views live in one owner service, only a confirmed import is persistent."""

import json
import re
import time
import uuid

from . import blueprints as bp, profile, scenario_store as library
from . import studio_actions as ops, studio_origins as origins, studio_template as schema
from .paths import Block, digest
from .store import compact

TTL = 15 * 60
MAX_VIEWS = 16
CONFIRM = "Подтвердите показанную редакцию файла."
GONE = "Эту копию уже удалили. Чтобы создать новую, откройте файл ещё раз."
ERRORS = {**schema.ERRORS, **origins.ERRORS, CONFIRM: "shareConfirm", GONE: "shareGone"}


def error_code(message):
    return next((code for reason, code in ERRORS.items() if message.startswith(reason)), None)


def expire(app):
    now = time.monotonic()
    views = app.share_views
    for key in list(views):
        if views[key]["expires"] <= now:
            del views[key]


def keep(app, mode, **values):
    expire(app)
    views = app.share_views
    if len(views) >= MAX_VIEWS:
        del views[next(iter(views))]
    key = uuid.uuid4().hex
    views[key] = dict(mode=mode, expires=time.monotonic() + TTL, **values)
    return key


def intent(data):
    key = data.get("intent")
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{32}", key):
        raise Block(origins.EXPIRED)
    return key


def take(app, key, mode):
    view = app.share_views.get(key)
    if not view or view["mode"] != mode or view["expires"] <= time.monotonic():
        raise Block(origins.EXPIRED)
    return view


def current(app, ref):
    schema.obj(ref, ("id", "revision"))
    schema.check(isinstance(ref["id"], str) and type(ref["revision"]) is int)
    saved = library.record(app.store.db, ref, latest=True)
    if saved["kind"] != "plan":
        raise Block(bp.STALE)
    return saved


def local_rows(plan, *, enabled_only, inherited=None):
    inputs, steps, mapping = schema.catalog(plan, enabled_only=enabled_only)
    result = []
    for row in inputs + steps:
        item = schema.structure(row, mapping, inherited)
        item.update({k: row[k] for k in schema.FIELDS if row.get(k)})
        if "mode" in row:
            item.update(next=row["next"], enabled=row["enabled"])
        result.append(item)
    return result


def source(app, ref):
    saved = current(app, ref)
    context = origins.lookup(app.store.db, ref)
    limits, stamp = profile.policy(app.home)
    bare = origins.disclosure(limits, context)
    return saved, bare, stamp


def export_fields(app, data):
    schema.obj(data, ("ref",))
    saved, bare, _ = source(app, data["ref"])
    rows = local_rows(saved["value"], enabled_only=True, inherited=saved.get("shared", {}).get("fields"))
    return dict(rows=rows, structure=bare, origin=saved.get("shared", {}).get("card", {}))


def build(app, data):
    ref, selection = data["ref"], data["selection"]
    saved, bare, stamp = source(app, ref)
    schema.obj(selection, extra=("card", "revision", "fields"))
    if bare and (selection.get("card") or selection.get("fields")):
        raise Block(origins.STRUCTURE)
    check_key = app.api_steps.profiles.contains_key
    raw = schema.export(saved["value"], selection, check_key, inherited=saved.get("shared", {}).get("fields"))
    library.safe(app, raw)
    # Check the final payload and the selection; do not log or persist either.
    seal = digest(json.dumps([app.store.epoch, stamp, ref, selection, raw],
                             sort_keys=True, ensure_ascii=False))
    return raw, seal


def preview_export(app, data):
    schema.obj(data, ("ref", "selection"))
    raw, seal = build(app, data)
    return dict(text=raw, intent=keep(app, "export", seal=seal))


def export_file(app, data):
    schema.obj(data, ("ref", "selection", "intent", "confirmed"))
    key = intent(data)
    view = take(app, key, "export")
    schema.check(data["confirmed"] is True, CONFIRM)
    del app.share_views[key]
    raw, seal = build(app, data)
    schema.check(seal == view["seal"], origins.EXPIRED)
    return dict(text=raw, filename="pipeline.stolz.json")


def suggestions(app, doc):
    """Use only the last saved declarations. No probing, login, key reads or implied readiness."""
    profiles = list(app.api_steps.profiles.read().values())
    hints = {}
    for step in doc["steps"]:
        action = step["operation"]
        if step.get("manual") or action == schema.MANUAL or action in schema.TOOLS:
            continue
        if action in (schema.AGENT, schema.AUTHOR):
            hints[step["id"]] = "agent" if action == schema.AGENT else "author"
        else:
            def declared(p):
                if action == ops.TEXT:
                    return p["protocol"] in ("chat", "messages", "responses")
                if action in ops.LEGACY:
                    return ops.LEGACY[action] in p.get("features", [])
                return action in p.get("actions", [])
            hints[step["id"]] = "local" if any(map(declared, profiles)) else "missing"
    return hints


def stage(app, doc, language):
    schema.check(language in ("ru", "en"))
    plan, mapping = schema.materialize(doc, lang=language)
    limits, stamp = profile.policy(app.home)
    origins.check(limits, False)
    key = keep(app, "import", doc=doc, plan=plan, language=language, policy=stamp,
               origin=origins.received(doc, plan, mapping))
    return dict(intent=key, document=doc, hints=suggestions(app, doc))


def inspect(app, data):
    schema.obj(data, ("text",), ("language",))
    return stage(app, schema.read(data["text"]), data.get("language", "ru"))


def trim(app, data):
    """Drop untrusted free text from the staged draft. Never read a caller-supplied replacement file."""
    schema.obj(data, ("intent", "omit"))
    key = intent(data)
    view = take(app, key, "import")
    doc = view["doc"]
    rows = {r["id"]: r for r in doc["inputs"] + doc["steps"]}
    choices = data["omit"]
    schema.check(isinstance(choices, dict) and choices)
    schema.obj(choices, extra=(*rows, "card"))
    cleaned = json.loads(compact(doc))
    targets = {r["id"]: r for r in cleaned["inputs"] + cleaned["steps"]}
    targets["card"] = cleaned.get("card", {})
    for ident, fields in choices.items():
        valid = ("title", "description", "changes") if ident == "card" else tuple(schema.FIELDS)
        schema.check(isinstance(fields, list) and 1 <= len(fields) <= len(valid))
        for field in fields:
            schema.check(field in valid and field in targets[ident])
            del targets[ident][field]
    changed = stage(app, cleaned, view["language"])
    app.share_views.pop(key, None)
    return changed


def commit(app, data):
    schema.obj(data, ("intent", "confirmed"))
    key = intent(data)
    schema.check(data["confirmed"] is True, CONFIRM)
    db = app.store.db
    duplicate = db.execute("SELECT plan FROM scenario_imports WHERE intent=?", (key,)).fetchone()
    if duplicate:
        existing = db.execute("SELECT MAX(revision) FROM scenario_library WHERE id=?", duplicate).fetchone()[0]
        if existing is None:
            raise Block(GONE)
        return library.record(db, dict(id=duplicate[0], revision=existing))
    view = take(app, key, "import")
    limits, stamp = profile.policy(app.home)
    origins.check(limits, False)
    schema.check(stamp == view["policy"], origins.EXPIRED)
    plan = view["plan"]
    library.safe(app, [plan, view["origin"]])
    if len(library.library(db)) >= 256:
        raise Block("Освободите место в библиотеке сценариев.")
    rid = uuid.uuid4().hex
    with db:
        db.execute("INSERT INTO scenario_imports VALUES(?, ?)", (key, rid))
        db.execute("INSERT INTO scenario_library VALUES(?,?,?,?,?,?)",
                   (rid, 1, "plan", plan["name"], time.time(), compact(plan)))
        origins.store(db, rid, 1, view["origin"])
    del app.share_views[key]
    app.store.notify()
    return dict(id=rid, revision=1, kind="plan", value=plan, shared=view["origin"]["shared"])


def compare(app, data):
    """Align positions only. Never infer identity, trust or a merge from a title or a declaration."""
    schema.obj(data, ("intent", "ref"))
    view = take(app, intent(data), "import")
    limits, _ = profile.policy(app.home)
    origins.check(limits, False)
    saved = current(app, data["ref"])
    target = view["doc"]
    initial = saved.get("shared", {}).get("fields", {})
    left = local_rows(saved["value"], enabled_only=False, inherited=initial)
    for row, item in zip(saved["value"]["inputs"] + saved["value"]["steps"], left):
        if initial.get(row["id"], {}).get("defaultName") == item.get("name"):
            item.pop("name", None)
    right = target["inputs"] + target["steps"]
    local = {r["id"]: r for r in left}
    incoming = {r["id"]: r for r in right}
    changed = {}
    for key in dict.fromkeys([*local, *incoming]):
        a, b = local.get(key), incoming.get(key)
        if not a or not b:
            changed[key] = ["added" if b else "removed"]
            continue
        diff = [k for k in ("name", "type", "operation", "needs", "instruction", "accept", "next", "skill", "manual")
                if a.get(k) != b.get(k)]
        if not a.get("enabled", True):
            diff.append("enabled")
        if diff:
            changed[key] = diff
    origin = saved.get("shared", {})
    return dict(name=saved["value"]["name"], rows=left, differences=changed,
                card=origin.get("card", {}), revision=origin.get("revision"))


def cancel(app, data):
    schema.obj(data, ("intent",))
    app.share_views.pop(intent(data), None)
    return dict(ok=True)


METHODS = {"fields": export_fields, "preview": preview_export, "file": export_file,
           "open": inspect, "trim": trim, "save": commit, "compare": compare, "cancel": cancel}


def handle(app, method, data):
    if method not in METHODS or app.shutdown.is_set():
        raise Block(origins.EXPIRED)
    return METHODS[method](app, data)
