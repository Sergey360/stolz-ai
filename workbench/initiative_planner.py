"""One owner-reviewed, read-only planning call. No task, tree, permissions or ambient history."""

import json
import uuid

from . import initiative_evidence as evidence, initiative_plan as plan, initiative_roots as roots
from . import initiative_store as repo, preferences, role_calls, teams
from .giga import wire
from .initiative_plan import ensure
from .paths import digest
from .profile import policy, unique_entries


def resolve(app, group, name):
    key, root = group["project"], group["root"]
    roots.project(app, root, key)
    limits = policy(app.home)[0]
    ensure(not set(limits["disabled"]) & {"initiatives", "planner", "subagent", "ask"}, "policy")
    settings = preferences.get(app.store)
    grant = None
    if name == "default":
        config = dict(connection=settings["connectionId"], agentProfile=settings["agentProfile"],
                      model=settings["models"]["primary"])
    elif name == "gigacode":
        config = dict(connection=name)
    else:
        ensure(isinstance(name, str) and name.startswith("team/"), "recipient")
        team = teams.get(app.store)["items"].get(name[5:])
        ensure(team and team["projects"].get(key) == root and "planner" in team["roles"], "recipient")
        config = team["roles"]["planner"]
        grant = (team["grants"][key], team["revision"])
    ensure(config["connection"] != "manual", "recipient")
    assignment = teams.resolve(app, config, "planner", {key: root})
    ensure(assignment.get("protocol") != "images" and (not grant or assignment == config), "recipient")
    return assignment, grant


def preview(app, group, name):
    ensure(group["state"] == "draft" and group["draft"], "draft")
    ensure(not group["planner"], "unknown")
    assigned, grant = resolve(app, group, name)
    draft = group["draft"]
    language = "Russian" if preferences.get(app.store)["language"] == "ru" else "English"
    prompt = (
        "Propose independent results for the owner's goal. Write values in " + language +
        ". Do not use tools, visit links, invent rights, or plan automatic execution. "
        "Produce one result for one coherent fix. Avoid splitting coding, review and tests "
        "of the same change into separate projects. Each part should be independently useful "
        "and verifiable. Explain who needs each outcome and why it is separate. "
        "Suggest joint acceptance checks. Return only a JSON object with exactly these fields. "
        "checks: nonempty array of strings. items: nonempty array of objects, each containing "
        "title, outcome, why, ready (start conditions), verify (acceptance), sources (plain description), "
        "each a short string, and after (array of prerequisite numbers, counting from 1, [] for none). "
        "User data:\n" + wire(dict(goal=draft["goal"], decisions=draft["decisions"]))
    )
    ensure(not app.api_steps.profiles.contains_key(prompt), "content")
    signature = evidence.seal(app, group, [assigned, grant, prompt, name])
    return dict(prompt=prompt, recipient=teams.presentation(assigned), seal=signature), assigned, grant


def recover(app):
    db = app.store.db
    for (ident,) in db.execute("SELECT id FROM initiatives WHERE state='draft'").fetchall():
        group = repo.get(db, ident)
        job = group.get("planner") or {}
        if job.get("state") in ("preparing", "sending"):
            group["planner"] = dict(job, state="unknown" if job["state"] == "sending" else "failed")
            repo.save(app, group)


def ask(app, data):
    store = app.store
    name = data.get("executor")
    key = plan.key(data["id"])
    token = uuid.uuid4().hex
    slot = "initiative/" + key
    with store.mutex:
        group = repo.get(store.db, key)
        ensure(group["rev"] == data.get("rev") and data.get("confirmed") is True, "stale")
        card, assigned, grant = preview(app, group, name)
        ensure(card["seal"] == data.get("seal"), "stale")
        ensure(slot not in app.active and not app.diagnostic and len(app.active) < app.limits()[0], "busy")
        group.update(planner=dict(state="preparing", token=token, recipient=card["recipient"]))
        repo.save(app, group)
        app.active[slot] = next(i for i in range(1, 6) if i not in app.active.values())

    def check():
        app.authorize()
        with store.mutex:
            live = repo.get(store.db, key)
            ensure(not app.shutdown.is_set() and live["rev"] == group["rev"]
                   and (live.get("planner") or {}).get("token") == token, "stale")

    def verify():
        check()
        ensure(resolve(app, group, name) == (assigned, grant), "recipient")

    def claim(sid):
        with store.mutex:
            verify()
            job = group["planner"]
            ensure(job["state"] == "preparing", "stale")
            if sid is not None:
                # A standalone planner cannot own a task. Retire this isolated
                # session ID so neither a later author nor another role can claim it.
                ensure(not store.retired("retiredSession", digest(sid)) and not store.db.execute(
                    "SELECT 1 FROM session_owners WHERE stamp=?", (digest(sid),)
                ).fetchone(), "recipient")
                store.setting("retiredSession:" + digest(sid), True)
            job["state"] = "sending"
            repo.save(app, group)

    received = False
    try:
        raw, _ = role_calls.text_call(app, assigned, card["prompt"], check, 80, claim, token=token)
        received = True
        parsed = plan.suggestions(json.loads(raw, object_pairs_hook=unique_entries), base=group["draft"])
        with store.mutex:
            verify()
            ensure(group["planner"]["state"] == "sending", "recipient")
            # No implicit replacement of manual edits or change to approved tasks.
            draft = group["draft"]
            draft["items"].extend(parsed["items"])
            draft["checks"] = list(dict.fromkeys(draft["checks"] + parsed["checks"]))
            group.update(draft=plan.normalize(draft), planner=None)
            repo.save(app, group)
    except Exception:
        with store.mutex:
            live = repo.get(store.db, key)
            job = live.get("planner") or {}
            if job.get("token") == token:
                job["state"] = ("reply" if received else "unknown" if job.get("state") == "sending" else "failed")
                repo.save(app, live)
                group = live
    finally:
        with store.mutex:
            app.active.pop(slot, None)
            app.wake.set()
    return group
