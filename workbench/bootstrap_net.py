"""Small, explicit HTTPS surface for project import and configured repository services."""

import contextlib
import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import unquote, urljoin, urlsplit

from . import bootstrap_archive
from .bootstrap_paths import Problem, check, leaf, location
from .paths import Block, clean, digest, folder, identity, read
from .profile import policy, unique_entries

SITES = {"github.com": "github", "gitlab.com": "gitlab", "bitbucket.org": "bitbucket"}
SLUG = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,119}")
DOMAIN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,252}")
KINDS = ("gitlab", "github", "bitbucket", "git")
DNS = threading.BoundedSemaphore(3)


def settings(home):
    try:
        raw = read(home / "project-setup.json")
        data = {} if raw is None else json.loads(raw, object_pairs_hook=unique_entries)
        check(isinstance(data, dict) and not set(data) - {"hosts", "services", "parent", "helper"}, "config")
        for host, kind in data.get("hosts", {}).items():
            check(DOMAIN.fullmatch(host) and host == host.lower() and kind in (*KINDS, "https"), "config")
        if "parent" in data:
            location(data["parent"])
        check(data.get("helper") in (None, "manager", "osxkeychain", "libsecret", "none"), "config")
        for key, row in data.get("services", {}).items():
            check(SLUG.fullmatch(key) and set(row) == {"host", "account", "variable"}
                  and SLUG.fullmatch(row["account"])
                  and SITES.get(row["host"], data.get("hosts", {}).get(row["host"])) == "gitlab"
                  and re.fullmatch("STOLZ_API_KEY_[A-Z0-9_]{1,64}", row["variable"]), "config")
        return data, digest(raw or "")
    except (OSError, ValueError, Block, AttributeError, KeyError, TypeError):
        raise Problem("config") from None


def authorize(home, host, port):
    config, _ = settings(home)
    p = policy(home)[0]
    check(not p["strict"] and not set(p["disabled"]) & {"bootstrap", "network"}, "policy")
    check(DOMAIN.fullmatch(host) and ".." not in host, "address")
    sites = config.get("hosts")
    check(sites is None and port in (443, 22) or sites is not None and host in sites, "networkPolicy")
    return host in (sites or {})


def address(home, raw, *, ssh=False):
    try:
        check(isinstance(raw, str) and raw.isascii() and raw.isprintable()
              and not re.search(r'[\s\\<>"#]', raw) and 0 < len(raw) <= 4096, "address")
        parts = urlsplit(raw)
        host = parts.hostname or ""
        prefix = "git@" if ssh else ""
        port = parts.port if parts.port is not None else (22 if ssh else 443)
        check(parts.scheme == ("ssh" if ssh else "https") and parts.netloc.lower() ==
              prefix + host + (":" + str(parts.port) if parts.port is not None else "")
              and port > 0 and not parts.fragment, "address")
        check(not re.search(r"%(?![0-9a-fA-F]{2})", raw)
              and not re.search(r"[\x00-\x1f\\]", unquote(parts.path + parts.query))
              and not set(unquote(parts.path).split("/")) & {".", ".."}, "address")
        authorize(home, host, port)
        return parts
    except (ValueError, UnicodeError):
        raise Problem("address") from None


def parse(home, value, *, local_git=False, origin=False):
    check(isinstance(value, str) and len(value) <= 4096, "address")
    value = value.strip()
    if not value:
        check(not origin, "address")
        return dict(kind="empty"), None
    scp = re.fullmatch(r"git@([a-zA-Z0-9.-]+):([^?#]+)", value)
    if scp:
        value = f"ssh://git@{scp[1]}/{scp[2]}"
    network = "://" in value
    ssh = value.startswith("ssh://")
    if network:
        parts = address(home, value, ssh=ssh)
        name = unquote(parts.path).rstrip("/").rsplit("/", 1)[-1]
    else:
        path = location(value)
        folder(str(path.parent))
        name = path.name
    if name.lower().endswith((".zip", ".tar.gz", ".tgz")) and not origin and not local_git:
        proposed = re.sub(r"(?i)\.(?:tar\.gz|tgz|zip)$", "", name)
        if network:
            check(not ssh, "address")
            # A signed URL never enters a task, a draft, or a persisted plan.
            return dict(kind="archive", host=parts.netloc, name=leaf(proposed), web=True), value
        try:
            stamp = bootstrap_archive.local_file(value)
        except OSError:
            raise Problem("access") from None
        check(not path.is_relative_to(home), "location")
        return dict(kind="archive", path=str(path), name=leaf(proposed), stamp=stamp), None
    if not network:
        check(local_git or origin, "address")
        path = folder(str(path))
        check(not path.is_relative_to(home) and not home.is_relative_to(path), "location")
        return dict(kind="git", path=str(path), name=leaf(name.removesuffix(".git")),
                    stamp=identity(path), service="local"), None
    service = SITES.get(parts.hostname, settings(home)[0].get("hosts", {}).get(parts.hostname, "git"))
    segments = parts.path.rstrip("/").lstrip("/").split("/")
    check(not parts.query and "?" not in value and len(segments) >= 2 and
          all(SLUG.fullmatch(x) and ".." not in x for x in segments)
          and not set(segments[1:-1]) & {"-", "blob", "tree", "src", "browse", "raw", "releases"},
          "cloneAddress")
    if service in ("github", "bitbucket") and parts.hostname in SITES:
        check(len(segments) == 2, "cloneAddress")
    if not name.endswith(".git"):
        check(service in ("github", "gitlab", "bitbucket") and len(segments) == 2, "cloneAddress")
        value = value.rstrip("/") + ".git"
    try:
        clean(value)
    except Block:
        raise Problem("address") from None
    return dict(kind="git", name=leaf(name.removesuffix(".git")), url=value.rstrip("/"),
                host=parts.hostname, service=service, ssh=ssh), None


