"""Stolz AI task control and bounded command execution."""

import os
import time

from gigacode2api.runner import (
    Block,
    Child,
    Retry,
)
from gigacode2api.runner import (
    executable as executable,
)
from gigacode2api.runner import (
    leases as leases,
)


class Stop(Exception):
    """The owner no longer permits work for this generation."""


class LostReply(Retry):
    """The transport stopped waiting. This is not a negative acknowledgement."""


class QuotaRejected(Block):
    """Typed provider refusal before an accepted managed request. Never inferred from prose."""

    CODES = ("quota_exceeded", "insufficient_quota", "usage_limit_reached")

    def __init__(self):
        super().__init__("Исполнитель отклонил запрос из-за лимита.")


class Login(Block):
    """Only explicit sign-in signals, never a generic timeout."""


def child_environment(env=None):
    """Also protect checks called from an embedded Engine, without the CLI entry point."""
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if not k.upper().startswith("STOLZ_API_KEY_")}


def run(argv, cwd, check=lambda: None, *, data=b"", timeout=60, env=None):
    until = time.monotonic() + timeout
    check()
    with Child(argv, cwd, child_environment(env)) as child:
        child.send(data, end=True)
        out = bytearray()
        while True:
            try:
                line = child.read(until, check)
            except Retry as exc:
                raise LostReply("Истекло время ожидания ответа") from exc
            if not line:
                break
            if len(out) + len(line) > 4_000_000:
                raise Block("Превышен лимит вывода команды")
            out.extend(line)
        while child.proc.poll() is None:
            check()
            if time.monotonic() >= until:
                raise LostReply("Команда не завершена в установленное время")
            time.sleep(0.03)
        return child.proc.returncode, bytes(out)
