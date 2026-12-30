"""Local-only provenance, origin restrictions and per-run decisions for shared pipelines."""

import json
import re
from pathlib import Path

from . import blueprints as bp, studio_template as schema
from .paths import Block
from .store import compact, require_version

VERSION = 13
DENIED = "Владелец отключил обмен сценариями. Проверьте правила профиля и проекта."
STRUCTURE = "Правила разрешают передать только структуру. Исключите все тексты и предложения переходов."
DECIDE = "Проверьте каждое действие из файла перед запуском. Сохраните изменения и подтвердите выбор заново."
EXPIRED = "Просмотр файла устарел. Откройте его заново."
ERRORS = {DENIED: "shareDenied", STRUCTURE: "shareStructure", DECIDE: "shareReview", EXPIRED: "shareExpired"}


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS scenario_origins(
            plan TEXT, revision INTEGER, context TEXT NOT NULL, PRIMARY KEY(plan, revision),
            FOREIGN KEY (plan,revision) REFERENCES scenario_library(id,revision) ON DELETE CASCADE);
        CREATE TABLE IF NOT EXISTS scenario_imports(
            intent TEXT PRIMARY KEY, plan TEXT NOT NULL);
    """)


def lookup(db, ref):
    if not ref:
        return {}
    row = db.execute("SELECT context FROM scenario_origins WHERE plan=? AND revision=?",
                     (ref["id"], ref["revision"])).fetchone()
    return json.loads(row[0]) if row else {}


def store(db, rid, revision, context):
    if context:
        require_version(db, VERSION)
        db.execute("INSERT INTO scenario_origins VALUES(?,?,?)", (rid, revision, compact(context)))


def received(doc, plan, mapping):
    """Keep declarations apart from instructions and decisions. No original file or discarded text."""
    rows = {r["id"]: r for r in doc["inputs"] + doc["steps"]}
    fields = {}
    for item in plan["inputs"] + plan["steps"]:
        ident = item["id"]
        row = rows[mapping[ident]]
        fields[ident] = dict(source=row["id"], text=[k for k in schema.FIELDS if k in row],
                             defaultName=item["name"] if "name" not in row else None,
                             operation=row.get("operation", ""), skill=row.get("skill", False),
                             next=row.get("next", "ask"), edited=[])
    return dict(shared=dict(revision=doc["revision"], card=doc.get("card", {}), fields=fields))


def reserved(plan):
    return any(re.fullmatch("shared_[a-f0-9]{32}", row["id"]) for row in plan["inputs"] + plan["steps"])


def context_for_save(app, data, plan, old):
    """A local copy or revision inherits sources even if a client omits the origin display."""
    db = app.store.db
    parent = old
    if not parent and data.get("copyFrom"):
        from . import scenario_store as library
        parent = library.record(db, data["copyFrom"])
        if parent["kind"] != "plan":
            raise Block(bp.STALE)
    context = lookup(db, parent)
    shared = context.get("shared")
    if reserved(plan) and not shared:
        raise Block(DECIDE)
    if shared:
        previous = {r["id"]: r for r in parent["value"]["inputs"] + parent["value"]["steps"]}
        current = {}
        for step in plan["inputs"] + plan["steps"]:
            ident = step["id"]
            original = shared["fields"].get(ident)
            if original and ident in previous:
                for k in original["text"]:
                    if k not in original["edited"] and previous[ident].get(k) != step.get(k):
                        original["edited"].append(k)
                current[ident] = original
        shared["fields"] = current
    if data.get("scopeTask"):
        task = app.store.get(data["scopeTask"])
        root = (task.get("feature") or {}).get("source", task["root"])
        roots = context.setdefault("roots", [])
        if root not in roots:
            if len(roots) >= 32:
                raise Block(DENIED)
            roots.append(root)
    return context


def check(limits, outbound):
    blocked = set(limits["disabled"])
    if blocked.intersection({"sharing", "scenarios", "scenarioExport" if outbound else "scenarioImport"}):
        raise Block(DENIED)


def disclosure(limits, context):
    """Never use paths from a document. Roots here originate only in locally stored tasks."""
    check(limits, True)
    roots = [Path(p) for p in context.get("roots", [])]
    structure = "scenarioText" in limits["disabled"] or limits["strict"] and not roots
    for root in roots:
        if "allowedRoots" in limits and str(root) not in limits["allowedRoots"]:
            raise Block(DENIED)
    for path, policy in limits["projects"].items():
        rule = policy.get("scenarioExport", "allow")
        if rule == "allow":
            continue
        if not roots or any(root.is_relative_to(Path(path).resolve(strict=False)) for root in roots):
            if rule != "structure":
                raise Block(DENIED)
            structure = True
    return structure


def decisions(plan, origin):
    """Explicit local review includes new rows, not just the original suggestions."""
    answer = []
    for row in plan["steps"]:
        if not row["enabled"]:
            continue
        flags = []
        if row["instruction"] or row["accept"]:
            flags.append("text")
        if row["mode"] != "manual":
            flags.append(row["mode"])
        if row["skills"]:
            flags.append("skills")
        elif row["mode"] == "author" and origin["fields"].get(row["id"], {}).get("skill"):
            flags.append("withoutSkill")
        if row["next"] == "auto":
            flags.append("auto")
        if flags:
            answer.append(dict(step=row["id"], flags=flags))
    return answer


def review(db, ref, plan, limits):
    origin = lookup(db, ref).get("shared")
    if not origin:
        if reserved(plan):
            raise Block(DECIDE)
        return None
    check(limits, False)
    last = db.execute("SELECT MAX(revision) FROM scenario_library WHERE id=?", (ref["id"],)).fetchone()
    if last[0] != ref["revision"]:
        raise Block(bp.STALE)
    return dict(origin=origin, actions=decisions(plan, origin))


def approve(config, data):
    if "share" in config:
        # Even a manual copy requires the new review protocol. The ordinary preview seal also
        # binds the exact instructions, inputs, local recipients, charges, policy and epoch.
        expected = config["share"]["actions"]
        if data.get("reviewed") != expected:
            raise Block(DECIDE)
        config["share"]["approved"] = expected


def live(run, limits):
    if "share" in run:
        check(limits, False)
        if run["share"].get("approved") != decisions(run["plan"], run["share"]["origin"]):
            raise Block(DECIDE)
