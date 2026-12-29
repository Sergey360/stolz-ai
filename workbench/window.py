"""Window observations are scoped to one live session. Costs are never window usage."""

import json
import math
import re
import time
import uuid

from .giga import wire
from .paths import Block, digest, read
from .preferences import DEFAULT_WINDOW, window_policy
from .runner import Retry

MAX_AGE = 180
MAX_WINDOW = 100_000_000


def checkpoint(t, limits):
    t.setdefault("windowPolicy", dict(DEFAULT_WINDOW, mode="cli"))
    t["checkpoint"] = dict(
        revision=t["revision"],
        step=t["steps"],
        decisions=len(t["decisions"]),
        changed=list(t["modified"]),
        rules=list(t["rules"]),
        skills=list(t["skills"]),
        spec=t["spec_version"],
        remaining=limits["maxSteps"] - t["steps"],
    )


def rotate(home, t, p):
    turns = t.get("session_turns", 0)
    if not t.get("session") or t["route"] not in ("cli", "acp"):
        return False
    if turns >= 12:
        t["reduceInput"] = True
    if t.get("agentProfile") or turns < p["rotateAfter"]:
        return False
    raw = read(home / "policy.json")
    if raw is None or "rotateAfter" not in json.loads(raw):
        return False
    if (
        t.get("formatCorrection")
        or t.get("resumeTurn")
        or (t.get("delivery") or {}).get("material")
        or (t.get("reviewStep") or {}).get("state") == "returned"
    ):
        raise Block(
            "Достигнут предел диалога автора. Нельзя перенести исправление в другой сеанс."
        )
    t.update(session=None, session_turns=0, window={}, reduceInput=False)
    return True


def binding(t, role="primary", sid=None):
    return digest(
        wire(
            [
                t.get("connection", {}).get("id", "gigacode"),
                t["id"],
                t["route"],
                role,
                t.get("focus", ""),
                sid or t.get("session"),
                t.get("models", {}).get(role, {}),
                t["policy"],
            ]
        )
    )


def capabilities(t, init, channel, *, role="primary", version=None, disabled=()):
    caps = init.get("capabilities")
    caps = caps if isinstance(caps, dict) else {}
    version = version or init.get("cli_version") or init.get("version")
    known = isinstance(version, str) and bool(
        re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][\w.-]+)?", version)
    )
    usage = (
        known
        and channel == "stream-json"
        and caps.get("can_get_context_usage") is True
        and "context" not in disabled
    )
    entry = dict(
        version=version if known else "",
        channel=channel,
        route=t["route"],
        role=role,
        selection=t.get("models", {}).get(role, {}),
        usage=usage,
        usageSource="advertised" if usage else "unsupported" if known else "unknown",
        effort=caps.get("can_set_effort") is True,
        models=all(
            caps.get("can_" + k) is True for k in ("get_available_models", "set_model")
        ),
        compress=False,
        compressReason="unverified",
        binding=binding(t, role, init.get("session_id")),
    )
    t.setdefault("capabilities", {})[role] = entry
    return entry


def missing(t, reason):
    data = t.setdefault("window", {})
    data.update(status=reason)
    data.pop("notice", None)


