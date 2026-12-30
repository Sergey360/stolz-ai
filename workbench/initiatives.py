"""Project-level decisions. A group has no model session and cannot operate on files."""

import sqlite3

from . import initiative_evidence as evidence, initiative_plan as plan, initiative_queue as queue
from . import initiative_planner as planner, initiative_roots as roots, initiative_store as repo, provider_budget
from .initiative_plan import Issue, ensure
from .paths import Block


def progress(app, group, *, detail=False):
    tasks, states = evidence.assess(app, group)
    rows, need, count, pending = [], [], 0, []
    for ident, row in plan.index(group["plan"]).items():
        task = tasks[ident]
        verdict = states[ident]
        accepted = group["accepted"].get(ident)
        if row["required"]:
            need.append(ident)
            if verdict == "accepted":
                count += 1
            else:
                pending.append(ident)
        if detail:
            rows.append(dict(id=ident, task=row["task"], status=verdict,
                             reason=queue.reason(app, group, row, task, states),
                             state=task["state"] if task else "removed",
                             active=bool(task and roots.active(app, task["id"])),
                             unclear=bool(task and roots.unsettled_calls(app, task)),
                             missing=evidence.dependencies(group, row, states),
                             recipient=roots.recipient(task) if task else None,
                             permitted=ident in group["transfers"],
                             approved=accepted["version"] if accepted else 0,
                             evidence=accepted["evidence"] if accepted else "",
                             files=list(accepted["files"]) if accepted else [],
                             versions=repo.outputs(app.store.db, group, ident)))
    verdict = "open"
    review = group["review"]
    if review:
        try:
            if evidence.final_preview(app, group)["basis"] != review["basis"]:
                verdict = "changed"
            else:
                verdict = "passed" if all(r["ok"] for r in review["decisions"]) else "failed"
        except (OSError, Block):
            verdict = "changed"
    value = {k: group[k] for k in ("id", "rev", "project", "root", "version", "state",
                                    "cursor", "reason", "changed")}
    # Show the current blocker, not yesterday's queue stop after the owner has resolved it.
    if value["state"] == "paused":
        cursor = value["cursor"]
        source = plan.index(group["plan"]).get(cursor)
        if source and value["reason"] in ("unaccepted", "dependency", "permission", "question", "login",
                                          "removed", "file", "inputs", "evidence", "planning", "review", "unknown"):
            now = queue.reason(app, group, source, tasks[cursor], states)
            if now in ("accepted", "ready"):
                value.update(reason="", cursor="")
            else:
                value["reason"] = now
    value.update(goal=(group["draft"] or group["plan"] or {}).get("goal", ""),
                 total=len(need), count=count, pending=pending, verdict=verdict)
    if detail:
        value.update(plan=group["plan"], draft=group["draft"], rows=rows,
                     retiring=group["retiring"], review=review, planner=group["planner"])
        if group["draft"]:
            try:
                plan.approved(group["draft"], group["plan"])
            except Issue as e:
                value["issue"] = dict(code=e.code, nodes=e.nodes)
    return value


def impact(app, group, node):
    items = plan.index(group["plan"])
    ensure(not node or node in items, "missing")
    affected = plan.downstream(group["plan"], node) if node else list(items)
    tasks = []
    for ident, row in items.items():
        try:
            task = app.store.get(row["task"])
            tasks.append([ident, task["id"], task["updated"], roots.active(app, task["id"])])
        except Block:
            tasks.append([ident, None])
    return dict(seal=evidence.seal(app, group, [node, tasks]), node=node,
                affected=[items[k]["title"] for k in affected])


def detach_task(app, row):
    """Stop a waiting launch before its old initiative gate disappears. Preserve the inbox."""
    try:
        task = app.store.get(row["task"])
    except Block:
        return
    if task["state"] == "queued":
        task.pop("initiativePending", None)
        task.update(state="paused", reason="")
        app.store.write_task(task)
        app.waiting.pop(task["id"], None)


def detach(app, group, ident):
    row = plan.index(group["plan"])[ident]
    with app.store.db as db:
        detach_task(app, row)
        db.execute("DELETE FROM initiative_members WHERE owner=? AND node=?", (group["id"], ident))
        group["plan"]["items"].remove(row)
        for key in ("accepted", "issued", "transfers"):
            group[key].pop(ident, None)
        group.update(review=None, retiring=[], cursor="", state="paused", reason="unlink")
        repo.version(db, group)
    app.store.notify()
    app.wake.set()