def suggest(home, text):
    check(isinstance(text, str) and len(text) <= 12000, "address")
    links = re.findall(r"(?:[a-zA-Z]+://|git@)[^\s<>“”«»]+", text)
    check(len(links) <= 1, "address")
    src = links[0].rstrip(".,;!)]") if links else ""
    hint, _ = parse(home, src)
    return dict(kind=hint["kind"], name=hint.get("name", ""), source=src)


def resolve(home, parts):
    host = parts.hostname
    port = parts.port or (22 if parts.scheme == "ssh" else 443)
    trusted = authorize(home, host, port)
    check(DNS.acquire(blocking=False), "network")
    complete, found = threading.Event(), []

    def lookup():
        try:
            found.extend(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError:
            pass
        finally:
            DNS.release()
            complete.set()

    threading.Thread(target=lookup, daemon=True).start()
    check(complete.wait(6) and found, "network")
    chosen = []
    for entry in found:
        ip = ipaddress.ip_address(entry[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        check(not (ip.is_link_local or ip.is_loopback or ip.is_multicast or ip.is_unspecified)
              and (ip.is_global or trusted), "networkPolicy")
        chosen.append(ip)
    return str(next((v for v in chosen if v.version == 4), chosen[0]))


def refusal(status):
    return {401: "signin", 403: "denied", 404: "notVisible", 409: "conflict",
            429: "quota"}.get(status, "network" if status >= 500 else "rejected")


def git_error(raw):
    message = raw.decode("utf-8", "replace").casefold()
    # Ignore digits inside a repository or host name when diagnosing access.
    message = re.sub(r"(?:https?://|ssh://|git@)\S+", " ", message)
    code = re.search(r"(?m)(?:^|error:\s*|http(?:/\S+)?\s+|status(?: code)?[: ]+)(401|403|404|429)\b", message)
    if code:
        return refusal(int(code[1]))
    for code, patterns in (
        ("quota", ("too many requests", "rate limit")),
        ("certificate", ("certificate", "ssl_error", "host key verification", "fingerprint")),
        ("signin", ("authentication failed", "terminal prompts disabled", "could not read username",
                    "permission denied (publickey", "invalid username")),
        ("denied", ("access forbidden", "explicitly denied", "not permitted to read")),
        ("notVisible", ("not found", "does not exist", "could not read from remote")),
        ("network", ("could not resolve", "refused", "failed to connect", "timed out",
                     "unreachable", "proxy", "unable to access", "reset by peer")),
    ):
        if any(s in message for s in patterns):
            return code
    return "gitRejected"


@contextlib.contextmanager
def exchange(home, raw, guard, *, method="GET", headers=None, body=None, seconds=30):
    parts = address(home, raw)
    ip = resolve(home, parts)
    port = parts.port or 443
    # Keep certificate verification, TLS server name and Host bound to the URL.
    conn = http.client.HTTPSConnection(parts.hostname, port, timeout=10,
                                       context=ssl.create_default_context())
    conn._create_connection = lambda _addr, *a, **k: socket.create_connection((ip, port), *a, **k)
    try:
        guard()
        conn.connect()
        sock = conn.sock
        sock.settimeout(12)

        def stop():
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

        timer = threading.Timer(seconds, stop)
        timer.daemon = True
        timer.start()
        try:
            guard()
            conn.request(method, parts.path + ("?" + parts.query if parts.query else ""),
                         body=body, headers=headers or {})
            with conn.getresponse() as response:
                yield response
        finally:
            timer.cancel()
    except ssl.SSLError:
        raise Problem("certificate") from None
    except (OSError, http.client.HTTPException, UnicodeError):
        raise Problem("network") from None
    finally:
        conn.close()


def download(home, value, target, guard, name=""):
    check(value, "expiredLink")
    start = address(home, value)
    until = time.monotonic() + 90
    for _ in range(4):
        check(time.monotonic() < until, "timeout")
        with exchange(home, value, guard, seconds=min(45, until - time.monotonic())) as response:
            if response.status in (301, 302, 303, 307, 308):
                redirect = response.getheader("Location")
                check(redirect, "redirect")
                value = urljoin(value, redirect)
                next_url = address(home, value)
                check(next_url.netloc.lower() == start.netloc.lower(), "redirect")
                continue
            check(response.status == 200, refusal(response.status))
            length = response.getheader("Content-Length")
            check(response.getheader("Content-Encoding", "identity") == "identity"
                  and (length is None or length.isdigit() and len(length) <= 10
                       and int(length) <= bootstrap_archive.PACKED), "size")
            return bootstrap_archive.unpack(response, target, guard, name)
    raise Problem("redirect")