def measure(t, response, *, sid, model, role="primary", at=None, now=None):
    """Keep only an allow-listed numeric observation, never CLI breakdown content."""
    now = time.time() if now is None else now
    at = now if at is None else at
    if role != "primary" or sid != t.get("session") or not sid:
        return False
    previous = t.get("window", {})
    key = binding(t)
    if (
        previous.get("binding") == key and at < previous.get("at", 0)
    ) or not 0 <= now - at <= MAX_AGE:
        return False
    if t.get("appliedModels", {}).get(role, {}).get("id", model) != model:
        missing(t, "incompatible")
        return False
    if not isinstance(response, dict) or response.get("subtype") != "get_context_usage":
        missing(t, "invalid")
        return False
    used, size = response.get("totalTokens"), response.get("contextWindowSize")
    estimate = response.get("isEstimated")
    if not (
        type(size) is int
        and type(used) is int
        and 0 <= used <= size <= MAX_WINDOW
        and size > 0
        and type(estimate) is bool
        and isinstance(model, str)
        and model
        and model == response.get("modelName")
        and response.get("session_id", sid) == sid
    ):
        missing(t, "incompatible")
        return False
    detail = response.get("breakdown", {})
    if not isinstance(detail, dict):
        missing(t, "invalid")
        return False
    parts = [
        detail[k]
        for k in (
            "systemPrompt",
            "builtinTools",
            "mcpTools",
            "memoryFiles",
            "skills",
            "startupContext",
            "messages",
            "unattributed",
        )
        if k in detail
    ]
    if any(type(n) is not int or n < 0 or n > used for n in parts):
        missing(t, "incompatible")
        return False
    if "freeSpace" in detail or "autocompactBuffer" in detail:
        free, buffer = detail.get("freeSpace"), detail.get("autocompactBuffer")
        if (
            type(free) is not int
            or type(buffer) is not int
            or min(free, buffer) < 0
            or used + free + buffer != size
        ):
            missing(t, "incompatible")
            return False
    limits = detail.get("thresholds", {})
    limits = limits if isinstance(limits, dict) else {}
    boundary = min(
        [size]
        + [
            int(val)
            for name, val in limits.items()
            if name in {"auto", "hard", "effectiveWindow"}
            and type(val) in (float, int)
            and 1 <= val <= size
            and math.isfinite(val)
        ]
    )
    pct = 100 * used / size
    data = dict(
        status="estimated" if estimate else "exact",
        used=used,
        size=size,
        percent=pct,
        at=at,
        binding=key,
        model=model,
        boundary=boundary,
        rev=t["revision"],
        source="get_context_usage",
    )
    if (
        previous.get("binding") == key
        and previous.get("model") == model
        and previous.get("size") == size
    ):
        for k in ("episode", "notice", "attempt", "lastCompression", "actionEpisode"):
            if k in previous:
                data[k] = previous[k]
    policy = t.get("windowPolicy", DEFAULT_WINDOW)
    if pct <= max(policy["suggest"] - 5, 0) or policy["mode"] == "cli":
        data.pop("episode", None)
        data.pop("notice", None)
    if policy["mode"] != "cli" and pct >= policy["suggest"] and not data.get("episode"):
        data["episode"] = data["notice"] = uuid.uuid4().hex
    t["window"] = data
    return True


def view(t, now=None):
    current = t.get("window", {})
    if not current:
        return {"status": "unknown"}
    if current.get("status") not in ("exact", "estimated"):
        return {"status": current.get("status", "unknown")}
    actual = time.time() if now is None else now
    if (
        not 0 <= actual - current["at"] <= MAX_AGE
        or current.get("binding") != binding(t)
        or t.get("appliedModels", {}).get("primary", {}).get("id", current.get("model"))
        != current.get("model")
        or current["rev"] != t["revision"]
    ):
        return {"status": "stale"}
    return {k: v for k, v in current.items() if k not in ("binding", "episode")}


def assessment(t, input_tokens, *, reserve=2048, continuing=True):
    """Only a counter verified for the bound model may supply input_tokens."""
    if (
        type(input_tokens) is not int
        or input_tokens < 0
        or type(reserve) is not int
        or reserve < 0
    ):
        raise Block("Не подтверждён размер нового ввода")
    if not continuing:
        return "finished"
    data = view(t)
    if data["status"] != "exact":
        return "unknown"
    if data["used"] + input_tokens + reserve < data["boundary"]:
        return "room"
    policy = t.get("windowPolicy", DEFAULT_WINDOW)
    if policy["mode"] == "auto" and data["percent"] >= policy["auto"]:
        return "risk"
    return "split"


