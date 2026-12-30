"""Preview, scope and commit an initiative's independent root tasks as a single transaction."""

from pathlib import Path

from . import clients, conversation, models, preferences, providers, resources, scope, teams, turns, window
from . import initiative_plan as plan, initiative_store as repo
from .giga import wire
from .initiative_plan import Issue, ensure
from .paths import Block, digest
from .profile import policy, validate


def project(app, root, expected):
    info = preferences.describe(app.home, root)
    ensure(info["key"] == expected, "folder")
    ensure(not set(policy(app.home)[0]["disabled"]) & {"initiatives", "read"}, "policy")
    return info


def available(app, info):
    prefs = preferences.get(app.store)
    options = [dict(id="default", name=providers.PROFILES[prefs["connectionId"]].label,
                    model=prefs["models"]["primary"], route=prefs["route"])]
    options.extend([dict(id="gigacode", name="GigaCode CLI", route="cli"),
                    dict(id="manual", name="Local", route="manual")])
    planners = []
    if prefs["connectionId"] != "manual":
        planners.append(dict(id="default", name=options[0]["name"], model=prefs["models"]["primary"]))
    if prefs["connectionId"] != "gigacode":
        planners.append(dict(id="gigacode", name="GigaCode CLI"))
    for entry in teams.get(app.store)["items"].values():
        if entry["projects"].get(info["key"]) != info["root"]:
            continue
        agent = entry["roles"]["primary"]
        name = "team/" + entry["id"]
        options.append(dict(id=name, name=entry["name"] + " · " + agent["label"],
                            model=agent["model"], route="cli"))
        if planner := entry["roles"].get("planner"):
            planners.append(dict(id=name, name=entry["name"] + " · " + planner["label"],
                                 model=planner["model"]))
    existing = []
    for task in app.store.all():
        if task["root"] != info["root"] or teams.project_id(task) != info["key"] or task.get("feature"):
            continue
        if task.get("exerciseKind") or task["state"] in ("running", "queued", "cancelled"):
            continue
        owner, _ = repo.membership(app.store.db, task["id"])
        if owner:
            continue
        existing.append(dict(id=task["id"], goal=(task.get("parent") or task)["goal"][:240],
                             state=task["state"], executor=recipient(task)))
        if len(existing) >= 300:
            break
    return dict(executors=options, planners=planners, existing=existing, auto=prefs["route"] == "auto")


def recipient(t):
    connection = providers.connection(t)
    return dict(name=connection.label, target=(t.get("agentProfile") or {}).get("recipient", connection.recipient),
                model=models.chosen(t), route=t["route"], team=(t.get("team") or {}).get("name", ""))


def authority(t):
    """Seal both the presented destination and private account/launcher bindings."""
    return digest(wire([t["id"], t["root_id"], t["policy"], t["route"], t.get("clientPin"),
                        t.get("clientGeneration"), t.get("agentProfile"), t.get("team"),
                        t.get("connection"), models.chosen(t)]))


def active(app, key):
    return key in app.active or bool(app.api_steps.activity(key)["active"])


def unsettled_calls(app, task):
    """Unanswered external text operations have receipts, never inferred results."""
    reviewed = set(task.get("checkedCalls", []))
    calls = []
    for (token,) in app.store.db.execute(
            "SELECT step FROM api_steps WHERE task=? AND state='unknown' ORDER BY created", (task["id"],)):
        if "api/" + token not in reviewed:
            item = app.api_steps.get(token)
            calls.append(dict(id="api/" + token, role="api", name=item["name"], model=item["model"],
                              at=item["created"]))
    for attempt in task.get("roleAttempts", []):
        if attempt.get("state") == "unknown" and "role/" + attempt["id"] not in reviewed:
            calls.append(dict(id="role/" + attempt["id"], role=attempt["role"], at=attempt["at"]))
    return calls


def waiting_author(app, key):
    # A queued return is a known delivery intended for this very worker. It is
    # not grounds for blocking its own dispatch, but keeps other members out.
    return bool(app.store.db.execute("SELECT 1 FROM scenario_runs WHERE task=? AND state='author'",
                                     (key,)).fetchone())


def uncertain(app, task, *, author_ok=False, reservation=None):
    key = task["id"]
    return bool(task.get("inflight") or task.get("syncIntent") or task.get("packageIntent")
                or task.get("checkRunning") or task.get("nativePending") or turns.uncertain(task)
                or conversation.uncertain(task) or window.uncertain(task)
                or (task.get("turn") or {}).get("phase") == "sending"
                or unsettled_calls(app, task) or (not author_ok and waiting_author(app, key))
                or task.get("studioReservation") and task["studioReservation"] != reservation
                or app.store.db.execute("SELECT 1 FROM scenario_runs WHERE task=? AND id IS NOT ? "
                                        "AND state IN ('sending','unknown','polling','remote','remotePaused')",
                                        (key, reservation)).fetchone())


def in_use(app, task):
    return active(app, task["id"]) or task["state"] == "running" or uncertain(app, task) or resources.retained(task)


def stopped(app, task):
    return not (in_use(app, task) or task["state"] == "queued" or conversation.pending(app.store, task))


