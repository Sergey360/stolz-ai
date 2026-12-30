"""The single initiative turnstile for the dispatcher, shell, API and secondary windows."""

from . import operations, resources, scope
from . import initiative_evidence as evidence, initiative_plan as plan, initiative_roots as roots
from . import initiative_store as repo
from .giga import wire
from .initiative_plan import Issue, ensure
from .paths import Block

WAIT = "Откройте инициативу и проверьте очередь, допуск и текущие входы задачи."


def member(app, task):
    owner, ident = repo.membership(app.store.db, task)
    if not owner:
        return None, None
    group = repo.get(app.store.db, owner)
    row = plan.index(group["plan"]).get(ident)
    ensure(row and row["task"] == task, "owner")
    return group, row


def check_shutdown(app):
    """The service mutex also covers the interval between a plan and its first task."""
    db = app.store.db
    for owner, state in db.execute("SELECT id,state FROM initiatives WHERE state != 'paused'"):
        if state != "draft":
            raise Block(WAIT)
        planner = repo.get(db, owner)["planner"]
        if planner and planner["state"] not in ("failed", "reply"):
            raise Block(WAIT)


def stored_only(app, task):
    """A freshly approved plan has no request to run. Pausing an issued task is different."""
    if not (task["state"] == "paused" and task.get("initiativePending") is True
            and task["revision"] == 1 and task["generation"] == task["steps"] == 0
            and not task["session"] and not task.get("lastRun") and not task.get("turn")):
        return False
    group, _ = member(app, task["id"])
    if (not group or group["state"] != "paused" or group["cursor"] or group["issued"]
            or group["retiring"] or group["planner"] or group.get("baseline") is not None):
        return False
    # A model or Studio can have taken work independently of the unstarted author.
    return roots.stopped(app, task) and not app.store.db.execute(
        "SELECT 1 FROM scenario_runs WHERE task=? AND state NOT IN ('done','stopped') LIMIT 1",
        (task["id"],),
    ).fetchone()


def joined(app, group, tasks, ident):
    """Reservations outlive changes to the task state or a request to unlink a member."""
    for other, task in tasks.items():
        if not task:
            continue
        ensure(not roots.active(app, task["id"]) and task["state"] != "running", "busy", other)
        ensure(not roots.uncertain(app, task, author_ok=other == ident), "unknown", other)
        if other != ident:
            ensure(not resources.retained(task), "hold", other)
        ensure(not task.get("question"), "question", other)


def reason(app, group, row, task, states):
    ident = row["id"]
    if task is None:
        return "removed"
    if ident in group["retiring"]:
        return "retiring"
    if task.get("question"):
        return "question"
    if roots.uncertain(app, task, author_ok=True):
        return "unknown"
    if task["state"] == "done":
        return states[ident]
    if scope.unbound(task):
        return "planning"
    if task["state"] == "paused" and not task.get("initiativePending"):
        return "paused"
    if task["state"] not in ("queued", "manual", "paused"):
        return task["state"]
    if evidence.dependencies(group, row, states):
        return "dependency"
    if row["after"] and ident not in group["transfers"]:
        return "permission"
    if app.providers.pending(task):
        return "login"
    return "ready"


def choose(app, group, *, start="", advancing=False):
    ensure(group["plan"] and not group["draft"], "draft")
    ensure(not group["retiring"], "retiring")
    tasks, states = evidence.assess(app, group)
    candidates, stops = [], []
    for row in group["plan"]["items"]:
        ident = row["id"]
        task = tasks[ident]
        why = reason(app, group, row, task, states)
        if why == "ready" and (not start or start == ident):
            candidates.append(row)
        elif why not in ("ready", "accepted"):
            stops.append((why, ident))
    if advancing:
        for why, ident in stops:
            if why in ("paused", "blocked", "cancelled", "review", "unknown", "question", "login",
                       "planning", "removed", "file", "evidence", "inputs"):
                raise Issue(why, ident)
    if not candidates:
        target = next((s for s in stops if not start or s[1] == start), None)
        if target:
            raise Issue(*target)
        raise Issue("complete")
    row = candidates[0]
    ident = row["id"]
    task = tasks[ident]
    joined(app, group, tasks, ident)
    ensure(repo.membership(app.store.db, task["id"]) == (group["id"], ident), "owner", ident)
    ensure(not (task["state"] == "paused" and ident in group["issued"]), "paused", ident)
    try:
        operations.check_snapshot(task)
    except (OSError, Block):
        raise Issue("file", ident) from None
    evidence.permission(app, group, row, states, task)
    return task, row


def preview(app, group, data):
    ensure(group["state"] == "paused", "busy")
    task, row = choose(app, group, start=data.get("node", ""))
    detail = dict(node=row["id"], task=row["task"], version=group["version"], title=row["title"],
                  recipient=roots.recipient(task), authority=roots.authority(task),
                  generation=task["generation"], revision=task["revision"], updated=task["updated"],
                  state=task["state"], serial=data.get("serial") is True,
                  folder=evidence.workspace(group))
    detail["seal"] = evidence.seal(app, group, detail)
    return detail


