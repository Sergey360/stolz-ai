"""Owner-facing pipeline service. Only the dispatcher schedules automatic transitions."""

import json
import re
import threading
import time

from . import api_steps, blueprints as bp, profile, scenario_calls as calls, scenario_store as repo, teams
from . import initiative_queue, material_transfer, materials as mat, scenario_versions, studio_files
from . import provider_budget, studio_actions as ops, studio_exchange as exchange, studio_remote, studio_trials
from . import studio_origins as origins, studio_sharing
from .paths import Block, clean, digest

BUSY = "В задаче уже есть незавершённый сценарий."
CONFIRM = "Проверьте входы, назначения и лимит перед запуском."


def seal(value):
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def request_id(data):
    value = data.get("request")
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise Block(CONFIRM)
    return value


def preview(app, data, *, trial=False):
    plan = bp.blueprint(data["plan"])
    db = app.store.db
    ref = repo.reference(db, data, "plan", plan)
    bindings = bp.bindings(data["bindings"])
    repo.safe(app, [plan, bindings])
    rows = {r["id"]: r for r in plan["steps"] if r["enabled"]}
    if set(bindings["members"]) - {r["id"] for r in plan["steps"]}:
        raise Block("В профиле остались назначения удалённых шагов.")
    target = bp.target(app, data.get("target"))
    limits, stamp = bp.authority(app, target)
    shared = origins.review(db, ref, plan, limits)
    limit = teams.limit(data.get("limit", limits["maxSteps"]), limits["maxSteps"])
    errors = bp.issues(plan)
    assignments, balances, groups = {}, {}, {}
    total = 0
    for ident, row in rows.items():
        total += row["mode"] in ("api", "agent", "author")
        try:
            a = bp.resolve(app, target, row, bindings["members"].get(ident), limits, trial=trial)
            if settings := a.get("billing"):
                group = settings["group"]
                groups[group] = groups.get(group, 0) + 1
                balances[ident] = provider_budget.check(app.store.db, settings, groups[group])
            assignments[ident] = a
        except Block as exc:
            errors.append(dict(step=ident, code="assignment", reason=str(exc)))
    if total > limit:
        errors.append(dict(step="", code="budget"))
    inputs = data["values"]
    keys = {r["id"] for r in plan["inputs"]}
    if not isinstance(inputs, dict) or set(inputs) - keys:
        raise Block("Проверьте параметры запуска.")
    repo.safe(app, inputs)
    files = {}
    for row in plan["inputs"]:
        try:
            value = studio_files.owner_value(app, row["type"], inputs.get(row["id"]))
            files[row["id"]] = dict(**value.meta, size=len(value.data))
        except Block as exc:
            errors.append(dict(step=row["id"], code="value", reason=str(exc)))
    if not errors:
        available = {r["id"]: r for r in plan["inputs"] + plan["steps"]}
        for ident, row in rows.items():
            entry = assignments[ident]
            errors.extend(mat.format_issues(row, [available[k] for k in row["needs"]], entry.get("features", [])))
            try:
                material_transfer.check(row, entry, [files[k] for k in row["needs"] if k in files])
                if row.get("operation") in ops.NEW and row["mode"] == "api":
                    exchange.check_space(app, {"materials": files}, row)
            except Block as exc:
                errors.append(dict(step=ident, code="inputType", reason=str(exc)))
    if errors:
        return None, dict(issues=errors)
    config = dict(plan=plan, bindings=bindings, planRef=ref,
                  bindingsRef=repo.reference(db, data, "bindings", bindings), assignments=assignments,
                  policy=stamp, limit=limit, owner=bp.owner(target), task=target["id"] if target else None)
    if shared:
        config["share"] = shared
    if trial:
        config["trial"] = True
    proof = seal([config, inputs, app.store.epoch, balances])
    recipients = {k: teams.presentation(v) for k, v in assignments.items()}
    result = dict(issues=[], recipients=recipients, seal=proof, calls=total, limit=limit, inputs=files, balances=balances)
    if shared:
        result["review"] = shared["actions"]
    return config, result


