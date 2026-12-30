"""Opt-in client of the running local service. Never open a profile database here."""

import argparse
import math
import os
import sys
import time
from pathlib import Path

from .terminal_help import COMMANDS, SHELLS, completion, help_text
from .terminal_output import ERRORS, human, line, machine, plain
from .terminal_protocol import (
    CURSOR,
    EXIT,
    ID,
    MAX_STDIN,
    PROJECT,
    REQUEST,
    VERSION,
    WRITES,
    Fault,
    decode,
    projected,
    require,
    valid,
)


def entry(argv):
    """Recognize only a command position, never a legacy key or --home value."""
    index = 0
    while index < len(argv):
        arg = argv[index]
        if arg == "--home":
            index += 2
        elif arg.startswith("--home="):
            index += 1
        elif arg == "providers":
            return "task", list(argv)
        elif arg in ("task", "tui"):
            return arg, [*argv[:index], *argv[index + 1 :]]
        else:
            break
    return None


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise Fault("input")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        require(
            getattr(namespace, self.dest) is None, "profile" if self.dest == "home" else "input"
        )
        setattr(namespace, self.dest, values)


def parse(group, args):
    p = Parser(prog="stolz", add_help=False, allow_abbrev=False)
    p.add_argument("--home", action=Once)
    p.add_argument("--lang", action=Once, choices=("ru", "en"))
    p.add_argument("--provider", action=Once, choices=("gigacode", "manual", "codex", "qwen"))
    for name in ("request-id", "node", "project", "after", "timeout"):
        p.add_argument("--" + name, action=Once)
    p.add_argument("--help", "-h", action="store_true")
    for name in ("json", "jsonl", "stdin", "waiting", "plain", "no-color"):
        p.add_argument("--" + name, action="store_true")
    p.add_argument("command", nargs="?")
    p.add_argument("key", nargs="?")
    a = p.parse_intermixed_args(args)
    op = a.command
    require(op is None or group == "task" and op in COMMANDS)
    require(a.home is None or a.home.strip(), "profile")
    if a.help or group == "task" and op is None and not a.json and not a.jsonl:
        a.help = True
        return a
    require(group == "tui" or op is not None)
    if op in WRITES:
        require(valid(REQUEST, a.request_id), "request_id")
        require(a.stdin, "stdin")
    else:
        require(a.request_id is None and not a.stdin)
    if op in ("show", "watch", "send", "answer"):
        require(valid(ID, a.key))
    elif op == "receipt":
        require(valid(REQUEST, a.key), "request_id")
    elif op == "completion":
        require(a.key in SHELLS)
    else:
        require(a.key is None)
    if a.node is not None:
        require(op in ("show", "watch", "send", "answer") and valid(ID, a.node))
    if a.project is not None or op == "new":
        require(op in ("list", "new") and valid(PROJECT, a.project))
    require(a.provider is None or op == "new")
    require(not a.waiting or op == "list")
    require(not a.json or op not in (None, "watch", "completion"))
    require(not a.jsonl or op == "watch")
    if a.after is not None:
        require(op == "watch" and valid(CURSOR, a.after), "cursor")
    if a.timeout is not None:
        require(op == "watch")
        try:
            a.timeout = float(a.timeout)
        except ValueError:
            raise Fault("input") from None
        require(math.isfinite(a.timeout) and 0 < a.timeout <= 86400)
    return a


def read_input(op):
    require(sys.stdin is not None and not sys.stdin.isatty(), "stdin")
    try:
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stream.read(MAX_STDIN + 1)
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        return decode(op, raw)
    except (OSError, EOFError, UnicodeError):
        raise Fault("stdin") from None


class Client:
    """Verify ownership before a request. Explicitly negotiate write capabilities."""

    def __init__(self, path, location):
        from .desktop_link import Local, Offline
        from .runner import Block

        try:
            home = Path(path) if path is not None else location()
        except (Block, OSError, KeyError):
            raise Fault("profile") from None
        try:
            if home.is_symlink() or home.is_junction():
                raise Fault("profile")
            self.service = Local(home.resolve(strict=True))
        except (OSError, Offline, RuntimeError, ValueError):
            raise Fault("unavailable") from None
        self.capabilities = self.call("hello")

    def reconnect(self):
        return Client(str(self.service.home), None)

    def call(self, op, **args):
        from http.client import HTTPException

        from .desktop_link import Offline, Refused

        writing = op in WRITES or op == "ui-submit"
        fallback = "unknown" if writing else "unavailable"
        try:
            result = self.service.call("terminal", v=VERSION, op=op, **args)
        except Refused:
            raise Fault("unknown" if writing else "incompatible") from None
        except (Offline, HTTPException, OSError, TypeError, ValueError, RecursionError):
            raise Fault(fallback) from None
        bad_reply = "unknown" if writing else "incompatible"
        require(
            isinstance(result, dict) and type(result.get("v")) is int and result["v"] == VERSION,
            bad_reply,
        )
        if set(result) == {"v", "error"}:
            code = result["error"]
            raise Fault(code if isinstance(code, str) and code in EXIT else bad_reply)
        require(set(result) == {"v", "data"} and isinstance(result["data"], dict), bad_reply)
        return result["data"]

    def listing(self, op, **options):
        items = []
        while True:
            page = self.call(op, **options)
            items.extend(page["items"])
            if not page["more"]:
                return {"items": items}
            require(page["items"], "incompatible")
            start = page.get("next", len(items))
            require(type(start) is int and options.get("offset", 0) < start < 2**31, "incompatible")
            options.update(offset=start, snapshot=page["snapshot"])