def assess(t, prompt, *, reserve=2048):
    """Use bytes to limit the payload. They do not prove a token count or trigger a command."""
    t["inputBytes"] = len(prompt.encode("utf-8"))
    data = view(t)
    if data["status"] != "exact":
        t["windowForecast"] = "unknown"
        return False
    if data["used"] + t["inputBytes"] + reserve < data["boundary"]:
        t["windowForecast"] = "room"
        return False
    t["windowForecast"] = "reduce"
    t["reduceInput"] = True
    return True


def prepare(app, t, render, channel=None):
    """Trim optional context first. Route a machine call only through a live validated adapter."""
    if uncertain(t):
        raise Block("Исход управления окном неизвестен. Сначала сверьте последствия.")
    reduced = t.get("reduceInput")
    prompt = render()
    if not assess(t, prompt):
        return prompt
    if not reduced:
        prompt = render()
        if not assess(t, prompt):
            return prompt
    if channel is not None and compatible(t, channel):
        count = channel.count_input(prompt)
        outcome = assessment(t, count)
        if outcome == "room":
            t["windowForecast"] = "room"
            return prompt
        if outcome == "risk":
            compact(app, t, channel, count)
            if assessment(t, count) == "room":
                t["windowForecast"] = "room"
                return prompt
    t["windowForecast"] = "split"
    raise Block(
        "Не подтверждён резерв для обязательного ввода. Выделите подзадачу или освободите контекст в CLI."
    )


def compatible(t, channel):
    """No client-supplied setting or slash command can create this process-local capability."""
    caps = t.get("capabilities", {}).get("primary", {})
    data = view(t)
    return bool(
        channel is not None
        and data["status"] == "exact"
        and t.get("session")
        and caps.get("compress") is True
        and caps.get("version")
        and caps.get("role") == "primary"
        and caps.get("binding") == binding(t)
        and caps["version"] == channel.version
        and channel.channel == caps.get("channel")
        and channel.binding == binding(t)
        and channel.model == data["model"]
        and not t.get("nativePending")
        and not t.get("inflight")
        and not t.get("question")
        and not t.get("packageIntent")
        and not t.get("syncIntent")
        and not t.get("delivery")
        and channel.idle()
    )


def uncertain(t):
    return (t.get("compaction") or {}).get("state") in ("sending", "unknown")


