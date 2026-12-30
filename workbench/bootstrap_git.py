"""Git project setup. All operations use fixed argument vectors, never a trial write."""

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote

from . import api_profiles, bootstrap_net as net, clients, providers
from .bootstrap_archive import Tree
from .bootstrap_paths import Problem, attr, check, verify
from .paths import folder, identity, link
from .profile import policy, unique_entries
from .runner import LostReply, run

# Pipe bounded stderr into the existing group-supervised reader. The wrapper is
# constant and receives argv as data. It does not import from the working tree.
RELAY = (
    "import sys,subprocess;sys.exit(subprocess.call(sys.argv[1:],"
    "stdin=subprocess.DEVNULL,stderr=subprocess.STDOUT))"
)


def program(app, key):
    candidates = clients.scan((key,), clients.excluded(app.store, policy(app.home)[0]))[key]
    if os.name == "nt":
        candidates = [p for p in candidates if p.path.suffix.casefold() == ".exe"]
    if not candidates:
        return None
    return candidates[0]


def git_env():
    env = {k: v for k, v in providers.environment().items()
           if not k.upper().endswith("_PROXY") and not k.upper().startswith("LC_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1",
               GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_LFS_SKIP_SMUDGE="1",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_OPTIONAL_LOCKS="0",
               GIT_PROTOCOL_FROM_USER="0", LC_ALL="C", LANG="C")
    return env


def git(app, item, cwd, args, guard, *, source=None, optional=False, seconds=45):
    # No caller supplies a verb, option or config name from a file, model or skill.
    check(args[0] in ("clone", "init", "remote", "rev-parse", "ls-remote", "ls-tree", "checkout"), "policy")
    tool = program(app, "git")
    check(tool, "noGit")
    check(tool.fingerprint == item["gitProgram"], "toolChanged")
    p, _ = policy(app.home)
    check(not (set(p["disabled"]) & {"git", "shell", "bootstrap"} or p["strict"]), "policy")
    env = git_env()
    args0 = [str(tool.path), "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "-c", "core.hooksPath=" + os.devnull, "-c", "core.protectHFS=true",
             "-c", "core.protectNTFS=true", "-c", "init.defaultBranch=main",
             "-c", "submodule.recurse=false", "-c", "maintenance.auto=false",
             "-c", "gc.auto=0", "-c", "protocol.allow=never", "-c", "http.followRedirects=false",
             "-c", "transfer.fsckObjects=true", "-c", "credential.helper="]
    if source and source.get("url"):
        ssh = source["ssh"]
        parts = net.address(app.home, source["url"], ssh=ssh)
        ip = net.resolve(app.home, parts)
        if ssh:
            # No user-controlled options, client config, interactive prompt, or new host keys.
            args0 += ["-c", "protocol.ssh.allow=always"]
            env.update(GIT_SSH_VARIANT="ssh", GIT_SSH_COMMAND=(
                "ssh -F none -oBatchMode=yes -oStrictHostKeyChecking=yes -oConnectTimeout=10 "
                "-oUpdateHostKeys=no -oClearAllForwardings=yes -oHostKeyAlias=" + parts.hostname +
                " -oHostName=" + ip
            ))
            if "SSH_AUTH_SOCK" in os.environ:
                env["SSH_AUTH_SOCK"] = os.environ["SSH_AUTH_SOCK"]
        else:
            helper = net.settings(app.home)[0].get("helper", (
                "manager" if os.name == "nt" else "osxkeychain" if sys.platform == "darwin" else "none"
            ))
            pin = f"[{ip}]" if ":" in ip else ip
            args0 += ["-c", "protocol.https.allow=always", "-c", "http.sslVerify=true",
                      "-c", f"http.curloptResolve={parts.hostname}:{parts.port or 443}:{pin}"]
            if helper != "none":
                args0 += ["-c", "credential.helper=" + helper]
    elif source:
        verify(Path(source["path"]), source["stamp"])
        args0 += ["-c", "protocol.file.allow=always"]
    try:
        rc, output = run([sys.executable, "-IS", "-c", RELAY, *args0, *args],
                         cwd, guard, timeout=seconds, env=env)
    except LostReply:
        raise Problem("timeout") from None
    if rc and optional and rc == 1:
        return None
    if rc:
        raise Problem(net.git_error(output))
    return output


def address(source):
    return source.get("url") or source["path"]


def inspect_remote(app, item, guard):
    src = item["origin"]
    with tempfile.TemporaryDirectory(prefix="stolz-refs-") as cwd:
        answer = git(app, item, cwd, ["ls-remote", "--refs", "--", address(src)], guard, source=src)
    return dict(read="yes", history=bool(answer.strip()), branch="unknown", create="unknown")


def clone(app, item, dest, guard):
    source = item["source"]
    git(app, item, dest.parent, [
        "clone", "--no-checkout", "--no-local", "--no-hardlinks", "--no-recurse-submodules",
        "--quiet", "--template=", "--origin", "origin", "--", address(source), str(dest),
    ], guard, source=source, seconds=120)
    guard()
    # ls-tree inspects the received commit before any source path is checked out.
    head = git(app, item, dest, ["rev-parse", "--verify", "--quiet", "HEAD"], guard, optional=True)
    if not head:
        branches = dest / ".git" / "packed-refs"
        check(not branches.is_file() or not any(
            b"refs/remotes/" in line for line in branches.read_bytes().splitlines()
        ), "noHead")
        return dict(files=0, bytes=0, history=False, read="yes", branch="unknown")
    output = git(app, item, dest, ["ls-tree", "-r", "-z", "-l", "HEAD"], guard)
    index = Tree()
    for entry in output.split(b"\0"):
        if not entry:
            continue
        meta, sep, name = entry.partition(b"\t")
        info = meta.split()
        check(sep and len(info) == 4 and info[0] in (b"100644", b"100755")
              and info[1] == b"blob" and info[3].isdigit(), "unsafeTree")
        index.add(name.decode("utf8"), int(info[3]), False, None)
    if index.items:
        git(app, item, dest, ["checkout", "--quiet", "--no-recurse-submodules", "HEAD", "--", "."], guard)
    pointers = 0
    for name, size, _, _ in index.items:
        if 110 <= size <= 1024:
            guard()
            with dest.joinpath(*name).open("rb") as entry:
                if entry.read(100).startswith(b"version https://git-lfs.github.com/spec/v1"):
                    pointers += 1
    return dict(files=len(index.items), bytes=index.total, history=True, read="yes",
                branch="unknown", pointers=pointers)


def init(app, item, root, guard):
    check(not attr(root / ".git"), "occupied")
    git(app, item, root, ["init", "--quiet", "--template=", "--", "."], guard)
    return identity(folder(str(root / ".git")))


def attached(root, item):
    """Read only the literal local entry after a crash. Never execute config helpers."""
    import configparser

    verify(root / ".git", item["gitId"])
    value = root / ".git" / "config"
    check(value.stat().st_size <= 8192 and not link(value.lstat()) and value.stat().st_nlink == 1, "conflict")
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(value.read_text(encoding="utf-8"))
    except configparser.Error:
        raise Problem("conflict") from None
    if not parser.has_section('remote "origin"'):
        return False
    current = parser.get('remote "origin"', "url", fallback="")
    if current.startswith('"') and current.endswith('"'):
        current = current[1:-1]
    # Git escapes backslashes even when an unquoted local path has no spaces.
    current = current.replace("\\\\", "\\")
    check(current == address(item["origin"]) and parser.sections() == ["core", 'remote "origin"'], "conflict")
    return True


def attach(app, item, root, guard):
    verify(root / ".git", item["gitId"])
    # The only local configuration permitted here is still the freshly initialised one.
    config = root / ".git" / "config"
    check(config.is_file() and not link(config.lstat()) and config.stat().st_nlink == 1
          and config.stat().st_size <= 4096, "redirected")
    raw = config.read_bytes().lower()
    check(re.findall(rb"(?m)^\s*\[([^\]]+)\]", raw) == [b"core"]
          and not any(k in raw for k in (b"hookspath", b"fsmonitor", b"worktree", b"include")), "conflict")
    git(app, item, root, ["remote", "add", "origin", address(item["origin"])], guard)


def service_plan(home, data):
    key, space, slug = data.get("service"), data.get("space"), data.get("slug")
    visibility = data.get("visibility", "private")
    accounts = net.settings(home)[0].get("services", {})
    check(isinstance(key, str) and key in accounts and visibility in ("private", "public")
          and isinstance(slug, str) and net.SLUG.fullmatch(slug) and not slug.endswith(".git")
          and isinstance(space, str) and len(space) <= 480
          and all(net.SLUG.fullmatch(s) for s in space.split("/")), "namespace")
    target = accounts[key]
    host = target["host"]
    value = f"https://{host}/{space}/{slug}.git"
    source, _ = net.parse(home, value, origin=True)
    return dict(service=key, account=target["account"], space=space, slug=slug,
                visibility=visibility, url=source["url"], host=host)


def gitlab(app, setup, endpoint, guard, *, data=None, mark=None):
    account = net.settings(app.home)[0].get("services", {}).get(setup["service"])
    check(account and account["host"] == setup["host"] and account["account"] == setup["account"], "config")
    token = app.api_steps.profiles.variables.get(account["variable"])
    check(api_profiles.valid_key(token), "signin")
    headers = {"Accept": "application/json", "PRIVATE-TOKEN": token}
    body = None
    if data:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    url = f'https://{account["host"]}/api/v4/{endpoint}'
    if mark:
        mark()
    with net.exchange(app.home, url, guard, method="POST" if body else "GET",
                      headers=headers, body=body) as response:
        check(response.status == (201 if body else 200), net.refusal(response.status))
        raw = response.read(524289)
        check(len(raw) <= 524288 and token.encode() not in raw, "service")
        row = json.loads(raw, object_pairs_hook=unique_entries)
        check(isinstance(row, dict), "service")
        return row


def verify_service(app, setup, guard):
    user = gitlab(app, setup, "user", guard)
    check(user.get("username") == setup["account"] and type(user.get("id")) is int, "account")
    ns = gitlab(app, setup, "namespaces/" + quote(setup["space"], safe=""), guard)
    check(ns.get("full_path") == setup["space"] and type(ns.get("id")) is int, "namespace")
    return dict(user=user["id"], namespace=ns["id"], create="unknown", branch="unknown")


def find_remote(app, item, guard):
    setup = item["service"]
    check(verify_service(app, setup, guard) == item["authority"], "account")
    label = setup["space"] + "/" + setup["slug"]
    reply = gitlab(app, setup, "projects/" + quote(label, safe=""), guard)
    check(reply.get("path_with_namespace") == label and type(reply.get("id")) is int
          and reply.get("http_url_to_repo") == setup["url"]
          and reply.get("visibility") == setup["visibility"], "unconfirmed")
    return reply["id"]


def create_remote(app, item, guard, mark):
    setup = item["service"]
    current = verify_service(app, setup, guard)
    check(current == item["authority"], "account")
    reply = gitlab(app, setup, "projects", guard, mark=mark, data=dict(
        name=setup["slug"], path=setup["slug"], namespace_id=current["namespace"],
        visibility=setup["visibility"], initialize_with_readme=False,
    ))
    check(reply.get("path_with_namespace") == setup["space"] + "/" + setup["slug"]
          and reply.get("visibility") == setup["visibility"]
          and reply.get("http_url_to_repo") == setup["url"]
          and type(reply.get("id")) is int, "unconfirmed")
    return reply["id"]