def watch(client, a):
    """Advance the local resume point only after flushing a complete event."""
    delay = 0.25
    deadline = time.monotonic() + a.timeout if a.timeout else None
    while True:
        page = client.call("watch", id=a.key, node=a.node or "", after=a.after)
        a.confirmed = a.after
        for item in page["items"]:
            event = projected("watch", item)
            require(event["id"] == a.key and (not a.node or event["node"] == a.node), "cursor")
            require(valid(CURSOR, event["cursor"]) and event["cursor"] != a.after, "cursor")
            if a.jsonl:
                line(machine(event))
            else:
                address = event["node"] or event["id"]
                line(plain(f"{address}  {event['type']}  {event['cursor']}"))
            a.confirmed = a.after = event["cursor"]
        if page["items"]:
            require(page["cursor"] == a.after, "cursor")
            deadline = time.monotonic() + a.timeout if a.timeout else None
            delay = 0.25
            continue
        require(
            valid(CURSOR, page["cursor"]) and (not a.after or page["cursor"] == a.after), "cursor"
        )
        a.confirmed = a.after = page["cursor"]
        if deadline:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "timeout")
            time.sleep(min(delay, remaining))
        else:
            time.sleep(delay)
        delay = min(delay * 1.5, 2.0)


def invoke(a, location, en):
    op = a.command
    value = read_input(op) if op in WRITES else None
    client = Client(a.home, location)
    if op in WRITES:
        require(client.capabilities.get("receipts") is True, "incompatible")
    else:
        require(op in client.capabilities.get("reads", []), "incompatible")
    if op == "providers":
        data = client.call(op)
    elif op == "projects":
        data = client.listing(op)
    elif op == "list":
        data = client.listing(op, project=a.project, waiting=a.waiting)
    elif op == "show":
        data = client.call(op, id=a.key, node=a.node or "")
    elif op == "watch":
        return watch(client, a)
    elif op == "receipt":
        data = client.call(op, request=a.key)
    elif op == "new":
        data = client.call(
            op, request=a.request_id, project=a.project, provider=a.provider, value=value
        )
    elif op in ("send", "answer"):
        data = client.call(op, request=a.request_id, id=a.key, node=a.node or "", value=value)
    else:
        raise Fault("incompatible")
    if op == "show":
        require(data.get("id") == a.key and data.get("node") == (a.node or ""), "incompatible")
    if op in WRITES or op == "receipt":
        require(
            data.get("accepted") is True
            and valid(ID, data.get("id"))
            and data.get("operation") in (WRITES if op == "receipt" else {op})
            and (data.get("node") == "" or valid(ID, data.get("node")))
            and (
                op not in ("send", "answer")
                or data["id"] == a.key
                and data["node"] == (a.node or "")
            ),
            "unknown",
        )
    data = projected(op, data)
    line(machine(data) if a.json else human(op, data, en))


def execute(group, args, location):
    en = os.getenv("STOLZ_LANG", os.getenv("LANG", "")).lower().startswith("en")
    # Keep parse errors in the explicitly selected language, too.
    if "--lang" in args:
        pos = args.index("--lang") + 1
        if pos < len(args):
            en = args[pos] == "en"
    elif "--lang=en" in args or "--lang=ru" in args:
        en = "--lang=en" in args
    use_json = "--json" in args or "--jsonl" in args
    a = None
    try:
        a = parse(group, args)
        if a.lang:
            en = a.lang == "en"
        if a.help:
            line(help_text(group, a.command, en))
            return 0
        if group == "tui":
            from .terminal_ui import run as interactive

            return interactive(a, location, en)
        if a.command == "completion":
            line(completion(a.key))
        else:
            invoke(a, location, en)
        return 0
    except Fault as problem:
        code = problem.code
    except KeyboardInterrupt:
        code = "interrupted"
    except BrokenPipeError:
        raise
    except Exception:  # noqa: BLE001 - command boundary, no raw exceptions in a data stream
        code = "internal"
    if use_json:
        context = None
        if a and a.jsonl:
            context = {
                "type": "error",
                "id": a.key,
                "node": a.node or "",
                "cursor": getattr(a, "confirmed", None),
            }
        line(machine(error=code, context=context))
    explanation = ERRORS[code][int(en)]
    if code == "interrupted" and a and a.command in WRITES:
        explanation = (
            "Interrupted. Check stolz task receipt R."
            if en
            else "Команда прервана. Проверьте квитанцию через stolz task receipt R."
        )
    line(explanation, error=True)
    return EXIT[code]


def run(group, args, location):
    try:
        return execute(group, args, location)
    except BrokenPipeError:
        # Prevent a second error when Python flushes an already closed pipeline.
        try:
            with open(os.devnull, "wb") as sink:
                os.dup2(sink.fileno(), sys.stdout.fileno())
        except (AttributeError, OSError, ValueError):
            pass
        return 0
