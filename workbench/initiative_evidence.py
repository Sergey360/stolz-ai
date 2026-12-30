"""Immutable handoffs and current evidence. No implicit access to a sibling's conversation."""

import os
import time
from pathlib import Path
from stat import S_ISDIR

from . import initiative_plan as plan, initiative_roots as roots, initiative_store as repo
from . import operations, scenario_calls, scenario_store, scope
from .giga import wire
from .initiative_plan import Issue, ensure
from .paths import Block, SKIP, clean, digest, folder, identity, link
from .profile import policy

MAX_TEXT = 24000
PRIVATE_NAMES = {"agents.md", "gigacode.md", "claude.md", "decision_policy.md", "skill.md"}


def local_note(task):
    if task.get("note"):
        path = Path(task["note"])
        if path.is_relative_to(task["root"]):
            return path.relative_to(task["root"]).as_posix()
    return None


def local_labels(task, labels):
    note = local_note(task)
    return [note if label == "@note" else label for label in labels if label != "@note" or note]


def missing_parents(group, write):
    root = Path(group["root"])
    candidates = {p for name in write for p in Path(name).parents if p != Path(".")}
    return sorted(p.as_posix() for p in candidates if not (root / p).exists())


def workspace(group, ignore=(), parents=()):
    """Cheap change indicator for transitions. Exact evidence is checked separately."""
    root = folder(group["root"])
    rows = []

    def fail(_exc):
        raise Issue("folder")

    def mark(path):
        name = path.relative_to(root).as_posix()
        st = path.lstat()
        if not link(st) and ((name in ignore and not S_ISDIR(st.st_mode))
                             or (name in parents and S_ISDIR(st.st_mode))):
            return st
        rows.append((name, st.st_ino, st.st_mode,
                     None if S_ISDIR(st.st_mode) else (st.st_size, st.st_mtime_ns)))
        ensure(len(rows) <= 100000, "large")
        return st

    for base, dirs, files in os.walk(root, topdown=True, followlinks=False, onerror=fail):
        parent = Path(base)
        dirs[:] = sorted(d for d in dirs if d.casefold() not in SKIP)
        for directory in list(dirs):
            if (info := mark(parent / directory)) and link(info):
                dirs.remove(directory)
        for name in sorted(files):
            if name.casefold() not in SKIP:
                mark(parent / name)
    git = root / ".git"
    if git.exists() and not link(mark(git)) and git.is_dir():
        for name in ("HEAD", "index", "packed-refs"):
            try:
                mark(git / name)
            except FileNotFoundError:
                pass
    return digest(wire([identity(root), rows]))


def files_and_content(task, labels, share=()):
    data, content = {}, {}
    for name in labels:
        ensure(name != "@note" and Path(name).name.casefold() not in PRIVATE_NAMES, "content")
        value = operations.fetch(task, "@note" if name == local_note(task) else name)
        ensure(value is not None, "file")
        data[name] = digest(value)
        if name in share:
            ensure(0 < len(value) <= MAX_TEXT, "format")
            content[name] = clean(value, MAX_TEXT)
    return data, content


def scenario(app, task, choice):
    ensure(isinstance(choice, dict) and set(choice) == {"run", "ref"}, "format")
    db = app.store.db
    run = scenario_store.read(db, plan.key(choice["run"]))
    ref = plan.key(choice["ref"])
    ensure(run["task"] == task["id"] and run["state"] == "done" and ref in run["materials"], "source")
    meta = run["materials"][ref]
    ensure(ref == run["selected"].get(meta["origin"]), "source")
    owner, limits = scenario_calls.live(app, run, check_owner=False)
    scenario_calls.sources(app, run, {meta["origin"]: ref}, owner, limits)
    ensure(meta["type"] in ("text", "json", "patch", "evidence") or
           meta.get("mime") == "text/plain", "format")
    ensure(meta["size"] <= MAX_TEXT * 4, "format")
    raw = scenario_store.load_material(db, run, ref)
    return dict(run=run["id"], ref=ref, name=meta.get("name", meta["origin"]),
                type=meta["type"], text=clean(raw.decode("utf-8"), MAX_TEXT))


def attachments(db, task):
    choices = []
    for info in scenario_store.recent(db, task):
        if info["state"] != "done":
            continue
        run = scenario_store.read(db, info["id"])
        for origin, ref in run["selected"].items():
            meta = run["materials"][ref]
            choices.append(dict(run=info["id"], ref=ref, name=info["name"] + " · " + meta.get("name", origin),
                                kind=meta["type"], restricted=bool(meta.get("restricted"))))
            if len(choices) >= 80:
                return choices
    return choices


def basis(group, row, task):
    checked = task["proofs"][-1] if task.get("proofs") else {}
    return digest(wire([roots.context(group, row), row["after"], task["id"], task["generation"],
                        task["revision"], task["result"], checked, task.get("nativeVersion")]))


def proof(app, group, row, task):
    ensure(task["state"] == "done" and roots.stopped(app, task), "unfinished", row["id"])
    roots.allowed(app, group, task)
    ensure("accept" not in policy(app.home)[0]["disabled"], "policy")
    scope.required(task)
    ensure(task["proofs"], "evidence", row["id"])
    operations.check_snapshot(task)
    ensure(task["proofs"][-1].get("snapshot") == operations.snapshot(task), "evidence", row["id"])
    return basis(group, row, task)


def link_signatures(group, row):
    return {ident: group["accepted"][ident]["signature"] for ident in row["after"]}


def dependencies(group, row, states):
    return [dep for dep in row["after"] if states.get(dep) != "accepted"]


