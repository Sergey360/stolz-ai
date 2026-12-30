"""Resumable, user-confirmed project setup. No implicit publication or task execution."""

import json
import os
import re
import threading
import time
import uuid
from pathlib import Path

from . import bootstrap_archive as archive
from . import bootstrap_git as git
from . import bootstrap_net as net
from . import bootstrap_paths as paths
from . import bootstrap_tools as tools
from . import preferences
from .bootstrap_paths import Problem, check
from .paths import Block, digest, folder, identity, pinned
from .profile import policy
from .runner import Retry

JOURNAL = "projectSetup"
MAX_PLANS = 80
REQUEST = re.compile("[a-f0-9]{32}")
TOOLS = ("spec-check", "spec-install", "spec-init", "ask-plan", "ask", "complete")


def public(item):
    result = {k: v for k, v in item.items() if k not in (
        "intent", "known", "policy", "config", "inputs", "treeId", "stageId", "gitId", "gitProgram",
    )}
    if "help" in result:
        result["help"] = {k: v for k, v in result["help"].items() if k != "binding"}
    if "source" in result:
        result["source"] = {k: v for k, v in result["source"].items() if k != "stamp"}
    if "origin" in result:
        result["origin"] = {k: v for k, v in result["origin"].items() if k != "stamp"}
    result["instructions"] = tools.instructions(item)
    return result


def same_path(a, b):
    return os.path.normcase(a).casefold() == os.path.normcase(b).casefold()


