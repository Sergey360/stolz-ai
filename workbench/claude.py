"""Claude Code is a one-shot text participant, never a project/author adapter.

The ordinary CLI is only a discovery candidate. A pinned, owner-managed
isolation boundary attests to the exact guest before we start even --help.
Its run command must enforce the attested identity again at exec, not merely
forward arguments to the host's default CLI.
"""

import json
import os
import re
import tempfile
import time
import uuid
from pathlib import Path

from . import agent_protocol as protocol
from . import clients, provider_budget, providers, runner
from .paths import Block, clean, digest
from .profile import pinned_command, policy

MODE = "claude-text-v1"
ROLES = ("documentation", "reviewer")
BOUNDARY = "Для Claude Code нужен доверенный изолированный запуск без доступа к проектам и инструментам."
UNVERIFIED = "Проверьте Claude Code с выбранной ролью и моделью в настройках подключений."
CONTROLS = ("ephemeral", "noFiles", "noHooks", "noPlugins", "noTools", "noMcp", "noDelegates", "fixedEgress")
FLAGS = ["--bare", "--restricted", "--print", "--output-format", "json", "--tools", "",
         "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--disallowedTools", "mcp__*",
         "--no-session-persistence", "--disable-slash-commands", "--permission-mode", "dontAsk"]
IDENTITY = providers.Connection("claude", "Claude Code CLI", "agent", "claude-cli",
                                "claude:isolated", "claude:isolated")


def decode(data):
    try:
        if len(data) > 256000:
            raise ValueError
        record = json.loads(data.decode("utf-8"), object_pairs_hook=protocol.unique)
        if isinstance(record, dict):
            return record
    except (ValueError, RecursionError):
        pass
    raise Block(protocol.PROTOCOL)


def result(data, sid, model):
    row = decode(data)
    if row.get("permission_denials") != [] or any(
        row.get(k) for k in ("tool_calls", "tools", "subagents", "errors", "structured_output")
    ):
        raise Block(protocol.TOOL)
    if (row.get("type") != "result" or row.get("subtype") != "success"
            or row.get("is_error") is not False or row.get("session_id") != sid
            or type(row.get("num_turns")) is not int or row["num_turns"] != 1
            or row.get("stop_reason", "end_turn") != "end_turn"
            or not isinstance(row.get("result"), str) or not row["result"].strip()):
        raise Block(protocol.PROTOCOL)
    usage = row.get("modelUsage")
    if not isinstance(usage, dict) or list(usage) != [model] or not isinstance(usage[model], dict):
        raise Block(protocol.CHOICE)
    return clean(row["result"], 32000), {"id": model}