def settled(app, group):
    for row in plan.index(group["plan"]).values():
        try:
            task = app.store.get(row["task"])
        except Block:
            continue
        if roots.in_use(app, task):
            return False
    return True


def remove(app, group, data):
    ident = data.get("node", "")
    ensure(not group["retiring"], "retiring")
    ensure(not (ident and group["draft"]), "draft")
    ensure(impact(app, group, ident)["seal"] == data.get("seal"), "stale")
    stopped = settled(app, group)
    if not ident:
        ensure(stopped, "busy")
        with app.store.db as db:
            for row in plan.index(group["plan"]).values():
                detach_task(app, row)
            db.execute("DELETE FROM initiatives WHERE id=?", (group["id"],))
            db.execute("INSERT INTO settings VALUES(?, 'true')", ("removedInitiative:" + group["id"],))
        app.store.notify()
        return dict(removed=True)
    if not stopped:
        group.update(retiring=[ident], state="retiring", reason="retiring", serial=False)
        repo.save(app, group)
    else:
        detach(app, group, ident)


class Initiatives:
    def __init__(self, app):
        self.app = app
        self.store = app.store
        queue.recover(app)
        planner.recover(app)

    def advance(self):
        queue.advance(self.app)
        for (ident,) in self.store.db.execute("SELECT id FROM initiatives WHERE state='retiring'").fetchall():
            group = repo.get(self.store.db, ident)
            if settled(self.app, group):
                detach(self.app, group, group["retiring"][0])

    def summary(self, task):
        group, row = queue.member(self.app, task)
        if group:
            return dict(id=group["id"], rev=group["rev"], node=row["id"], state=group["state"],
                        goal=group["plan"]["goal"], cursor=group["cursor"], reason=group["reason"],
                        consumers=[r["title"] for r in group["plan"]["items"] if row["id"] in r["after"]])

    def handle(self, method, data):
        self.app.authorize()
        if method == "initiative-planner-ask":
            try:
                group = planner.ask(self.app, data)
                with self.store.mutex:
                    return progress(self.app, group, detail=True)
            except Issue as e:
                return dict(error=e.code)
            except (Block, ValueError, KeyError, TypeError, OSError):
                return dict(error="recipient")
        with self.store.mutex:
            try:
                return self.request(method.removeprefix("initiative-"), data)
            except Issue as exc:
                result = dict(error=exc.code, nodes=exc.nodes)
                if exc.code == "stale":
                    item = repo.get(self.store.db, data["id"], optional=True)
                    if item:
                        result["current"] = progress(self.app, item, detail=True)
                return result
            except (KeyError, TypeError, AttributeError, ValueError):
                return dict(error="invalid")
            except (Block, OSError, sqlite3.Error):
                return dict(error="unavailable")

    def request(self, method, data):
        app, db = self.app, self.store.db
        if method == "list":
            info = roots.project(app, data["root"], data["project"])
            return dict(items=[progress(app, g) for g in repo.recent(db, info["key"])],
                        **roots.available(app, info))
        ident = plan.key(data["id"])
        group = repo.get(db, ident, optional=method == "save")
        if not group:
            ensure(not self.store.retired("removedInitiative", ident), "missing")
            info = roots.project(app, data["root"], data["project"])
            group = repo.create(ident, info)
        if method in ("get", "history", "output", "approve"):
            roots.project(app, group["root"], group["project"])
        if method == "get":
            return progress(app, group, detail=True)
        if method == "history":
            return repo.history(db, group, data["version"])
        if method == "output":
            return repo.output(db, group, data["ref"])
        if method == "approve" and repo.repeated(db, group, data):
            return progress(app, group, detail=True)
        ensure(type(data.get("rev")) is int and group["rev"] == data["rev"], "stale")
        if method not in ("pause", "revoke", "impact", "remove", "cancel-detach", "approve"):
            roots.project(app, group["root"], group["project"])
        if method not in ("save", "preview", "run-preview", "transfer-preview", "result", "accept-preview",
                          "calls-preview",
                          "final-preview", "impact", "planner-preview", "pause", "revoke"):
            ensure(data.get("confirmed") is True, "confirm")
        if group["planner"] and method != "planner-clear":
            raise Issue("unknown")
        if method == "planner-preview":
            return planner.preview(app, group, data.get("executor"))[0]
        if method == "planner-clear":
            ensure(group["planner"] and group["planner"]["state"] in ("failed", "reply", "unknown"), "busy")
            group.update(planner=None)
            repo.save(app, group)
        elif method == "save":
            ensure(group["state"] in ("paused", "draft") and not group["retiring"], "busy")
            ensure(not any(roots.active(app, r["task"]) for r in plan.index(group["plan"]).values()), "busy")
            group.update(draft=plan.normalize(data["plan"]), state="draft", reason="", planner=None)
            repo.save(app, group)
        elif method == "discard":
            ensure(group["state"] == "draft" and group["plan"], "draft")
            group.update(draft=None, state="paused", planner=None)
            repo.save(app, group)
        elif method == "preview":
            return roots.prepare(app, group)[0]
        elif method == "approve":
            roots.commit(app, group, data)
        elif method == "run-preview":
            return queue.preview(app, group, data)
        elif method == "run":
            queue.start(app, group, data)
        elif method == "pause":
            ensure(group["state"] == "running", "stale")
            queue.pause(app, group, "paused", group["cursor"])
        elif method == "impact":
            return impact(app, group, data.get("node", ""))
        elif method == "remove":
            reply = remove(app, group, data)
            if reply:
                return reply
        elif method == "cancel-detach":
            ensure(group["retiring"], "stale")
            group.update(retiring=[])
            queue.pause(app, group, "paused", group["cursor"])
        elif method == "final-preview":
            return evidence.final_preview(app, group)
        elif method == "final":
            evidence.final(app, group, data)
        else:
            row = plan.index(group["plan"]).get(data.get("node"))
            ensure(row, "invalid")
            result = self.node(group, row, method, data)
            if result is not None:
                return result
        return progress(app, group, detail=True)

    def node(self, group, row, method, data):
        app = self.app
        ident = row["id"]
        if method in ("calls-preview", "calls-resolve"):
            task = self.store.get(row["task"])
            ensure(group["state"] in ("paused", "retiring") and not roots.active(app, row["task"]), "busy")
            calls = roots.unsettled_calls(app, task)
            ensure(calls, "stale")
            for item in calls:
                token = item["id"].split("/", 1)[1]
                ensure(token not in app.api_steps.calls and "doc:" + token not in app.api_steps.calls, "busy")
            seal = evidence.seal(app, group, [ident, task["generation"], task["updated"], calls])
            if method == "calls-preview":
                return dict(seal=seal, calls=calls)
            ensure(data.get("seal") == seal and data.get("reviewed") is True, "stale")
            task.setdefault("checkedCalls", []).extend(item["id"] for item in calls)
            # Retain unknown status in the original history. This checkpoint only
            # acknowledges the wait. It cannot authorize a repeated call or a result.
            with self.store.db as db:
                provider_budget.reviewed_calls(db, calls)
                self.store.write_task(task, "control", "Владелец проверил запросы без ответа. Повтор не запрошен.")
                repo.write(db, group)
            app.wake.set()
            return
        if method == "result":
            task = self.store.get(row["task"])
            evidence.proof(app, group, row, task)
            return dict(result=task["result"], files=evidence.local_labels(task, task["reads"]),
                        attachments=evidence.attachments(self.store.db, row["task"]))
        if method == "accept-preview":
            body, signature = evidence.accept_preview(app, group, row, data)
            return dict(seal=signature, content=body["content"], evidence=body["evidence"],
                        files=list(body["files"]))
        if method == "accept":
            evidence.accept(app, group, row, data)
        elif method in ("transfer", "transfer-preview"):
            ensure(row["after"] and not group["draft"], "dependency")
            tasks, states = evidence.assess(app, group)
            task = tasks[ident]
            ensure(task and not roots.active(app, row["task"]), "busy")
            payload, grant = evidence.transfer(app, group, row, states, task)
            proof = evidence.seal(app, group, grant)
            if method == "transfer-preview":
                return dict(payload=payload, recipient=roots.recipient(task), seal=proof)
            ensure(proof == data.get("seal"), "stale")
            group["transfers"][ident] = grant
            repo.save(app, group)
        elif method == "revoke":
            group["transfers"].pop(ident, None)
            if group["state"] == "running":
                queue.pause(app, group, "permission", group["cursor"])
            else:
                repo.save(app, group)
        else:
            raise Issue("invalid")