def start(app, data, *, trial=False, ticket=None):
    db = app.store.db
    request = request_id(data)
    if data.get("confirmed") is not True:
        raise Block(CONFIRM)
    if db.execute("SELECT 1 FROM scenario_runs WHERE id=?", (request,)).fetchone():
        prior = repo.read(db, request)
        if prior["seal"] != data.get("seal") or prior["requestBody"] != seal(data):
            raise Block(repo.CHANGED)
        return repo.describe(prior)
    config, proof = preview(app, data, trial=trial)
    if not config or proof["seal"] != data.get("seal"):
        raise Block(CONFIRM)
    origins.approve(config, data)
    if config["task"] and db.execute(
            "SELECT 1 FROM scenario_runs WHERE task=? AND state NOT IN ('done','stopped') LIMIT 1",
            (config["task"],)).fetchone():
        raise Block(BUSY)
    run = dict(**config, id=request, rev=0, seal=proof["seal"], requestBody=seal(data),
               recipients=proof["recipients"], attempts=[], materials={}, selected={}, feedback={}, pendingApproval={},
               pause=False, calls=0)
    if trial:
        run["trialTicket"] = ticket
    inputs = [repo.attach(run, row["id"], studio_files.owner_value(
        app, row["type"], data["values"][row["id"]]), {}, "owner") for row in run["plan"]["inputs"]]
    repo.advance(run)
    repo.save(app, run, inputs)
    studio_files.release(app, data["values"].values())
    return repo.describe(run)


def fail(app, run, exc):
    from .engine import safe_error

    item = run["attempts"][-1] if run["attempts"] else None
    if item and item.get("remote") and run["state"] in ("sending", *studio_remote.ACTIVE):
        studio_remote.failed(app, run, exc)
        return
    unclear = run["state"] in ("sending", "author")
    state = "unknown" if unclear else "blocked"
    if item and item["state"] in ("intent", "sending", "queued"):
        item.update(state=state, finished=time.time())
    if run["state"] == "intent" and run["pause"]:
        run.update(state="paused", reason="", pause=False)
    else:
        run.update(state=state, reason=repo.UNCLEAR if unclear else safe_error(exc), pause=False)
    repo.save(app, run)


def check_shutdown(app):
    # A standalone run can be between workers or waiting for the user.
    if app.store.db.execute(
            "SELECT 1 FROM scenario_runs WHERE state NOT IN ('done','stopped') LIMIT 1").fetchone():
        raise Block("Завершите или остановите сценарий. Проверьте незавершённые запросы у поставщика.")


def cleanup(app):
    app.share_views.clear()
    studio_files.expire(app, all_files=True)


def recover(app):
    app.staging = {}
    app.studio_trials = {}
    app.share_views = {}
    db = app.store.db
    repo.initialize(db)
    rows = db.execute("SELECT id FROM scenario_runs WHERE state IN ('remote','polling')").fetchall()
    for (rid,) in rows:
        studio_remote.recover(app, repo.read(db, rid))
    rows = db.execute("SELECT id FROM scenario_runs WHERE state IN ('intent','sending')").fetchall()
    for (rid,) in rows:
        run = repo.read(db, rid)
        if run["state"] == "sending":
            fail(app, run, Block(repo.UNCLEAR))
        else:
            run["attempts"][-1].update(state="unsent", finished=time.time())
            repo.advance(run, hold=run["pause"])
            repo.save(app, run)


def execute(app, run, row, item, limits, slot):
    try:
        if run["state"] == "polling":
            studio_remote.transfer(app, run, row, item, limits)
        else:
            calls.invoke(app, run, row, item, limits)
    except Exception as exc:
        with app.store.mutex:
            fresh = repo.read(app.store.db, run["id"])
            if (fresh["state"] in ("intent", "sending", "polling")
                    and fresh["attempts"][-1]["id"] == item["id"]):
                fail(app, fresh, exc)
    finally:
        with app.store.mutex:
            app.active.pop(slot, None)
            app.wake.set()


