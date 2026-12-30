"""Profile-scoped proofs. Local inventory and explicit probes have different entry points."""

import threading
import time
import uuid
from pathlib import Path

from . import api_profiles, clients, probes, provider_budget, teams
from .paths import Block, digest
from .profile import policy

STALE = "Подключение изменилось. Обновите список и повторите проверку."
BUSY = "Проверка уже идёт. Дождитесь результата или остановите её."
CONFIRM = "Просмотрите запрос и подтвердите отправку ещё раз."
DENIED = "Профиль запрещает эту проверку."
RECORDS = "connectionProofs"
VERSION = 1
TTL = 900
TIMEOUT = 45
PREVIEW = 120
LIMIT = 4


def allowed_roles(p, key, profile):
    disabled = set(p["disabled"])
    if disabled.intersection({"models", "discovery", "diagnostics", "steps"}):
        return []
    if profile:
        if not profile["standalone"]:
            return []
    elif "allowedRoots" in p or "agentAllowed" in p or p["strict"]:
        return []
    roles = []
    for role in teams.ROLES:
        if profile and role == "primary" or key == "claude" and role not in ("documentation", "reviewer"):
            continue
        try:
            teams.check_role(p, role)
            roles.append(role)
        except Block:
            pass
    return roles


def stamp(argv):
    path = Path(argv[0])
    try:
        info = path.stat()
        return digest(repr((argv, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)))
    except OSError:
        raise Block(STALE) from None


class Job:
    def __init__(self, owner, entry, limits, version, profile, role="", selected=None, binding=None):
        self.owner, self.app = owner, owner.app
        self.id = uuid.uuid4().hex
        self.key, self.generation = entry["key"], entry["generation"]
        self.limits, self.policy = limits, version
        self.profile, self.role, self.selected = profile, role, selected
        self.api_identity = (owner.profiles.generation(profile) if profile and role
                             and (profile["protocol"] == "messages" or profile.get("billing")) else None)
        self.test = bool(role)
        self.operation = "probe" if self.test else "catalog"
        self.binding = binding
        self.cancel = threading.Event()
        self.call = self.thread = None
        self.sent = False
        self.models = {}
        self.next_check = 0
        self.deadline = time.monotonic() + PREVIEW
        if not profile:
            adapter = self.app.providers.adapters[self.key]
            self.login = adapter.auth.generation
            self.argv = adapter.command()
            self.program = stamp(self.argv)
            if entry["selected"] and not entry["fixed"]:
                expected = next((v for v in entry["choices"] if v["id"] == entry["selected"]), None)
                if not expected or not owner.matches(self.key, self.argv, expected["id"]):
                    raise Block(STALE)

    def remaining(self):
        return max(.01, self.deadline - time.monotonic())

    def check(self, force=False):
        if self.cancel.is_set() or self.app.shutdown.is_set():
            raise probes.Stopped("cancelled")
        if time.monotonic() >= self.deadline:
            raise probes.Stopped("timeout")
        if not force and time.monotonic() < self.next_check:
            return
        with self.app.store.mutex:
            try:
                self.app.authorize()
                limits, version = policy(self.app.home)
                if version != self.policy:
                    raise probes.Stopped("changed")
                if self.profile:
                    self.owner.profiles.get(self.key, self.profile["revision"])
                    if self.api_identity and self.owner.profiles.generation(self.profile) != self.api_identity:
                        raise probes.Stopped("changed")
                    api_profiles.allowed(limits, self.profile["base"])
                else:
                    adapter = self.app.providers.adapters[self.key]
                    if (adapter.auth.generation != self.login
                            or stamp(self.argv) != self.program
                            or force and adapter.command() != self.argv):
                        raise probes.Stopped("changed")
            except Block:
                raise probes.Stopped("changed") from None
        self.next_check = time.monotonic() + .2

    def claim(self):
        with self.app.store.mutex:
            self.check(True)
            if self.sent or self.owner.jobs.get(self.key) is not self:
                raise probes.Stopped("changed")
            self.owner.record(self, "sending")
            self.sent = True

    def stop(self):
        self.cancel.set()
        if self.call:
            self.call.stop()

    def work(self):
        code = "protocol"
        try:
            self.check(True)
            code = probes.run(self)
        except Exception as exc:
            code = probes.diagnose(self, exc)
        finally:
            self.owner.finish(self, code)


