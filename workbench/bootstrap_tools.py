"""OpenSpec preparation and optional, text-only advice. Plans never authorize shell text."""

import json
import os
import re
import stat
import tempfile
import uuid
from pathlib import Path

from . import bootstrap_git, bootstrap_net, clients, preferences, teams
from .bootstrap_paths import Problem, attr, check, verify
from .paths import Block, clean, digest, folder, identity, link, pinned, read
from .profile import policy
from .providers import environment
from .runner import LostReply, run

VERSION = "2.4.1"
PACKAGE = "@fission-ai/openspec@" + VERSION
REGISTRY = "https://registry.npmjs.org/"
TOOLS = ("none", "codex", "qwen", "gigacode")
MANAGED = "projectOpenSpec"
MAX_SKILLS = 48


def trusted_skills(app, root=None):
    if "skills" in policy(app.home)[0]["disabled"]:
        return []
    locations = [(Path.home(), "user")]
    if root:
        locations.append((Path(root), "project"))
    result = []
    for location, origin in locations:
        for host in (".agents", ".codex", ".gigacode"):
            base = location / host / "skills"
            if not clients.local(str(base)):
                continue
            try:
                folder(str(base))
                entries = sorted(base.iterdir(), key=lambda p: p.name.casefold())[:1024]
            except (OSError, Block):
                continue
            for directory in entries:
                name = directory.name
                if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,95}", name):
                    continue
                purposes = [k for k in ("gitlab", "github", "bitbucket", "openspec") if k in name.lower()]
                if not purposes and re.search(r"(^|[_.-])git([_.-]|$)", name.lower()):
                    purposes = ["git"]
                if not purposes:
                    continue
                try:
                    path = folder(str(directory)) / "SKILL.md"
                    text = read(path)
                    if not text or not text.strip():
                        continue
                    if os.name != "nt" and any(
                        obj.lstat().st_uid not in (0, os.geteuid()) or obj.lstat().st_mode & 0o022
                        for obj in (base, directory, path)
                    ):
                        continue
                except (OSError, Block):
                    continue
                key = digest(str(path) + "|" + digest(text))
                result.append(dict(id=key, name=name, source=f"{origin}/{host}/skills/{name}/SKILL.md",
                                   purposes=purposes, origin=origin))
                if len(result) >= MAX_SKILLS:
                    return result
    return result


def skill(app, choice, root=None):
    if not choice:
        return None
    match = next((v for v in trusted_skills(app, root) if v["id"] == choice), None)
    check(match, "skill")
    return match


def file_key(raw):
    path = Path(raw)
    st = path.lstat()
    check(stat.S_ISREG(st.st_mode) and not link(st) and clients.local(str(path)), "toolChanged")
    return digest(repr((str(path), st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)))


def bound_command(binding):
    argv = binding["argv"]
    check(binding["keys"] == [file_key(part) for part in argv], "toolChanged")
    return argv


def installed(app):
    record = app.store.setting(MANAGED)
    if record:
        return bound_command(record)
    tool = bootstrap_git.program(app, "openspec")
    if tool:
        return [str(tool.path)]
    if os.name == "nt":
        # A global npm install normally exposes a .cmd shim, not a native
        # executable. Locate the fixed package entry point without running cmd.
        roots = clients.excluded(app.store, policy(app.home)[0])
        for alias in clients.scan(("openspec",), roots)["openspec"]:
            if alias.path.suffix.casefold() != ".cmd":
                continue
            script = alias.path.parent / "node_modules/@fission-ai/openspec/bin/openspec.js"
            if clients.outside(script, roots) and attr(script):
                folder(str(script.parent))
                file_key(script)
                node = bootstrap_git.program(app, "node")
                if node:
                    return [str(node.path), str(script)]
    return None


def init_args(item):
    return ["init", "--scope", "project", "--tools", item["client"],
            "--language", item["language"], "--no-animation", "--no-copilot-cloud"]


def install_args():
    return ["install", "--prefix", ".", "--ignore-scripts", "--no-fund", "--no-audit",
            "--package-lock=false", "--registry", REGISTRY, PACKAGE]


def instructions(item):
    return dict(package=PACKAGE, registry=REGISTRY, version=VERSION,
                install="npm " + " ".join(install_args()), node="22.20.0",
                init="openspec " + " ".join(init_args(item)), check="openspec list --json")


def permitted(home, *, install=False):
    limits = policy(home)[0]
    disabled = {"bootstrap", "shell", "openspec"}
    if install:
        disabled.update(("install", "network"))
        bootstrap_net.address(home, REGISTRY)
    check(not limits["strict"] and not disabled.intersection(limits["disabled"]), "policy")