def mark(app, group, row, task, states):
    if row["id"] in group["retiring"]:
        return "retiring"
    if dependencies(group, row, states):
        return "dependency"
    if task is None:
        return "removed"
    if task["state"] != "done":
        return task["state"]
    item = group["accepted"].get(row["id"])
    if not item:
        return "unaccepted"
    try:
        if item["basis"] != proof(app, group, row, task):
            return "evidence"
        if item["uses"] != link_signatures(group, row):
            return "inputs"
        if item["files"] != files_and_content(task, item["files"])[0]:
            return "file"
        if item.get("scenario"):
            scenario(app, task, item["scenario"])
        return "accepted"
    except (OSError, ValueError, Block):
        return "evidence"


def assess(app, group):
    items = plan.index(group["plan"])
    tasks, states = {}, {}

    def visit(ident):
        if ident in states or ident not in items:
            return
        row = items[ident]
        for dep in row["after"]:
            visit(dep)
        try:
            tasks[ident] = app.store.get(row["task"])
        except Block:
            tasks[ident] = None
        states[ident] = mark(app, group, row, tasks[ident], states)

    for ident in items:
        visit(ident)
    return tasks, states


def accept_preview(app, group, row, data):
    ident = row["id"]
    tasks, states = assess(app, group)
    task = tasks[ident]
    ensure(task and not dependencies(group, row, states), "dependency", ident)
    ensure(not group["draft"] and ident not in group["retiring"], "draft")
    version = proof(app, group, row, task)
    uses = link_signatures(group, row)
    if uses:
        issued = group["issued"].get(ident)
        ensure(issued and issued["uses"] == uses and issued["recipient"] == roots.authority(task),
               "inputs", ident)
    note = plan.text(data.get("evidence"), 3200, True)
    summary = plan.text(data.get("summary"), 6000, True)
    labels = plan.strings(data.get("files", []), 20)
    share = plan.strings(data.get("share", []), 12)
    ensure(set(share) <= set(labels), "file")
    selected = data.get("scenario") or None
    files, copies = files_and_content(task, labels, share)
    content = dict(summary=summary, files=copies)
    if selected:
        content["scenario"] = scenario(app, task, selected)
    ensure(len(wire(content)) <= MAX_TEXT, "format")
    ensure(not app.api_steps.profiles.contains_key(content), "content")
    body = dict(basis=version, uses=uses, evidence=note, files=files,
                content=content, scenario=selected)
    return body, seal(app, group, body)


def accept(app, group, row, data):
    body, signature = accept_preview(app, group, row, data)
    ensure(data.get("seal") == signature, "stale")
    ident = row["id"]
    with app.store.db as db:
        ref = repo.new_output(db, group, ident, body)
        group["accepted"][ident] = dict(ref, **{k: v for k, v in body.items() if k != "content"})
        group.update(review=None)
        repo.write(db, group)
    app.store.notify()
    app.wake.set()


def seal(app, group, value):
    return digest(wire([app.store.epoch, group["id"], group["rev"], value]))


def transfer(app, group, row, states, task):
    ident = row["id"]
    ensure(not dependencies(group, row, states), "dependency", ident)
    roots.allowed(app, group, task, sending=True)
    records, versions = [], []
    for dep in row["after"]:
        chosen = group["accepted"][dep]
        value = repo.output(app.store.db, group, chosen["ref"])
        ensure(value["node"] == dep, "source")
        ensure(digest(wire(value["content"])) == chosen["signature"], "source")
        source = plan.index(group["plan"])[dep]
        records.append(dict(source=source["title"], version=chosen["version"], content=value["content"]))
        versions.append(dict(node=dep, ref=chosen["ref"]))
    payload = dict(roots.context(group, row), materials=records)
    ensure(len(wire(payload)) <= MAX_TEXT, "format")
    ensure(not app.api_steps.profiles.contains_key(payload), "content")
    grant = dict(recipient=roots.authority(task), versions=versions, fingerprint=digest(wire(payload)))
    return payload, grant


def permission(app, group, row, states, task):
    payload, grant = transfer(app, group, row, states, task)
    if row["after"]:
        ensure(group["transfers"].get(row["id"]) == grant, "permission", row["id"])
    return payload


def final_preview(app, group):
    tasks, states = assess(app, group)
    items = plan.index(group["plan"])
    required = [k for k, row in items.items() if row["required"]]
    ensure(required and all(states[k] == "accepted" for k in required), "unaccepted")
    ensure(not group["retiring"] and not group["draft"] and group["state"] == "paused", "busy")
    ensure(all(not t or not roots.active(app, t["id"]) and not roots.uncertain(app, t)
               and t["state"] not in ("queued", "running") for t in tasks.values()), "busy")
    ensure("accept" not in policy(app.home)[0]["disabled"], "policy")
    basis = dict(version=group["version"], checks=group["plan"]["checks"], folder=workspace(group),
                 results={k: group["accepted"][k]["ref"] for k in required})
    return dict(basis=basis, seal=seal(app, group, basis))


def final(app, group, data):
    preview = final_preview(app, group)
    ensure(data.get("seal") == preview["seal"], "stale")
    decisions = data.get("decisions")
    ensure(isinstance(decisions, list) and len(decisions) == len(preview["basis"]["checks"]), "criteria")
    notes = []
    for choice in decisions:
        ensure(isinstance(choice, dict) and type(choice.get("ok")) is bool, "criteria")
        notes.append(dict(ok=choice["ok"], note=plan.text(choice.get("note"), 1600, True)))
    group.update(review=dict(basis=preview["basis"], decisions=notes, at=time.time()))
    repo.save(app, group)