class Bootstrap:
    def __init__(self, app):
        self.app, self.store, self.home = app, app.store, app.home
        self.locks = set()
        self.urls = {}
        self.tool_lock = threading.Lock()
        for item in self.records().values():
            if item.get("state") != "running":
                continue
            # Reconcile a completed placement using the identity stored before rename.
            if item.get("step") == "place":
                root = Path(item["root"])
                try:
                    paths.verify(root, item["treeId"])
                    item["known"][str(root)] = item["treeId"]
                    self.done(item, "place")
                except (Block, OSError):
                    pass
            uncertain = item.get("sent")
            self.save(item, state="unknown" if uncertain else "paused",
                      issue="unknown" if uncertain else "interrupted")

    def records(self):
        return self.store.setting(JOURNAL, default={})

    def save(self, item, **updates):
        with self.store.mutex:
            rows = self.records()
            item.update(updates)
            item["revision"] += 1
            item["updated"] = int(time.time())
            rows[item["id"]] = item
            self.store.setting(JOURNAL, rows)

    def done(self, item, operation, **updates):
        if operation not in item["done"]:
            item["done"].append(operation)
        self.save(item, sent=False, **updates)

    def defaults(self):
        config, _ = net.settings(self.home)
        nav = preferences.groups(self.store)
        last = nav["projects"].get(nav.get("added"), {})
        parent = config.get("parent") or self.store.setting("projectParent")
        if not parent:
            parent = str(Path(last["root"]).parent) if last else str(Path.home() / "Projects")
        rows = [dict(id=r["id"], root=r["root"], state=r["state"], step=r["step"],
                     revision=r["revision"], updated=r["updated"]) for r in self.records().values()
                if r["state"] not in ("ready", "closed")]
        services = [dict(id=k, host=r["host"], account=r["account"]) for k, r in config.get("services", {}).items()]
        return dict(parent=parent, services=services, skills=tools.trusted_skills(self.app),
                    pending=sorted(rows, key=lambda r: r["updated"], reverse=True),
                    agent=preferences.get(self.store)["connectionId"])

    def plan(self, data):
        key = data.get("request")
        check(isinstance(key, str) and REQUEST.fullmatch(key))
        limits, version = policy(self.home)
        signature = digest(json.dumps(data, sort_keys=True))
        with self.store.mutex:
            old = self.records().get(key)
            if old:
                check(old["inputs"] == signature, "stale")
                return public(old)
        source, private = net.parse(self.home, data.get("source", ""),
                                    local_git=data.get("localGit") is True)
        name = data.get("name") or source.get("name")
        item = paths.inspect(self.home, data.get("parent"), name, limits)
        setup = "clone" if source["kind"] == "git" else data.get("git", "none")
        check(setup in ("none", "local", "origin", "service") or
              (setup == "clone" and source["kind"] == "git"))
        item.update(id=key, revision=0, inputs=signature, step="plan", source=source,
                    policy=version, config=net.settings(self.home)[1], state="plan", done=[],
                    name=name, git=setup, client=data.get("client", "none"), issue="",
                    language=preferences.get(self.store)["language"],
                    spec=bool(item["required"] or data.get("spec") is True), sent=False)
        check(item["client"] in tools.TOOLS)
        if setup != "none":
            check(not limits["strict"] and not {"git", "shell"}.intersection(limits["disabled"]), "policy")
            program = git.program(self.app, "git")
            item.update(gitProgram=program.fingerprint if program else "", gitAvailable=bool(program))
            if setup == "origin":
                item["origin"], _ = net.parse(self.home, data.get("origin", ""), origin=True)
            elif setup == "service":
                item["service"] = git.service_plan(self.home, data)
                item["origin"], _ = net.parse(self.home, item["service"]["url"], origin=True)
        if selected := data.get("skill"):
            skill = tools.skill(self.app, selected)
            acceptable = ({"openspec"} if item["spec"] else set()) | (
                {"git", (item.get("origin") or source).get("service")} if setup != "none" else set()
            )
            check(acceptable.intersection(skill["purposes"]), "skill")
            item["skill"] = skill
        with self.store.mutex:
            rows = self.records()
            old = rows.get(key)
            if old:
                check(old["inputs"] == signature, "stale")
                return public(old)
            if len(rows) >= MAX_PLANS:
                retired = sorted([d for d in rows.values() if d["state"] in ("closed", "ready")],
                                 key=lambda v: v["updated"])
                check(retired, "plans")
                rows.pop(retired[0]["id"])
                self.store.setting(JOURNAL, rows)
            if private:
                self.urls[key] = private
            self.save(item)
        return public(item)

    def guard(self, item):
        self.app.authorize()
        check(not self.app.shutdown.is_set(), "interrupted")
        limits, version = policy(self.home)
        check(version == item["policy"] and item["config"] == net.settings(self.home)[1], "stale")
        check(not {"bootstrap", "write"}.intersection(limits["disabled"]), "policy")
        return limits

    def before(self, item, step):
        paths.verify_plan(self.home, item, self.guard(item))
        self.save(item, step=step, state="running", issue="")

    def preview_remote(self, item):
        check(item["git"] in ("origin", "service") and not item["done"], "stale")
        self.before(item, "inspect")
        def guard():
            return self.guard(item)

        if item["git"] == "origin":
            facts = git.inspect_remote(self.app, item, guard)
        else:
            facts = git.verify_service(self.app, item["service"], guard)
        self.save(item, authority=facts, state="plan")

    def receive(self, item):
        def guard():
            return self.guard(item)

        root, source = Path(item["root"]), item["source"]
        self.before(item, "receive")
        # A failed download can leave partial files only in its own hidden directory.
        stage = root.parent / (".stolz-import-" + uuid.uuid4().hex)
        stage_id = paths.create(stage, item["known"])
        self.save(item, stage=str(stage), stageId=stage_id)
        tree = stage / "tree"
        with pinned(stage):
            paths.verify(stage, stage_id)
            if source["kind"] == "git":
                info = git.clone(self.app, item, tree, guard)
            elif source.get("web"):
                info = net.download(self.home, self.urls.get(item["id"]), tree, guard, item["name"])
            else:
                folder(str(Path(source["path"]).parent))
                info = archive.local_unpack(source["path"], source["stamp"], tree, guard, item["name"])
            guard()
            self.urls.pop(item["id"], None)
            self.done(item, "receive", treeId=identity(folder(str(tree))), received=info, state="trust")

    def register(self, item):
        root = Path(item["root"])
        self.before(item, "register")
        with pinned(root), self.store.mutex:
            paths.verify(root, item["known"][str(root)])
            nav = preferences.groups(self.store)
            desc = preferences.describe(self.home, root)
            if desc["key"] not in nav["projects"]:
                preferences.navigate(self.store, dict(action="add", revision=nav["revision"], root=str(root)))
            self.store.setting("projectParent", str(root.parent))
            # Persist the continuation in the same journal record as registration.
            self.done(item, "register", project=desc["key"], state="setup" if item["spec"] else "ready",
                      step="spec" if item["spec"] else "ready", issue="")

    def local_step(self, item, path, *, init=False):
        """Journal the prospective directory identity before publishing it.

        If the process dies after rename there is still a unique object to
        reconcile. Neither an unrelated empty directory nor a new .git is adopted.
        """
        step = "init" if init else "folder"
        self.before(item, step)
        stage = path.parent / (".stolz-import-" + uuid.uuid4().hex)
        stage_id = paths.create(stage, item["known"])
        with pinned(stage):
            paths.verify(stage, stage_id)
            if init:
                tree_id = git.init(self.app, item, stage, lambda: self.guard(item))
            else:
                tree_id = paths.create(stage / "tree", {str(stage): stage_id})
        intent = dict(root=str(path), stage=str(stage), stageId=stage_id, treeId=tree_id,
                      entry=".git" if init else "tree", step=step)
        self.save(item, intent=intent)
        self.finish_local(item)

    def finish_local(self, item):
        intent = item["intent"]
        path = Path(intent["root"])
        if not paths.attr(path) or intent["step"] != "init":
            paths.parent_path(path.parent, item["known"][str(path.parent)])
        else:
            paths.verify(path.parent, item["known"][str(path.parent)])
        self.guard(item)
        if not paths.attr(path):
            paths.publish(dict(intent, known=dict(item["known"])))
        paths.verify(path, intent["treeId"])
        if intent["step"] == "init":
            item["gitId"] = intent["treeId"]
        else:
            item["known"][str(path)] = intent["treeId"]
        item.pop("intent", None)
        self.done(item, intent["step"])

    def build(self, item, data):
        root, source = Path(item["root"]), item["source"]
        selected = item["git"]
        def guard():
            return self.guard(item)

        if selected != "none":
            check(item["gitAvailable"], "noGit")
        if selected in ("origin", "service"):
            check(item.get("authority"), "inspectFirst")
        if selected == "origin" and item["authority"].get("history") and "linkAccepted" not in item["done"]:
            check(data.get("linkOnly") is True, "history")
            self.done(item, "linkAccepted")
        if item.get("skill"):
            tools.skill(self.app, item["skill"]["id"])
        if item.get("intent"):
            self.finish_local(item)
        for path in item["missing"]:
            if path in item["known"] or path == str(root) and source["kind"] != "empty":
                continue
            self.local_step(item, Path(path))
        if source["kind"] != "empty":
            if "receive" not in item["done"]:
                self.receive(item)
                return
            if "place" not in item["done"]:
                check(data.get("trust") is True, "trust")
                if item["received"].get("pointers"):
                    check(data.get("acceptPointers") is True, "pointers")
                    item["limited"] = True
                self.before(item, "place")
                paths.publish(item)
                self.done(item, "place")
        if selected not in ("none", "clone") and "init" not in item["done"]:
            self.local_step(item, root / ".git", init=True)
        if selected == "service" and "remote" not in item["done"]:
            self.before(item, "remote")
            remote = git.create_remote(self.app, item, guard, lambda: self.save(item, sent=True))
            self.done(item, "remote", remoteId=remote)
        if selected in ("origin", "service") and "attach" not in item["done"]:
            self.before(item, "attach")
            with pinned(root):
                paths.verify(root, item["known"][str(root)])
                if not (item.get("linkIntent") and git.attached(root, item)):
                    self.save(item, linkIntent=True)
                    git.attach(self.app, item, root, guard)
            self.done(item, "attach")
        if "register" not in item["done"]:
            self.register(item)

    def setup(self, item, action, data):
        check("register" in item["done"] and item["spec"], "stale")
        root = Path(item["root"])
        paths.verify(root, item["known"][str(root)])
        def guard():
            return self.guard(item)

        def mark():
            self.save(item, sent=True)

        self.before(item, action)
        if action == "complete":
            tools.check_binding(self.app, item)
            self.save(item, state="ready", step="ready")
            return
        if action == "ask-plan":
            selected = data.get("skill")
            if selected:
                option = tools.skill(self.app, selected, root)
                check("openspec" in option["purposes"], "skill")
                item["skill"] = option
            assigned, prompt = tools.assistant(self.app, item, data.get("connection", ""))
            item["help"] = dict(connection=assigned["connection"], recipient=assigned["recipient"],
                                prompt=prompt, model=assigned["model"], binding=digest(repr((assigned, prompt))))
            self.save(item, state="setup")
            return
        if action == "ask":
            check(item.get("help"), "stale")
            text = tools.advise(self.app, item, guard, mark)
            item.pop("help", None)
            self.done(item, action, advice=text, state="setup")
            return
        if action in ("spec-install", "spec-init"):
            check(self.tool_lock.acquire(blocking=False), "busy")
            try:
                if action == "spec-install":
                    check(item.get("specStatus", {}).get("reason") == "noSpec", "stale")
                    tools.install(self.app, item, guard, mark)
                else:
                    check(item.get("specStatus", {}).get("reason") == "unbound", "stale")
                    tools.initialize(self.app, item, guard, mark)
                self.done(item, action)
            finally:
                self.tool_lock.release()
        if action == "spec-check":
            tools.recover_install(self.app, item, guard)
        result = tools.inspect(self.app, item, guard)
        self.save(item, state="setup", specStatus=result,
                  projectSkills=tools.trusted_skills(self.app, root))

    def operate(self, item, action, data):
        if action == "close":
            check(not item.get("sent") and item["state"] != "unknown", "unknown")
            self.urls.pop(item["id"], None)
            self.save(item, state="closed", issue="")
            return
        if action in ("find-remote", "accept-remote"):
            check(item["state"] in ("unknown", "remoteReview") and item["step"] == "remote", "stale")
            self.guard(item)
            if action == "find-remote":
                match = git.find_remote(self.app, item, lambda: self.guard(item))
                self.save(item, state="remoteReview", match=match, issue="")
            else:
                check(item["state"] == "remoteReview" and item.get("match"), "stale")
                self.done(item, "remote", remoteId=item["match"], acceptedExisting=True)
                self.build(item, data)
            return
        if item.get("sent") or item["state"] == "unknown":
            if item.get("step") in ("spec-install", "spec-init", "ask") and action == "spec-check":
                # A read-only check can recover from a lost installation response.
                item.pop("help", None)
                self.save(item, sent=False, issue="", state="setup")
            else:
                raise Problem("unknown")
        self.guard(item)
        if action == "inspect":
            self.preview_remote(item)
        elif action == "run":
            check("register" not in item["done"], "stale")
            self.build(item, data)
        elif action in TOOLS:
            self.setup(item, action, data)
        else:
            raise Problem("invalid")

    def get(self, data):
        key = data.get("id")
        check(isinstance(key, str), "stale")
        item = self.records().get(key)
        check(item, "stale")
        return item

    def request(self, method, data):
        self.app.authorize()
        if method == "bootstrap-defaults":
            return self.defaults()
        if method == "bootstrap-suggest":
            return net.suggest(self.home, data["text"])
        if method == "bootstrap-plan":
            return self.plan(data)
        with self.store.mutex:
            item = self.get(data)
            if method == "bootstrap-status" or item["state"] in ("closed", "ready"):
                return public(item)
            check(method == "bootstrap-action" and data.get("confirmed") is True)
            check(type(data.get("revision")) is int and data["revision"] == item["revision"], "stale")
            check(not any(same_path(item["root"], key) for key in self.locks), "busy")
            self.locks.add(item["root"])
        try:
            self.operate(item, data["action"], data)
            return public(item)
        except (Block, OSError, Retry, ValueError, TypeError, KeyError) as exc:
            code = exc.code if isinstance(exc, Problem) else (
                "access" if isinstance(exc, OSError) else "unavailable"
            )
            if item["state"] == "running":
                uncertain = item["sent"]
                if item["step"] == "remote" and code in ("signin", "denied", "quota", "conflict", "rejected"):
                    uncertain = False
                self.save(item, state="unknown" if uncertain else "paused",
                          issue=code, sent=uncertain)
                return public(item)
            raise
        finally:
            with self.store.mutex:
                self.locks.discard(item["root"])

    def handle(self, method, data):
        try:
            return self.request(method, data)
        except Problem as exc:
            return dict(error=exc.code)
        except (KeyError, ValueError, TypeError, Block, OSError, RuntimeError):
            return dict(error="unavailable")