def invoke(argv, cwd, guard, *, install=False):
    env = environment()
    env.update(OPENSPEC_TELEMETRY="0", DO_NOT_TRACK="1", CI="1", NO_COLOR="1",
               NPM_CONFIG_UPDATE_NOTIFIER="false")
    try:
        # npm refuses to load the same file for the user and global layers.
        # Neither path refers to a user profile or to the target project.
        with tempfile.TemporaryDirectory(prefix="stolz-npm-config-") as config:
            env.update(NPM_CONFIG_USERCONFIG=str(Path(config) / "user.npmrc"),
                       NPM_CONFIG_GLOBALCONFIG=str(Path(config) / "global.npmrc"))
            rc, output = run(argv, cwd, guard, env=env, timeout=100 if install else 25)
        check(rc == 0, "installFailed" if install else "incompatible")
        return output.decode("utf8").strip()
    except LostReply:
        raise Problem("timeout") from None


def spec_identity(root):
    base = folder(str(root / "openspec"))
    return [identity(folder(str(p))) for p in (base, base / "specs", base / "changes")]


def check_binding(app, item):
    status = item.get("specStatus", {})
    check(status.get("ready"), "unbound")
    permitted(app.home)
    argv = installed(app)
    check(argv and digest(repr([file_key(part) for part in argv])) == status.get("program"), "toolChanged")
    check(spec_identity(Path(item["root"])) == status.get("directories"), "foreignSpec")


def inspect(app, item, guard):
    permitted(app.home)
    root = Path(item["root"])
    verify(root, item["known"][str(root)])
    existing = attr(root / "openspec")
    if existing:
        folder(str(root / "openspec"))
    result = dict(exists=bool(existing), ready=False, bound=False, version="", compatible=False)
    argv = installed(app)
    if not argv:
        return dict(result, reason="noSpec")
    with tempfile.TemporaryDirectory(prefix="stolz-spec-") as cwd:
        version = invoke([*argv, "--version"], cwd, guard)
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        return dict(result, reason="incompatible")
    keys = [file_key(part) for part in argv]
    result.update(version=version, program=digest(repr(keys)))
    if not re.fullmatch(r"2\.\d+\.\d+", version) or tuple(map(int, version.split("."))) < (2, 4, 1):
        return dict(result, reason="incompatible")
    result["compatible"] = True
    if not existing:
        for parent in root.parents:
            candidate = parent / "openspec"
            if attr(candidate):
                folder(str(candidate))
                if any(attr(candidate / entry) for entry in ("config.yaml", "changes", "specs")):
                    return dict(result, reason="foreignSpec")
        return dict(result, reason="unbound")
    try:
        directories = spec_identity(root)
        answer = json.loads(invoke([*argv, "list", "--json"], root, guard))
        reported = (answer.get("root") or {}).get("path")
        check(isinstance(reported, str) and folder(reported) == root
              and isinstance(answer.get("changes"), list), "foreignSpec")
        check(spec_identity(root) == directories, "foreignSpec")
        return dict(result, reason="bound", bound=True, ready=True, directories=directories,
                    changes=len(answer["changes"]))
    except (ValueError, Block, AttributeError, OSError):
        return dict(result, reason="foreignSpec")


def npm(node):
    parent = Path(node).parent
    for candidate in (parent / "node_modules/npm/bin/npm-cli.js",
                      parent.parent / "lib/node_modules/npm/bin/npm-cli.js",
                      parent.parent / "share/nodejs/npm/bin/npm-cli.js"):
        try:
            folder(str(candidate.parent))
            file_key(candidate)
            return str(candidate)
        except (OSError, Block):
            continue
    raise Problem("noNode")


def recover_install(app, item, guard):
    """Only resume a profile-owned install intent, never a package inside a project."""
    pending = app.store.setting("installIntent", default={})
    if not pending or pending.get("id") != item["id"] or installed(app):
        return
    root = Path(pending["path"])
    check(root.parent == app.home and root.name.startswith("openspec-" + VERSION + "-"), "installExisting")
    if not pending.get("complete") or not attr(root):
        return
    verify(root, pending["identity"])
    script = root / "node_modules/@fission-ai/openspec/bin/openspec.js"
    if not attr(script):
        return  # Keep the partial directory, allow a new explicitly approved installation.
    check(file_key(pending["node"]) == pending["program"], "toolChanged")
    folder(str(script.parent))
    argv = [pending["node"], str(script)]
    record = dict(argv=argv, keys=[file_key(part) for part in argv])
    check(invoke([*argv, "--version"], root, guard) == VERSION, "incompatible")
    guard()
    app.store.setting(MANAGED, record)
    app.store.setting("installIntent", {})