def execute(argv, deadline, check, prompt=b""):
    with tempfile.TemporaryDirectory(prefix="stolz-isolated-") as cwd:
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        env.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
                                  "TMPDIR", "CLAUDE_CONFIG_DIR"), cwd))
        env.update(CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
        if time.monotonic() >= deadline:
            raise runner.Retry("Истекло время проверки Claude Code.")
        status, reply = runner.run(argv, Path(cwd), check, data=prompt, timeout=deadline - time.monotonic(), env=env)
        if status == 77:  # boundary: explicit signal only, no automatic browser login
            raise runner.Login("Войдите в Claude Code в изолированном окружении.")
        if status != 0:
            raise Block(protocol.INCOMPATIBLE)
        return reply


class Claude:
    identity = IDENTITY

    def __init__(self, app):
        self.app = app
        self.auth = providers.SignIn(app.store, IDENTITY)
        self.confirmed = {}

    def settings(self):
        p, version = policy(self.app.home)
        cfg = p.get("isolatedClaude")
        if (not isinstance(cfg, dict) or clients.prohibited(p, "claude")
                or set(p["disabled"]) & {"discovery", "models", "diagnostics", "subagent"}
                or set(cfg) - {"argv", "sha256", "clientSha256", "account", "model", "version",
                               "recipient", "isolation", "billing"}
                or cfg.get("isolation") != MODE
                or not all(isinstance(cfg.get(k), str) and re.fullmatch(r"[a-f0-9]{64}", cfg[k])
                           for k in ("clientSha256", "account", "sha256"))
                or not isinstance(cfg.get("model"), str)
                or not protocol.MODEL.fullmatch(cfg["model"]) or len(cfg["model"]) > 192
                or not re.fullmatch(r"\d+\.\d+\.\d+", str(cfg.get("version")))
                or not isinstance(cfg.get("recipient"), str)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.:-]{1,252}", cfg["recipient"])):
            raise Block(BOUNDARY)
        argv = cfg.get("argv")
        if (not isinstance(argv, list) or len(argv) != 1 or not clients.local(argv[0])
                or Path(argv[0]).name.lower() in clients.names("claude")
                or os.name == "nt" and Path(argv[0]).suffix.lower() != ".exe"):
            raise Block(BOUNDARY)
        path = Path(argv[0])
        try:
            if path.resolve(strict=True) != path or not clients.outside(path, clients.excluded(self.app.store, p)):
                raise Block(BOUNDARY)
            pinned_command(cfg)
        except (OSError, RuntimeError):
            raise Block(protocol.CHANGED) from None
        binding = dict(connection="claude", program=digest(MODE + version), account=cfg["account"],
                       recipient=cfg["recipient"], version=cfg["version"])
        return cfg, binding

    def command(self):
        return self.settings()[0]["argv"]

    def pool(self, cfg):
        return provider_budget.config(cfg.get("billing"), self.app.api_steps.profiles.read().values())

    def inspect(self, check, deadline):
        cfg, binding = self.settings()
        contract = dict(isolation=MODE, clientSha256=cfg["clientSha256"], account=cfg["account"],
                        recipient=cfg["recipient"], version=cfg["version"], controls=sorted(CONTROLS))
        record = decode(execute([*cfg["argv"], "--stolz-isolation"], deadline, check))
        if record != contract:
            raise Block(protocol.INCOMPATIBLE)
        # Each invocation requests this same isolated image/account. The launcher
        # refuses an identity mismatch before reading stdin.
        target = [*cfg["argv"], "--stolz-claude", cfg["clientSha256"], cfg["account"], cfg["recipient"]]
        version = execute([*target, "--version"], deadline, check).strip()
        if version != (cfg["version"] + " (Claude Code)").encode():
            raise Block(protocol.INCOMPATIBLE)
        help_text = execute([*target, "--help"], deadline, check).decode("utf-8", "replace")
        for opt in [*FLAGS, "--session-id", "--model"]:
            if opt.startswith("--") and not re.search(r"(?<!\S)" + re.escape(opt) + r"(?=[,\s]|$)", help_text):
                raise Block(protocol.INCOMPATIBLE)
        if self.settings()[1] != binding:
            raise Block(protocol.CHANGED)
        return cfg, binding, target

    def offer(self):
        from .readiness import TTL

        if not self.confirmed:
            return None
        try:
            cfg, binding = self.settings()
            roles = [role for role, (known, stamp) in self.confirmed.items()
                     if known == binding and 0 <= time.monotonic() - stamp < TTL]
            if roles:
                return dict(roles=roles, profile=binding, model={"id": cfg["model"]}, label=IDENTITY.label)
        except Block:
            pass
        return None

    def resolve(self, value, role, paths, p):
        if role not in ROLES:
            raise Block("Claude Code доступен для разового разбора текста и рецензии.")
        for path in paths.values():
            if ("agentAllowed" in p or "allowedRoots" in p) and (
                    "claude" not in p.get("agentAllowed", {}).get(str(Path(path).resolve()), [])):
                raise Block("Подключение не разрешено для этого проекта")
        option = self.offer()
        if (not option or role not in option["roles"] or value.get("agentProfile") != option["profile"]
                or value.get("model") != option["model"]):
            raise Block(UNVERIFIED)
        cfg, binding = self.settings()
        assignment = dict(model=option["model"], agentProfile=binding, recipient=binding["recipient"],
                          label=IDENTITY.label, quota=IDENTITY.quota, verifiedRole=role)
        if pool := self.pool(cfg):
            assignment["billing"] = pool
        return assignment

    def send(self, a, prompt, check, deadline, claim, *, trial=False):
        cfg, binding, target = self.inspect(check, deadline)
        if binding != a.get("agentProfile") or a.get("model") != {"id": cfg["model"]}:
            raise Block(protocol.CHANGED)
        if not trial:
            option = self.offer()
            if not option or a.get("verifiedRole") not in option["roles"]:
                raise Block(UNVERIFIED)
        sid = str(uuid.uuid4())
        if self.app.api_steps.profiles.contains_key(prompt):
            raise Block("Уберите ключ из передаваемых материалов.")
        check()
        claim(sid)
        raw = execute([*target, *FLAGS, "--session-id", sid, "--model", cfg["model"]],
                      deadline, check, prompt.encode("utf-8"))
        check()
        if self.settings()[1] != binding:
            raise Block(protocol.CHANGED)
        return result(raw, sid, cfg["model"])

    def probe(self, job):
        from . import probes

        if not job.test:
            cfg, job.binding, _ = self.inspect(job.check, job.deadline)
            job.models = probes.choices([dict(id=cfg["model"], efforts=[])])
            return "catalog"
        a = dict(agentProfile=job.binding, model=job.selected)
        token = "probe:" + job.id

        def claim(_):
            with self.app.store.mutex:
                job.check(True)
                provider_budget.claim(self.app.store, self.pool(self.settings()[0]), token, job.claim)

        reply, _ = self.send(a, probes.TEST, job.check, job.deadline, claim, trial=True)
        with self.app.store.mutex, self.app.store.db as db:
            provider_budget.settle(db, token)
        if decode(reply.encode()) != {"status": "STOLZ_OK"}:
            raise Block(protocol.PROTOCOL)
        return "answered"

    def record(self, job, code):
        if code == "answered" and job.test:
            self.confirmed[job.role] = (job.binding, time.monotonic())
        elif code != "catalog":
            self.confirmed.clear()
