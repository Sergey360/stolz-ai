"""Standalone profile. The embedded host supplies its own policy loader."""

import json
from pathlib import Path

from .files import digest, read, stamp
from .runner import Block

DENY_API = frozenset({"api", "cli", "steps", "analysis"})


def pinned_command(record):
    if not isinstance(record, dict):
        raise Block("Отсутствует доверенный изолированный исполнитель")
    argv = record.get("argv")
    if (
        not isinstance(argv, list)
        or not argv
        or not all(isinstance(s, str) for s in argv)
        or not Path(argv[0]).is_absolute()
        or not Path(argv[0]).is_file()
        or digest(Path(argv[0]).read_bytes()) != record.get("sha256")
    ):
        raise Block("Команда не установлена или её контрольная сумма изменилась")
    return argv


def _unique(pairs):
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError()
    return values


def policy(home):
    try:
        raw = read(home / "policy.json")
        values = json.loads(raw, object_pairs_hook=_unique) if raw is not None else {}
        if not isinstance(values, dict) or set(values) - {
            "disabled",
            "strict",
            "isolatedAgent",
            "turnSeconds",
        }:
            raise ValueError()
        settings = {"disabled": [], "strict": False, "turnSeconds": 180, **values}
        disabled = settings["disabled"]
        strict = settings["strict"]
        limit = settings["turnSeconds"]
        if (
            not isinstance(disabled, list)
            or any(not isinstance(k, str) or k not in DENY_API for k in disabled)
            or type(strict) is not bool
            or type(limit) is not int
            or not 1 <= limit <= 1800
        ):
            raise ValueError()
        if strict:
            pin = settings.get("isolatedAgent")
            if not isinstance(pin, dict) or set(pin) != {"argv", "sha256"}:
                raise ValueError()
        elif "isolatedAgent" in settings:
            raise ValueError()
        return settings, stamp(raw)
    except (OSError, ValueError, TypeError, RecursionError):
        raise Block("Проверьте параметры GigaCode2API в policy.json.") from None