def activate(app, group, task, row, baseline):
    group.update(state="running", reason="", cursor=row["id"], baseline=baseline, entered=False)
    initial = task["state"] == "paused"
    if initial:
        ensure(task.get("initiativePending") and not task["steps"], "paused")
        task.update(state="manual" if task["route"] == "manual" else "queued", reason="")
    with app.store.db as db:
        db.execute("BEGIN IMMEDIATE")
        if initial:
            app.store.write_task(task)
        repo.write(db, group)
    app.store.notify()
    app.wake.set()


def start(app, group, data):
    checked = preview(app, group, data)
    ensure(data.get("seal") == checked["seal"], "stale")
    row = plan.index(group["plan"])[checked["node"]]
    group.update(serial=checked["serial"], review=None)
    activate(app, group, app.store.get(row["task"]), row, checked["folder"])


def pause(app, group, code, ident=""):
    group.update(state="paused", cursor=ident, reason=code, serial=False)
    repo.save(app, group)


def recover(app):
    for (ident,) in app.store.db.execute("SELECT id FROM initiatives WHERE state='running'").fetchall():
        group = repo.get(app.store.db, ident)
        pause(app, group, "restart", group["cursor"])


def next_step(app, group):
    ident = group["cursor"]
    row = plan.index(group["plan"])[ident]
    task = app.store.get(row["task"])
    if roots.active(app, row["task"]):
        return
    if roots.uncertain(app, task, author_ok=True):
        raise Issue("unknown", ident)
    if task["state"] == "done" and roots.waiting_author(app, task["id"]):
        # The Studio dispatcher will record that exact receipt later in this pass.
        return
    if task.get("question"):
        raise Issue("question", ident)
    if app.providers.pending(task):
        raise Issue("login", ident)
    if task["state"] in ("queued", "manual"):
        return
    if task["state"] != "done":
        raise Issue(task["state"], ident)
    if not group["serial"] or not group.get("entered"):
        return pause(app, group, "unaccepted", ident)
    # A committed result cannot justify an unrelated change in the shared folder.
    operations.check_snapshot(task)
    now = evidence.workspace(group, ignore=evidence.local_labels(task, task["write"]),
                             parents=group.get("parents", []))
    ensure(group["outside"] == now, "folder", ident)
    next_task, row = choose(app, group, advancing=True)
    activate(app, group, next_task, row, evidence.workspace(group))


def advance(app):
    db = app.store.db
    for (ident,) in db.execute("SELECT id FROM initiatives WHERE state='running' ORDER BY changed").fetchall():
        group = repo.get(db, ident)
        try:
            next_step(app, group)
        except Issue as e:
            pause(app, group, e.code, e.nodes[0] if e.nodes else "")
        except (Block, OSError, ValueError, KeyError):
            pause(app, group, "evidence", group["cursor"])


def may_reserve(app, task):
    group, row = member(app, task["id"])
    if not group:
        return True
    if group["state"] != "running" or group["cursor"] != row["id"]:
        app.waiting[task["id"]] = WAIT
        return False
    return True


def reserve(app, task):
    """Last check after ordinary project locks were acquired. Never owns a Git resource itself."""
    group, row = member(app, task["id"])
    if not group:
        return True
    ident = row["id"]
    try:
        ensure(group["state"] == "running" and group["cursor"] == ident, "paused", ident)
        tasks, states = evidence.assess(app, group)
        joined(app, group, tasks, ident)
        ensure(not task.get("question"), "question", ident)
        evidence.permission(app, group, row, states, task)
        if not group.get("entered"):
            ensure(evidence.workspace(group) == group["baseline"], "folder", ident)
            paths = evidence.local_labels(task, task["write"])
            group["parents"] = evidence.missing_parents(group, paths)
            group["outside"] = evidence.workspace(group, ignore=paths)
        group["issued"][ident] = dict(uses=evidence.link_signatures(group, row),
                                      recipient=roots.authority(task))
        group["entered"] = True
        task.pop("initiativePending", None)
        repo.save(app, group)
        return True
    except (OSError, Block) as exc:
        pause(app, group, exc.code if isinstance(exc, Issue) else "recipient", ident)
        app.waiting[task["id"]] = WAIT
        return False


def auxiliary(app, task, *, reservation=None):
    """Owner-initiated API steps, team documentation and Studio share the same admission."""
    group, row = member(app, task["id"])
    if not group:
        return
    ident = row["id"]
    ensure(not group["draft"] and not group["retiring"], "busy")
    ensure(group["state"] != "running" or group["cursor"] == ident, "busy")
    ensure(not roots.uncertain(app, task, reservation=reservation), "unknown", ident)
    tasks, states = evidence.assess(app, group)
    for k, other in tasks.items():
        if k != ident and other:
            ensure(not roots.active(app, other["id"]) and not roots.uncertain(app, other)
                   and not resources.retained(other), "busy")
    evidence.permission(app, group, row, states, task)


def material(app, task, prompt=None):
    """Called both when building and immediately before sending the author's prompt."""
    with app.store.mutex:
        group, row = member(app, task["id"])
        if not group:
            return None
        ensure(group["cursor"] == row["id"] and task["id"] in app.active, "busy")
        _, states = evidence.assess(app, group)
        packet = evidence.permission(app, group, row, states, task)
        if prompt is not None:
            ensure(wire(packet) in prompt, "stale")
        return packet