def allowed(app, group, task, *, sending=False):
    ensure(not task.get("feature") and not task.get("exerciseKind")
           and task["root"] == group["root"] and teams.project_id(task) == group["project"], "project")
    limits, _ = validate(app.home, task)
    ensure(not set(limits["disabled"]) & {"read", "initiatives"}, "policy")
    teams.active(app.store, task)
    if sending:
        clients.verify_task(app, task)
        providers.checked_profile(task, limits, task["root"], app.store)
        teams.grant(app, task, "primary")
        scope.required(task)


def context(group, row):
    basis = group["plan"]
    return dict(goal=basis["goal"], decisions=basis["decisions"],
                part={k: row[k] for k in plan.FIELDS})


def create(app, info, row, prefs):
    assignment = row["executor"]
    root = Path(info["root"])
    mode = row["mode"]
    # Extra constraints and materials belong to this root, never its siblings.
    details = [row["title"], row["outcome"], row["ready"], row["verify"], row["sources"]]
    from .directories import get

    data = dict(root=info["root"], projectKey=info["key"], policyVersion=info["policy"],
                directoryRevision=get(app.store, info["key"])["revision"],
                settingsRevision=prefs["revision"], mode=mode, write=row["write"],
                note=str(root / row["note"]) if row["note"] else "",
                change=row["change"], check=row["check"], skills=row["skills"],
                goal="\n\n".join(x for x in details if x))
    if assignment == "default":
        data.update(connectionId=prefs["connectionId"], route=prefs["route"])
        if mode != "agent" and prefs["route"] == "auto":
            data.update(route="cli")
    elif assignment.startswith("team/"):
        entry = teams.get(app.store)["items"].get(assignment[5:])
        ensure(entry, "recipient", row["id"])
        data.update(team=dict(id=entry["id"], revision=entry["revision"]), route="cli",
                    connectionId=entry["roles"]["primary"]["connection"], agentProfile=None)
    else:
        data.update(connectionId=assignment, route="manual" if assignment == "manual" else "cli",
                    agentProfile=None, models=dict(primary={}, delegate="inherit"),
                    reviewer=dict(preferences.DEFAULTS["reviewer"]), answerBy="user")
    if mode == "agent":
        ensure(assignment == "default" and prefs["route"] == "auto", "recipient", row["id"])
        data["trust"] = info["key"]
    task = app._submit(data, prepare_only=True)
    if not scope.unbound(task):
        task.update(state="paused", reason="", initiativePending=True)
    return task


def prepare(app, group):
    ensure(group["draft"] and group["state"] == "draft", "draft")
    info = project(app, group["root"], group["project"])
    prefs = preferences.get(app.store)
    proposal = plan.approved(group["draft"], group["plan"])
    previous = plan.index(group["plan"])
    roots, rows, snapshots = {}, [], []
    for row in proposal["items"]:
        ident = row["id"]
        existing = row["task"]
        if existing:
            try:
                task = app.store.get(existing)
            except Block:
                raise Issue("removed", ident) from None
            owner = repo.membership(app.store.db, existing)
            ensure(owner in ((None, None), (group["id"], ident)), "owner", ident)
            allowed(app, group, task)
            if ident in previous:
                ensure(all(previous[ident][field] == row[field] for field in
                           ("mode", "executor", "write", "note", "skills", "check", "change")),
                       "immutable", ident)
            else:
                ensure(stopped(app, task) and task["state"] != "cancelled", "busy", ident)
            stamp = (task["id"], task["revision"], task["generation"], task["updated"])
        else:
            task = create(app, info, row, prefs)
            stamp = None
        roots[ident] = task
        rows.append(dict(id=ident, title=row["title"], task=existing, recipient=recipient(task),
                         write=task["write"], note=task["note"], change=task["change"],
                         mandatory=scope.unbound(task), mode=task["mode"], state=task["state"],
                         check=task["check"], skills=list(task["skills"]), answerBy=task["answerBy"],
                         reviewer=task.get("reviewer", {}).get("enabled", False)))
        snapshots.append([stamp, task["policy"], task["root_id"], task["skills"], task["rules"],
                          task.get("directories"),
                          task["reads"], task.get("agentProfile"), task.get("clientPin"), task.get("team")])
    seal = digest(wire([app.store.epoch, group["id"], group["rev"], info, proposal,
                        prefs["revision"], snapshots, rows]))
    return dict(seal=seal, rows=rows, auto=any(r["mode"] == "agent" for r in rows)), proposal, roots


def commit(app, group, data):
    preview, proposal, roots = prepare(app, group)
    ensure(data.get("seal") == preview["seal"], "stale")
    ensure(not preview["auto"] or data.get("direct") is True, "direct")
    db = app.store.db
    previous = plan.index(group["plan"])
    with db:
        db.execute("BEGIN IMMEDIATE")
        for row in proposal["items"]:
            ident = row["id"]
            task = roots[ident]
            if not row["task"]:
                row["task"] = task["id"]
                app.store.write_task(task, "user", task["goal"])
            if ident not in previous:
                db.execute("INSERT INTO initiative_members VALUES(?,?,?)",
                           (task["id"], group["id"], ident))
        group.update(plan=proposal, draft=None, state="paused", reason="", cursor="", review=None, planner=None)
        repo.version(db, group)
        repo.receipt(db, group, data)
    app.store.notify()
    app.wake.set()