def compact(app, t, channel, input_tokens, *, explicit=False):
    """One bounded control request at a safe boundary. This interface has no text fallback."""
    from . import conversation
    from .profile import validate

    with app.store.mutex:
        app.guard(t)
        limits, _ = validate(app.home, t, "compress")
        if (
            not compatible(t, channel)
            or "context" in limits["disabled"]
            or uncertain(t)
            or conversation.pending(app.store, t)
            or t["state"] != "running"
            or not explicit
            and assessment(t, input_tokens) != "risk"
        ):
            raise Block("Нет проверенного управляющего канала для текущего диалога")
        before = view(t)
        last = t.get("compaction") or {}
        if last.get("binding") == binding(t):
            advanced = t.get("usefulSteps", 0) > last["progress"]
            fresh = before["at"] > last["at"] and before["used"] > last.get(
                "after", last["before"]
            )
            if last["state"] != "reduced" or not advanced or not fresh:
                raise Block("Повтор этого сжатия отключён")
        if t["steps"] + 1 >= limits["maxSteps"] - int(bool(t.get("focus"))):
            raise Block("Исчерпан бюджет работы с контекстом")
        t["steps"] += 1
        checkpoint(t, limits)
        record = dict(
            id=uuid.uuid4().hex,
            binding=binding(t),
            state="sending",
            at=time.time(),
            generation=t["generation"],
            progress=t.get("usefulSteps", 0),
            before=before["used"],
        )
        t["compaction"] = record
        app.save(t, "intent", "Запрос управления контекстом подготовлен")
        deadline = time.monotonic() + min(15, limits["turnSeconds"])
        # send_control writes one service frame to the existing session and never waits for a reply.
        try:
            channel.send_control(record["id"], deadline)
        except Exception as exc:
            record["state"] = "unknown"
            app.save(t, "context", "Нужна сверка состояния контекста")
            raise Block("Исход управления окном неизвестен") from exc
    try:
        # The adapter's deadline-aware reader must multiplex normal tool requests.
        reply = channel.result(record["id"], deadline, lambda: app.guard(t))
        if (
            time.monotonic() >= deadline
            or not isinstance(reply, dict)
            or reply.get("id") != record["id"]
            or reply.get("session") != t["session"]
            or reply.get("status") not in ("failed", "ok", "noop")
        ):
            raise Block("Не подтверждена принадлежность ответа")
        state = reply["status"]
        if state == "ok":
            sample = reply.get("usage")
            if (
                not isinstance(sample, dict)
                or sample.get("contextWindowSize") != before["size"]
                or sample.get("isEstimated") is not False
                or not measure(t, sample, sid=t["session"], model=before["model"])
            ):
                raise Block("Нет свежего сопоставимого показания")
            record["after"] = sample["totalTokens"]
            state = "reduced" if record["after"] < record["before"] else "noop"
    except Exception:
        state = "unknown"
    with app.store.mutex:
        app.guard(t)
        record.update(state=state, at=time.time())
        if state == "unknown":
            missing(t, "stale")
        app.save(
            t,
            "context",
            {
                "reduced": "Подтверждено уменьшение контекста",
                "noop": "Уменьшение не подтверждено",
                "failed": "Сжатие недоступно",
                "unknown": "Нужна сверка состояния контекста",
            }[state],
        )
        validate(app.home, t, "compress")
        if state == "unknown":
            raise Block("Исход управления окном неизвестен. Повтор отключён.")
        conversation.yield_to_queue(app, t)
        return state


def observe(t, event, *, channel):
    """Native events can report a compaction, but cannot advertise an actuator."""
    if (
        not isinstance(event, dict)
        or not t.get("session")
        or event.get("session_id") != t["session"]
    ):
        return
    if event.get("type") == "system" and event.get("subtype") == "compact_boundary":
        t["reduceInput"] = True
        t["observedCompression"] = dict(
            channel=channel, at=time.time(), step=t["steps"]
        )
        t["compressRepeats"] = t.get("compressRepeats", 0) + 1
        missing(t, "stale")
        if t["compressRepeats"] >= 3:
            raise Block("Повторное сжатие без результата. Следующий вызов остановлен.")


def change(app, data):
    with app.store.mutex:
        t = app.store.get(data["id"])
        if (
            t["revision"] != data.get("revision")
            or t["generation"] != data.get("generation")
            or data.get("node", "") != t.get("focus", "")
            or t.get("released")
        ):
            raise Block("Настройки относятся к прежнему сеансу")
        if data.get("compress"):
            raise Block("Для этого CLI программное сжатие не подтверждено")
        if t["id"] in app.active or t.get("syncIntent") or uncertain(t):
            raise Block("Дождитесь границы хода перед изменением управления контекстом")
        if "notice" in data:
            if not data["notice"] or view(t).get("notice") != data["notice"]:
                raise Block("Предложение уже не актуально")
            t["window"].pop("notice")
        else:
            t["windowPolicy"] = window_policy(data["window"])
            for state in (t, t.get("parent") or {}):
                for key in ("episode", "notice"):
                    state.get("window", {}).pop(key, None)
        t["generation"] += 1
        app.store.save(t, "control", "Настройки окна обновлены")
        return view(t)


def read_version(argv, cwd, check):
    from .runner import run
    from .providers import environment

    try:
        rc, raw = run([*argv, "--version"], cwd, check, timeout=5, env=environment())
        version = re.fullmatch(
            rb"(?:gigacode(?: cli)?\s+v?)?(\d+\.\d+\.\d+)", raw.strip(), re.I
        )
        return version[1].decode() if not rc and version else None
    except (OSError, Block, Retry):
        check()
        return None