def dispatch(app, threads):
    """Called under the same mutex as Engine._reserve. At most one step per run per pass."""
    db = app.store.db
    studio_sharing.expire(app)
    studio_trials.expire(app)
    studio_files.expire(app)
    pending = db.execute(
        "SELECT id,task,state FROM scenario_runs WHERE state IN ('ready','author','remote') ORDER BY changed"
    ).fetchall()
    for rid, task_id, state in pending:
        slot = task_id or "studio:" + rid
        if slot in app.active or app.diagnostic or app.closing or app.shutdown.is_set():
            continue
        if task_id and app.api_steps.activity(task_id)["active"]:
            continue
        run = repo.read(db, rid)
        try:
            if state == "author":
                calls.collect(app, run)
                continue
            if len(app.active) >= app.limits()[0]:
                continue
            if state == "remote":
                job = studio_remote.receipt(run)
                if (time.time() < job["next"] and time.time() >= job["created"]
                        or len(app.api_steps.calls) >= api_steps.MAX_CALLS):
                    continue
                row, item, limits = studio_remote.prepare(app, run)
            else:
                if task_id:
                    initiative_queue.auxiliary(app, app.store.get(task_id))
                task, limits, row, a, uses = calls.ready(app, run)
                if row["mode"] == "api" and len(app.api_steps.calls) >= api_steps.MAX_CALLS:
                    continue
                item = calls.attempt(run, row, a, uses)
            if row["mode"] == "author":
                calls.enqueue(app, run, task, row, item)
            elif row["mode"] == "tool":
                value = calls.tool(app, run, row, item)
                result = repo.accept(run, row, item, value)
                repo.save(app, run, [result])
            else:
                if state != "remote":
                    run["state"] = "intent"
                    repo.save(app, run)
                thread = threading.Thread(target=execute, daemon=True, name="studio-" + rid[:8],
                                          args=(app, run, row, item, limits, slot))
                app.active[slot] = next(i for i in range(1, 6) if i not in app.active.values())
                try:
                    thread.start()
                except Exception:
                    app.active.pop(slot, None)
                    raise
                threads.append(thread)
        except Exception as exc:
            # Failed enqueue/commit can mutate the local draft. Reload only the last committed checkpoint.
            fail(app, repo.read(db, rid), exc)


def reassign(app, run, data):
    row = repo.current(run)
    if row["mode"] not in ("api", "agent"):
        raise Block("Для этого шага нельзя сменить подключение.")
    task, limits = calls.live(app, run)
    ident = row["id"]
    binding = bp.bindings(dict(name="run", members={ident: data["member"]}))["members"][ident]
    repo.safe(app, binding)
    a = bp.resolve(app, task, row, binding, limits)
    material_transfer.check(row, a, [run["materials"][v] for v in repo.selected(run, row).values()])
    proof = seal([run["id"], run["rev"], a])
    if data.get("action") == "choice":
        return dict(recipient=teams.presentation(a), seal=proof)
    if data.get("confirmed") is not True or proof != data.get("seal"):
        raise Block(CONFIRM)
    run["bindings"]["members"][ident] = binding
    run["bindingsRef"] = None
    run["recipients"][ident] = teams.presentation(a)
    run["assignments"][ident] = a
    run.update(state="paused", reason="")