class Readiness:
    def __init__(self, app):
        self.app, self.store = app, app.store
        self.profiles = app.api_steps.profiles
        self.jobs, self.previews, self.cache = {}, {}, {}
        # A previous process may have used a different CLI login or an in-memory API key.
        self.session = uuid.uuid4().hex

    def generation(self, entry, version, limits):
        key = entry["key"]
        if entry["kind"] == "api":
            identity = ("api", entry["revision"])
        else:
            adapter = self.app.providers.adapters[key]
            fixed = None
            if entry["fixed"] and entry["status"] == "configured":
                argv = ((limits.get("isolatedAgent") or {}).get("argv")
                        if limits["strict"] else self.app.argv)
                if key == "claude":
                    # Passive discovery never executes or reads even a pinned launcher.
                    cmd = limits.get("isolatedClaude")
                    argv = cmd.get("argv") if isinstance(cmd, dict) else None
                try:
                    if not isinstance(argv, list | tuple) or not argv or not clients.local(argv[0]):
                        raise Block(STALE)
                    fixed = stamp(argv)
                except Block:
                    entry["status"] = "changed"
            identity = (entry["status"], entry["selected"], adapter.auth.generation, fixed)
        return digest(repr((self.session, key, identity, version)))

    def matches(self, key, argv, selected):
        roots = clients.excluded(self.store, policy(self.app.home)[0])
        pin = clients.preferences(self.store)["pins"].get(key)
        option = clients.candidate(key, pin["path"] if pin else str(argv[0]), "manual", roots)
        if not option and not pin:  # POSIX npm launchers may point to a differently named script.
            return any(v.path == Path(argv[0]) and v.fingerprint == selected
                       for v in clients.scan((key,), roots)[key])
        return bool(option and option.path == Path(argv[0]) and option.fingerprint == selected)

    def record(self, job, code):
        rows = self.store.setting(RECORDS, default={})
        target = rows.setdefault(job.key, {})
        cached = self.cache.get(job.key)
        if code in ("changed", "signin", "version", "forbidden") or (
            not job.test and cached and cached.binding and cached.binding != job.binding
        ):
            for old in target.values():
                old["generation"] = ""
        item = dict(code=code, at=int(time.time()), generation=job.generation, version=VERSION)
        if job.test:
            item.update(role=job.role, model=job.selected["id"], effort=job.selected.get("effort", ""))
        else:
            item["count"] = len(job.models)
        target[job.operation] = item
        live = set(self.profiles.read()) | set(clients.NAMES)
        self.store.setting(RECORDS, {k: v for k, v in rows.items() if k in live})

    @staticmethod
    def observed(value, generation, now):
        result = dict(value)
        if value["code"] == "sending":
            result["code"] = "unknown"
        if value["generation"] != generation:
            result["stale"] = "changed"
        elif not 0 <= now - value["at"] < TTL:
            result["stale"] = "expired"
        result.pop("generation")
        return result

    def inventory(self, *, refresh=False, details=True):
        result = clients.inventory(self.app, refresh=refresh)
        with self.store.mutex:
            p, version = policy(self.app.home)
            rows = self.store.setting(RECORDS, default={})
            profiles = self.profiles.read()
            now = int(time.time())
            for entry in result["entries"]:
                key = entry["key"]
                generation = self.generation(entry, version, p)
                profile = profiles.get(key)
                if entry["kind"] == "api" and (not profile or profile["revision"] != entry["revision"]):
                    raise Block(STALE)
                entry["generation"] = generation
                allowed = (result["enabled"] and entry["status"] in ("configured", "pinned", "found")
                           and not set(p["disabled"]).intersection({"diagnostics", "models", "steps"}))
                if key == "claude":
                    entry["isolationRequired"] = not entry["fixed"]
                    allowed = allowed and entry["fixed"]
                if profile and profile["protocol"] == "effects":
                    allowed = False
                entry["canCheck"] = allowed
                entry["roles"] = allowed_roles(p, key, profile) if allowed else []
                entry["login"] = not profile and self.app.providers.adapters[key].auth.pending
                for name, value in rows.get(key, {}).items():
                    entry[name] = self.observed(value, generation, now)
                if key in self.jobs:
                    job = self.jobs[key]
                    entry["running"] = dict(id=job.id, operation=job.operation)
                if details:
                    old = self.cache.get(key)
                    entry["models"] = (dict(old.models) if old and old.generation == generation
                                       and not entry.get("catalog", {}).get("stale") else {})
                    entry["requiresStandalone"] = bool(profile and not profile["standalone"])
                    if profile and profile["model"]:
                        entry["configuredModel"] = profile["model"]
                        entry["models"].setdefault(profile["model"], profile["efforts"])
                        entry["configuredEffort"] = profile["effort"]
            result.update(ttl=TTL, timeout=min(TIMEOUT, p["turnSeconds"]), version=VERSION)
        return result

    def report(self):
        # No names of profiles, models, programs, recipients, arguments or project data.
        result = []
        number = 0
        for entry in self.inventory(details=False)["entries"]:
            key = entry["key"]
            if entry["kind"] == "api":
                number += 1
                key = f"api-{number}"
            row = dict(connection=key, status=entry["status"], login=entry["login"],
                       running=bool(entry.get("running")), canCheck=entry["canCheck"])
            for field in ("catalog", "probe"):
                if field in entry:
                    row[field] = {k: v for k, v in entry[field].items() if k not in ("model", "effort")}
            result.append(row)
        return dict(version=VERSION, ttl=TTL, entries=result)

    def prepare(self, data, *, test):
        key = data.get("key")
        view = self.inventory(refresh=True)
        entry = next((e for e in view["entries"] if e["key"] == key), None)
        if not entry or data.get("generation") != entry["generation"]:
            raise Block(STALE)
        if not entry["canCheck"]:
            raise Block(DENIED)
        if key in self.jobs:
            raise Block(BUSY)
        p, version = policy(self.app.home)
        if self.generation(entry, version, p) != entry["generation"]:
            raise Block(STALE)
        profile = self.profiles.read().get(key)
        if profile:
            api_profiles.allowed(p, profile["base"])
        if not test:
            return Job(self, entry, p, version, profile)
        role, model, effort = data.get("role"), data.get("model"), data.get("effort", "")
        if role not in entry["roles"]:
            raise Block(DENIED)
        if (not isinstance(model, str) or model not in entry["models"]
                or not isinstance(effort, str) or effort and effort not in entry["models"][model]):
            raise Block("Выберите доступную модель и уровень рассуждения.")
        selected = dict(id=model)
        if effort:
            selected["effort"] = effort
        old = self.cache.get(key)
        if key in ("codex", "qwen", "claude") and (not old or not old.binding):
            raise Block(STALE)
        return Job(self, entry, p, version, profile, role, selected, old.binding if old else None)

    def start(self, job):
        if (job.key in self.jobs or len(self.jobs) >= LIMIT or self.app.closing
                or self.app.shutdown.is_set()):
            raise Block(BUSY)
        try:
            job.check(True)
        except probes.Stopped:
            raise Block(STALE) from None
        self.previews.pop(job.key, None)
        job.deadline = time.monotonic() + min(TIMEOUT, job.limits["turnSeconds"])
        self.jobs[job.key] = job
        job.thread = threading.Thread(target=job.work, name="connection-probe", daemon=True)
        try:
            job.thread.start()
        except RuntimeError:
            self.jobs.pop(job.key, None)
            raise Block(BUSY) from None
        return dict(id=job.id)

    def finish(self, job, code):
        with self.store.mutex:
            if self.jobs.get(job.key) is not job:
                return
            try:
                try:
                    job.check(True)
                except probes.Stopped as exc:
                    if exc.code == "changed":
                        return  # never certify or replace a new configuration
                    code = exc.code
                if job.sent and code in ("cancelled", "timeout", "network", "server", "protocol"):
                    code = "unknown"
                self.record(job, code)
                if job.key == "claude":
                    self.app.providers.adapters[job.key].record(job, code)
                if code in ("changed", "signin", "version", "forbidden"):
                    self.cache.pop(job.key, None)
                if not job.test:
                    self.cache.pop(job.key, None)
                    if job.models and code in ("catalog", "model", "effort"):
                        job.observed_at = time.time()
                        self.cache[job.key] = job
            finally:
                self.jobs.pop(job.key, None)
                if job.sent:
                    with self.store.db as db:
                        if code in ("signin", "forbidden", "quota", "redirect", "rejected"):
                            provider_budget.settle(db, "probe:" + job.id)
                        else:
                            provider_budget.interrupted(db, "probe:" + job.id)

    def handle(self, method, data):
        if method == "readiness-list":
            return self.inventory(refresh=data.get("refresh") is True,
                                  details=data.get("details") is not False)
        if method == "readiness-report":
            return self.report()
        with self.store.mutex:
            self.app.authorize()
            if method == "readiness-options":
                return clients.options(self.app, data)
            if method == "readiness-use":
                job = self.prepare(data, test=False)
                saved = self.cache.get(job.key)
                if (job.key == "claude" or job.profile or not saved or saved.generation != job.generation
                        or saved.program != job.program or not saved.models
                        or time.time() - saved.observed_at >= TTL):
                    raise Block(STALE)
                return dict(profile=saved.binding,
                            models=[dict(id=k, efforts=v) for k, v in saved.models.items()])
            if method == "readiness-check":
                return self.start(self.prepare(data, test=False))
            if method == "readiness-preview":
                job = self.prepare(data, test=True)
                self.previews = {k: v for k, v in self.previews.items() if v.deadline > time.monotonic()}
                self.previews[job.key] = job
                previous = self.store.setting(RECORDS, default={}).get(job.key, {}).get("probe", {})
                return dict(key=job.key, ticket=job.id, recipient=probes.recipient(job), role=job.role,
                            request=probes.preview(job.key), model=job.selected, expires=PREVIEW,
                            uncertain=previous.get("code") in ("sending", "unknown"))
            if method == "readiness-run":
                if set(data) != {"ticket", "confirmed"} or data["confirmed"] is not True:
                    raise Block(CONFIRM)
                job = next((j for j in self.previews.values() if j.id == data["ticket"]), None)
                if job is None or time.monotonic() >= job.deadline:
                    raise Block(CONFIRM)
                self.previews.pop(job.key)
                latest = self.prepare(dict(key=job.key, generation=job.generation, role=job.role,
                                           model=job.selected["id"], effort=job.selected.get("effort", "")),
                                      test=True)
                if latest.binding != job.binding or latest.api_identity != job.api_identity:
                    raise Block(STALE)
                return self.start(job)
            if method == "readiness-stop":
                job = next((j for j in self.jobs.values() if j.id == data.get("id")), None)
                if job:
                    job.stop()
                return dict(stopped=bool(job))
        raise Block(DENIED)

    def close(self):
        with self.store.mutex:
            jobs = list(self.jobs.values())
            for job in jobs:
                job.stop()
        for job in jobs:
            job.thread.join()
