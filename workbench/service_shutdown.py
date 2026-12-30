"""An owner's single-use stop decision covers an exact snapshot of affected work."""

import secrets
import threading
import time

from . import conversation, initiative_queue, initiative_store, scenario_store, turns, window
from .giga import wire
from .paths import Block, digest
from .store import require_version

STALE = "Состав работы изменился или подтверждение устарело. Откройте сводку заново."
PAUSED = "Служба остановлена по вашему запросу. Проверьте ход работы и продолжите задачу."
BARRIER = "pauseOnShutdown"
LIFETIME = 90


def pending_task(app, task):
    """Use the same definition for the CLI's strict idle gate and Desktop."""
    return (
        task["state"] not in ("done", "cancelled") and not initiative_queue.stored_only(app, task)
        or turns.uncertain(task)
        or any(task.get(key) for key in (
            "inflight", "nativePending", "syncIntent", "studioReservation", "question", "packageIntent"
        ))
        or conversation.uncertain(task) or window.uncertain(task)
        or bool(conversation.pending(app.store, task))
    )


def snapshot(app):
    """Called under the store mutex. Only counts enter the presentation process."""
    store, db = app.store, app.store.db
    tasks = []
    running = 0
    for task in store.all():
        if not pending_task(app, task):
            continue
        running += int(task["state"] == "running")
        # A long-lived CLI worker may already be sending a *different* turn
        # while the counters, worker and visible phase look identical.
        turn = task.get("turn") or {}
        tasks.append((task["id"], task["state"], task["revision"], task["generation"],
                      task.get("focus"), task.get("lastRun"), (task.get("question") or {}).get("id"),
                      task.get("worker"), task.get("studioReservation"),
                      tuple(turn.get(k) for k in ("role", "step", "phase", "at")),
                      [bool(task.get(k)) for k in ("nativePending", "syncIntent", "inflight", "packageIntent")]))
    groups = []
    for key, rev, state in db.execute("SELECT id,rev,state FROM initiatives WHERE state!='paused' ORDER BY id"):
        if state == "draft":
            planner = initiative_store.get(db, key)["planner"]
            if not planner or planner["state"] in ("failed", "reply"):
                continue
        groups.append((key, rev, state))
    runs = db.execute("SELECT id,rev,state FROM scenario_runs WHERE state NOT IN ('done','stopped') ORDER BY id").fetchall()
    inbox = db.execute("SELECT seq,state FROM inbox WHERE state IN ('queued','prepared','sending','uncertain') ORDER BY seq").fetchall()
    api = db.execute("SELECT step,state FROM api_steps WHERE state IN ('connecting','sending','unknown') ORDER BY step").fetchall()
    trees = db.execute("SELECT id,phase FROM feature_trees WHERE phase NOT IN ('ready','released') ORDER BY id").fetchall()
    jobs = sorted(job.id for job in app.readiness.jobs.values())
    calls = sorted(app.api_steps.calls)
    # Transient reads (including the other window's sync) are drained by the HTTP
    # server too. Capture every in-flight operation that could still change work.
    other = [sorted(app.changing), jobs, trees, app.catalog_lock.locked(), app.diagnostic,
             bool(getattr(app, "decoding", False)), sorted(app.submitting)]
    operations = sum(len(x) if isinstance(x, list) else int(x) for x in other)
    remote = sum(s in scenario_store.PENDING for _, _, s in runs)
    counts = dict(running=running, waiting=len(tasks)-running, scenarios=len(runs),
                  initiatives=len(groups), transfers=len(set(calls) | {k for k, _ in api}) + remote,
                  messages=len(inbox), operations=operations)
    # Also fence a worker still unwinding after the last task save.
    active = sorted(app.active.items())
    if active and not any(counts.values()):
        counts["operations"] = len(active)
    fingerprint = digest(wire([sorted(tasks), groups, runs, inbox, api, calls, other, active]))
    return counts, fingerprint


class Decisions:
    """No service credentials or reusable stop capability are sent to a renderer."""

    def __init__(self):
        self.offers = {}
        self.receipt = None

    def choose(self, server, data):
        app = server.app
        with app.store.mutex:
            if app.closing or app.shutdown.is_set():
                raise Block("Служба останавливается")
            if data.get("profile") != app.store.setting("profileId"):
                raise Block(STALE)
            now = time.monotonic()
            self.offers = {k: v for k, v in self.offers.items() if 0 <= now-v[0] <= LIFETIME}
            if set(data) == {"profile"}:
                counts, version = snapshot(app)
                ticket = secrets.token_hex(24)
                if len(self.offers) >= 16:
                    self.offers.pop(next(iter(self.offers)))
                busy = any(counts.values())
                self.offers[ticket] = (now, version, busy)
                return dict(ticket=ticket, busy=busy, counts=counts)
            if set(data) != {"profile", "ticket", "interrupt", "confirmed"} or not isinstance(data["ticket"], str):
                raise Block(STALE)
            offer = self.offers.pop(data["ticket"], None)
            if (not offer or data["confirmed"] is not True or data["interrupt"] is not offer[2]
                    or snapshot(app)[1] != offer[1]):
                raise Block(STALE)
            if offer[2]:
                # Durable before dispatch is frozen. A crash at any later instruction
                # must have the same manual-resume semantics as an orderly stop.
                with app.store.db as db:
                    db.execute("INSERT OR REPLACE INTO settings VALUES(?, 'true')", (BARRIER,))
                    require_version(db, 14)
            app.closing = True
            app.shutdown.set()
            app.wake.set()
            self.receipt = digest(data["ticket"])
            self.offers.clear()
            calls = list(app.api_steps.calls.values())
            probes = list(app.readiness.jobs.values())
        # No worker is joined while holding the mutex needed by its final save.
        for _, call in calls:
            call.stop()
        for job in probes:
            job.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()
        return {"stopping": True}


def recover(app):
    """Run after normal uncertainty recovery and before enabling the dispatcher."""
    store = app.store
    for t in store.all():
        if t.get("question") and t["question"].get("auto"):
            t["question"]["auto"] = False
            t.update(state="blocked", reason="После остановки службы вопрос ждёт вашего ответа.")
        elif t["state"] == "queued":
            if t.get("question") or conversation.uncertain(t) or t.get("inflight") or turns.uncertain(t):
                t.update(state="blocked", reason="Проверьте вопрос и последствия прерванной работы.")
            else:
                t.update(state="paused", reason=PAUSED)
        else:
            continue
        conversation.stop_unknown(store, t, "control", t["reason"])
    for (rid,) in store.db.execute("SELECT id FROM scenario_runs WHERE state IN ('ready','author')").fetchall():
        run = scenario_store.read(store.db, rid)
        if run["state"] == "ready":
            run.update(state="paused", pause=False)
        else:
            # Keep the existing message token. Collect its actual result once,
            # then stop before dispatching another step.
            run["pause"] = True
        scenario_store.save(app, run)
    with store.db as db:
        db.execute("DELETE FROM settings WHERE key=?", (BARRIER,))