def control(app, data):
    run = repo.read(app.store.db, data["id"])
    if run["rev"] != data.get("rev"):
        raise Block(repo.CHANGED)
    action, state = data["action"], run["state"]
    additions = []
    mutation = None
    if run.get("trial") and (action in ("select", "replace", "provide", "choice", "reassign", "return")
                              or action == "resolve" and data.get("value")
                              or action == "resume" and run["calls"]):
        raise Block(studio_trials.LOCKED)
    if (action in ("select", "replace", "return") and state == "done" and run["task"]
            and app.store.db.execute(
                "SELECT 1 FROM scenario_runs WHERE task=? AND state NOT IN ('done','stopped') LIMIT 1",
                (run["task"],)).fetchone()):
        raise Block(BUSY)
    if action in ("replace", "select", "access"):
        additions = scenario_versions.revise(app, run, data)
    elif state in studio_remote.ACTIVE or state == "sending" and run["attempts"][-1].get("remote"):
        studio_remote.control(app, run, data)
    elif action == "pause" and state in ("ready", "author", "sending", "intent"):
        if state == "ready":
            run["state"] = "paused"
        else:
            run["pause"] = True
    elif action == "stop" and state in ("ready", "paused", "blocked", "waiting", "approval"):
        if data.get("confirmed") is not True:
            raise Block("Подтвердите остановку сценария.")
        run.update(state="stopped", reason="")
    elif action == "resume" and state in ("paused", "blocked"):
        calls.ready(app, run)
        repo.advance(run)
    elif action == "approve" and state == "approval":
        task, limits = calls.live(app, run)
        calls.sources(app, run, {run["step"]: run["selected"][run["step"]]}, task, limits)
        if run.get("trial"):
            mutation = studio_trials.approved(app, run)
        if run["pendingApproval"].pop(run["step"], None) != run["selected"][run["step"]]:
            raise Block(repo.CHANGED)
        repo.advance(run, hold=run["pause"])
    elif action == "provide" and state == "waiting":
        _, _, row, a, uses = calls.ready(app, run)
        if row["mode"] != "manual":
            raise Block(repo.CHANGED)
        item = calls.attempt(run, row, a, uses)
        if "chosen" in data:
            ref = data["chosen"]
            if ref not in uses.values() or "value" in data:
                raise Block(repo.CHANGED)
            meta = run["materials"][ref]
            if meta["type"] != row["type"]:
                raise Block(mat.INVALID)
            attrs = {k: meta[k] for k in (
                "name", "mime", "type", "width", "height", "durationMs", "codec", "frames",
                "sound", "sampleRate", "channels", "metadata") if k in meta}
            value = mat.Value(repo.load_material(app.store.db, run, ref), attrs)
            studio_files.safe(app, value)
            item["chosen"] = ref
        else:
            value = studio_files.owner_value(app, row["type"], data["value"])
        additions.append(repo.accept(run, row, item, value))
    elif action == "return" and state in ("approval", "paused", "done", "blocked", "waiting"):
        row = repo.current(run, data["step"])
        ident = row["id"]
        ref = run["selected"].get(ident)
        note = clean(data["note"], 2000).strip()
        repo.safe(app, note)
        task, limits = calls.live(app, run)
        uses = repo.selected(run, row)
        calls.sources(app, run, uses, task, limits)
        if not ref or any(r["step"] == ident and r["uses"] == uses and r.get("note") == note
                          and r.get("result") for r in run["attempts"]):
            raise Block("Уточните причину возврата или измените входные данные.")
        del run["selected"][ident]
        run["feedback"][ident] = note
        repo.invalidate(run)
        repo.advance(run, hold=True)
    elif action in ("choice", "reassign") and state in ("paused", "blocked"):
        choice = reassign(app, run, data)
        if choice:
            return choice
    elif action == "resolve" and state == "unknown":
        if data.get("confirmed") is not True:
            raise Block(repo.UNCLEAR)
        item = run["attempts"][-1]
        item["resolution"] = clean(data.get("note"), 1000)
        repo.safe(app, item["resolution"])
        if item.get("remote") and data.get("value") and (item["remote"].get("stop") or item.get("superseded")):
            raise Block(repo.CHANGED)
        if item.get("remote"):
            item["remote"]["expense"] = "spent"
        if (item["mode"] == "author" or run.get("trial")
                or item.get("remote") and (item["remote"].get("stop") or item.get("superseded"))):
            item["state"] = "reconciled"
            run.update(state="stopped", reason="")
        elif item.get("superseded"):
            if data.get("value"):
                raise Block(repo.CHANGED)
            item["state"] = "reconciled"
            repo.advance(run, hold=True)
        elif data.get("value"):
            task, limits = calls.live(app, run)
            calls.sources(app, run, item["uses"], task, limits)
            row = repo.current(run)
            value = studio_files.owner_value(app, row["type"], data["value"])
            additions.append(repo.accept(run, row, item, value))
            run["pendingApproval"][item["step"]] = item["result"]
            run.update(state="approval", step=item["step"], reason="")
        else:
            item["state"] = "reconciled"
            run.update(state="paused", reason="")
    else:
        raise Block(repo.CHANGED)
    repo.save(app, run, additions, mutation=mutation)
    if additions:
        studio_files.release(app, [data.get("value")])
    return repo.describe(run)


def handle(app, method, data):
    if method == "studio-part":
        return studio_files.upload(app, data)
    with app.store.mutex:
        app.authorize()
        db = app.store.db
        if method.startswith("studio-share-"):
            return studio_sharing.handle(app, method[13:], data)
        if method == "studio-release":
            studio_files.release(app, [data])
            return dict(ok=True)
        if method == "studio-trial-preview":
            return studio_trials.prepare(app, data)
        if method == "studio-trial":
            return studio_trials.begin(app, data)
        if method == "studio-list":
            return dict(actions=ops.ACTIONS, library=repo.library(db), runs=repo.recent(db, data.get("task"), offset=data.get("offset", 0)),
                        limit=profile.policy(app.home)[0]["maxSteps"])
        if method == "studio-save":
            return repo.save_library(app, data)
        if method == "studio-open":
            return repo.record(db, data)
        if method == "studio-drop":
            return repo.drop(app, data)
        if method == "studio-history":
            return bp.history(app, bp.target(app, data))
        if method == "studio-preview":
            return preview(app, data)[1]
        if method == "studio-start":
            return start(app, data)
        if method == "studio-run":
            run = repo.read(db, data["id"])
            if run["rev"] == data.get("rev"):
                return dict(unchanged=True)
            return repo.describe(run)
        if method == "studio-value":
            run = repo.read(db, data["id"])
            return studio_files.payload(db, run, data)
        if method == "studio-control":
            return control(app, data)
        raise Block("Неизвестное действие сценария.")