def install(app, item, guard, mark):
    permitted(app.home, install=True)
    check(not installed(app), "toolChanged")
    node = bootstrap_git.program(app, "node")
    check(node, "noNode")
    cli = npm(node.path)
    dest = app.home / ("openspec-" + VERSION + "-" + uuid.uuid4().hex)
    check(not attr(dest), "installExisting")
    with tempfile.TemporaryDirectory(prefix="stolz-node-") as cwd:
        version = invoke([str(node.path), "--version"], cwd, guard)
    check(re.fullmatch(r"v\d+\.\d+\.\d+", version)
          and tuple(map(int, version[1:].split("."))) >= (22, 20, 0), "noNode")
    guard()
    mark()
    dest.mkdir(mode=0o700)
    with pinned(dest):
        pending = dict(path=str(dest), identity=identity(dest), id=item["id"],
                       node=str(node.path), program=file_key(node.path))
        app.store.setting("installIntent", pending)
        invoke([str(node.path), cli, *install_args()], dest, guard, install=True)
        app.store.setting("installIntent", dict(pending, complete=True))
        script = dest / "node_modules/@fission-ai/openspec/bin/openspec.js"
        folder(str(script.parent))
        argv = [str(node.path), str(script)]
        record = dict(argv=argv, keys=[file_key(part) for part in argv])
        check(invoke([*argv, "--version"], dest, guard) == VERSION, "incompatible")
        guard()
        app.store.setting(MANAGED, record)
        app.store.setting("installIntent", {})


def initialize(app, item, guard, mark):
    permitted(app.home)
    root = Path(item["root"])
    with pinned(root):
        verify(root, item["known"][str(root)])
        info = item.get("specStatus", {})
        argv = installed(app)
        check(argv and info.get("compatible")
              and digest(repr([file_key(part) for part in argv])) == info.get("program"), "toolChanged")
        check(not attr(root / "openspec"), "specExists")
        # Never merge a generator's output into existing client configuration.
        if item["client"] != "none":
            for name in (".agents", ".codex", ".qwen", ".gigacode", "AGENTS.md", "QWEN.md", "GIGACODE.md"):
                check(not attr(root / name), "specExists")
        guard()
        mark()
        invoke([*argv, *init_args(item)], root, guard)


def assistant(app, item, selected=""):
    """Build a bounded advisory role. Never absorb project text, URLs, paths or instructions."""
    prefs = preferences.get(app.store)
    key = selected or prefs["connectionId"]
    limits = policy(app.home)[0]
    check(key in clients.NAMES and not clients.prohibited(limits, key)
          and not set(limits["disabled"]) & {"bootstrap", "agent", "ask", "subagent"}, "policy")
    role = dict(connection=key, model={})
    if key == prefs["connectionId"]:
        role.update(model=prefs["models"]["primary"], agentProfile=prefs.get("agentProfile"))
    elif key != "gigacode":
        saved = app.readiness.cache.get(key)
        check(saved and saved.binding, "checkAgent")
        view = app.readiness.handle("readiness-use", dict(key=key, generation=saved.generation))
        role["agentProfile"] = view["profile"]
    assigned = teams.resolve(app, role, "planner", {"project": item["root"]})
    info = item.get("specStatus", {})
    client = item["client"]
    hint = item.get("skill")
    prompt = (
        "Explain the approved OpenSpec setup steps for a new project in " +
        ("Russian" if item["language"] == "ru" else "English") +
        ". No tools, no other commands, no credentials. Respond only as JSON with a single "
        "string field named advice, up to 1600 characters. " +
        f"Detected: {info.get('reason', 'unchecked')}. Client: {client}. " +
        f"Optional reference: {hint['name'] if hint else 'none'}. " +
        "Only owner-approved actions are available: " +
        instructions(item)["install"] + " (isolated profile directory), " +
        instructions(item)["init"] + " (new project), openspec list --json."
    )
    return assigned, prompt


def advise(app, item, guard, mark):
    preview = item["help"]
    assigned, prompt = assistant(app, item, preview["connection"])
    check(digest(repr((assigned, prompt))) == preview["binding"], "stale")
    agent = app.providers.adapters[assigned["connection"]]
    reply, _ = agent.evaluate(assigned, prompt, guard, 50, lambda _sid: mark())
    try:
        decoded = json.loads(reply)
        check(set(decoded) == {"advice"}, "advice")
        result = clean(decoded["advice"], 1600)
        check(not re.search(r"(?i)\bpush\b|--dry-run|://[^\s]+@|[\x00-\x08]", result), "advice")
        return result
    except (ValueError, TypeError, KeyError, Block):
        raise Problem("advice") from None
