"""Explicit, isolated readiness probes. Never invoke a task, a tool or a login flow."""

import re
import time
from urllib.parse import urlsplit

from . import agent_protocol, api_transport, models, provider_budget, providers
from .paths import Block
from .runner import Login, Retry

# The exact text shown in the preview is the only content sent to a provider.
INSTRUCTION = "This is a connection test. Do not use any tools."
PROMPT = 'Reply with exactly {"status":"STOLZ_OK"}.'
TEST = INSTRUCTION + "\n" + PROMPT
MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/@+()~-]{0,255}")
EFFORT = re.compile(r"[a-zA-Z0-9_-]{1,32}")


class Stopped(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def choices(rows):
    # A model list is untrusted. Do not retain free-form fields, paths, or
    # credentials disguised as a model name. Reports omit all model names.
    result = {}
    for row in rows:
        key = row["id"]
        if (not MODEL.fullmatch(key) or "://" in key or ":/" in key or ".." in key
                or key.startswith(("sk-", "ghp-", "glpat-")) or key in result):
            raise Stopped("protocol")
        result[key] = [s for s in row["efforts"] if EFFORT.fullmatch(s)]
        if len(result) > 2000 or len(result[key]) > 24:
            raise Stopped("protocol")
    return result


def proof(result, selected):
    if not result.get("text", "").strip():
        return "protocol"
    if result.get("reportedModel") != selected["id"]:
        return "modelUnverified"
    if "effort" in selected and result.get("reportedEffort") != selected["effort"]:
        return "effortUnverified"
    return "answered"


def diagnose(job, exc):
    if isinstance(exc, Stopped):
        return exc.code
    if isinstance(exc, Login):
        return "signin"
    if isinstance(exc, Retry) or time.monotonic() >= job.deadline:
        return "timeout"
    if isinstance(exc, api_transport.Refused):
        if getattr(exc, "status", None) == 403:
            return "forbidden"
        if exc.code in ("auth", "quota", "server", "network", "tls", "redirect", "forbidden"):
            return "signin" if exc.code == "auth" else exc.code
        if exc.code in ("catalog", "rejected") and not job.test:
            return "noCatalog"
        return "rejected" if exc.code == "rejected" else "protocol"
    if isinstance(exc, models.Failure):
        return {"login_required": "signin", "cli_incompatible": "version",
                "model_not_found": "model", "unsupported_effort": "effort",
                "action_denied": "tools"}.get(exc.error["code"], "protocol")
    if isinstance(exc, Block):
        if str(exc) in (provider_budget.PRICE, provider_budget.LIMIT):
            return "quota"
        return {agent_protocol.INCOMPATIBLE: "version", agent_protocol.CHANGED: "changed",
                agent_protocol.CHOICE: "choice", agent_protocol.TOOL: "tools"}.get(str(exc), "protocol")
    return "protocol"


def giga(job):
    app = job.app
    if not app.catalog_lock.acquire(blocking=False):
        raise Stopped("busy")
    try:
        job.check()
        with models.review_workspace() as cwd, models.Child(
            models._args(job.argv), cwd, models._env()
        ) as child:
            session = models.Session(child, cwd, job.deadline, job.check)
            if not job.test:
                rows = session.catalog()["data"]
                job.models = choices(dict(id=m["id"], efforts=m["reasoning_efforts"]) for m in rows)
                return "catalog" if job.models else "noCatalog"
            selected = job.selected
            session.select(selected["id"])
            if "effort" in selected and not session.set_effort(selected["effort"]):
                raise Stopped("effort")
            job.claim()
            reply, _ = session.respond(selected["id"], TEST, lambda _: None)
            # set_effort verifies an explicit applied=true acknowledgement in this same session.
            return proof(dict(text=reply, reportedModel=session.reported_model,
                              reportedEffort=selected.get("effort")), selected)
    finally:
        app.catalog_lock.release()


def managed(job):
    adapter = job.app.providers.adapters[job.key]
    if not adapter.lock.acquire(blocking=False):
        raise Stopped("busy")
    try:
        job.check()
        with models.review_workspace() as cwd, adapter.client(
            job.argv, cwd, job.check, job.remaining(), adapter.salt
        ) as client:
            client.initialize()
            if job.test:
                client.require(job.binding)
                client.open(job.selected, None, auxiliary=True)
                client.require(job.binding)
                reply = client.reply(TEST, job.claim)
                return proof(dict(text=reply, reportedModel=client.model.get("id"),
                                  reportedEffort=client.model.get("effort")), job.selected)
            rows = client.catalog()
            job.binding = client.binding
            client.require(job.binding)
            providers.checked_profile(dict(route="cli", connectionId=job.key, agentProfile=job.binding),
                                      job.limits, store=job.app.store)
            job.models = choices(rows)
            return "catalog" if job.models else "noCatalog"
    finally:
        adapter.lock.release()


def api(job):
    steps = job.app.api_steps
    row = job.profile
    with job.app.store.mutex:
        job.check()
        _credential(steps, row)
        try:
            job.call = steps.reserve(job.id, job.key)
        except Block:
            raise Stopped("busy") from None

    def authorize():
        with job.app.store.mutex:
            job.check()
            current = steps.profiles.get(job.key, row["revision"])
            key = _credential(steps, current)
            if job.test:
                if steps.profiles.contains_key(body, key):
                    raise Stopped("protocol")
                provider_budget.claim(job.app.store, row.get("billing"), "probe:" + job.id, job.claim)
            return key

    try:
        protocol, body = ("messagesCatalog" if row["protocol"] == "messages" else "catalog"), None
        if job.test:
            protocol = row["protocol"]
            body = api_transport.payload(protocol, job.selected["id"], job.selected.get("effort"),
                                         INSTRUCTION, PROMPT)
        result = job.call.request(row["base"], protocol, body, authorize, seconds=job.remaining())
        with job.app.store.mutex:
            if job.test and row.get("billing"):
                with job.app.store.db as db:
                    provider_budget.settle(db, "probe:" + job.id, job.call.usage)
            job.check()
            if steps.profiles.contains_key(result):
                raise Stopped("protocol")
        if job.test:
            return proof(result, job.selected)
        job.models = choices(dict(id=k, efforts=v) for k, v in result.items())
        if not job.models:
            return "noCatalog"
        if row["model"] and row["model"] not in job.models:
            return "model"
        if row["effort"] and row["effort"] not in job.models[row["model"]]:
            return "effort"
        return "catalog"
    finally:
        with job.app.store.mutex:
            steps.calls.pop(job.id, None)


def _credential(steps, row):
    try:
        return steps.profiles.credential(row)
    except Block:
        raise Stopped("signin") from None


def preview(key):
    if key == "qwen":
        from .qwen import INSTRUCTIONS

        return INSTRUCTIONS + TEST
    if key == "codex":
        from .codex import INSTRUCTIONS

        return INSTRUCTIONS + "\n" + TEST
    return TEST


def recipient(job):
    if job.profile:
        return urlsplit(job.profile["base"]).netloc
    if job.binding:
        return job.binding["recipient"]
    return job.app.providers.adapters[job.key].identity.label


def run(job):
    if job.profile:
        return api(job)
    if job.key == "gigacode":
        return giga(job)
    if job.key == "claude":
        return job.app.providers.adapters[job.key].probe(job)
    return managed(job)
