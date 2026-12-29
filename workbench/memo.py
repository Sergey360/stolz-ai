"""Bounded public observations. No commands, raw transcripts or private thoughts."""

import re
from pathlib import Path

from .paths import PRIVATE, Block, relative

HIDDEN = "Содержимое исключено"
SENSITIVE = re.compile(
    r"(?i)\b(?:bearer|basic|cookie|set-cookie|x-api-key|authorization|access_token|"
    r"client_secret|private_key|password|passwd|пароль|secret|token|api[_-]?key)\b\s*[:= ]"
    r"|<\s*/?\s*(?:think|thinking|reasoning|analysis)\b|-----BEGIN "
    r"|\beyJ[\w-]{12,}\.[\w-]{8,}\.[\w-]+|https?://\S+[@?]"
)
LOCATION = re.compile(
    r"(?:[a-zA-Z]:[\\/]|(?<![\w:])/(?:Users|home|root|tmp|var)/|\\\\)[^\r\n,;]*"
)


def public(text, limit=500):
    if not isinstance(text, str) or not text.strip():
        return ""
    if "\0" in text or PRIVATE.search(text) or SENSITIVE.search(text):
        return HIDDEN
    value = LOCATION.sub("[путь]", text)
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def paragraphs(content):
    """Only public text blocks, never thinking/tool inputs/attachments."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            c["text"]
            for c in content
            if isinstance(c, dict)
            and c.get("type") == "text"
            and isinstance(c.get("text"), str)
        )
    return ""


def _current(t):
    return t.setdefault("progress", {"events": [], "total": 0, "epoch": 1})


def record(t, kind, text, *, failed=False, path=None):
    value = public(text, 560)
    if not value:
        return
    state = _current(t)
    state["total"] += 1
    item = dict(
        kind=kind, text=value, step=t["steps"], rev=t["revision"], n=state["total"]
    )
    if path:
        item["path"] = path
    if failed:
        item["failed"] = True
        state["lastError"] = item
    if kind == "check":
        state["lastCheck"] = item
    if kind == "message":
        state["lastMessage"] = item
    state["events"] = [*state["events"][-23:], item]


def advance(t):
    prior = _current(t)
    # Do not let a previous snapshot supply a current check or recommendation.
    t["progress"] = dict(
        epoch=prior["epoch"] + 1,
        total=prior["total"],
        events=[],
        previous=dict(epoch=prior["epoch"], events=prior["events"][-4:]),
    )


def summary(t):
    state = t.get("progress", {})
    recent = state.get("events", [])[-10:]
    phase = {
        "cancelled": "Отменено",
        "done": "Готово",
        "paused": "Пауза",
        "review": "Приёмка",
        "blocked": "Остановлено",
    }.get(t["state"], "Исполнение" if t["steps"] else "Подготовка")
    if t.get("question"):
        phase = "Выбор решения"
    elif t.get("nativePending", {}) and t["nativePending"].get("stage") == "verifying":
        phase = "Проверка результата"
    elif recent and t["state"] in ("running", "queued", "manual"):
        phase = {
            "decision": "Продолжение после ответа",
            "check": "Проверка результата",
            "change": "Изменение файлов",
            "read": "Изучение проекта",
        }.get(recent[-1]["kind"], phase)
    return dict(
        stage=phase,
        revision=t["revision"],
        epoch=state.get("epoch", 1),
        steps=t["steps"],
        observed=state.get("total", 0),
        events=recent,
        changed=list(t["modified"])[-20:],
        check=t["check"],
        feature=(t.get("feature") or {}).get("branch"),
        **{
            k: state[k]
            for k in ("lastMessage", "lastError", "lastCheck", "previous")
            if k in state
        },
    )


def hint_path(t, args):
    # A CLI can use absolute paths. Never relay paths outside this worktree.
    for key in ("file_path", "filePath", "path", "absolute_path"):
        raw = args.get(key)
        if not isinstance(raw, str) or not raw:
            continue
        path = Path(raw)
        try:
            if path.is_absolute():
                path = path.relative_to(t["root"])
            label = path.as_posix()
            relative(label)
            if public(label, 640) == label:
                return label
        except (ValueError, Block):
            continue
    return None


def tool_result(t, tool, path, item):
    failed = bool(item.get("is_error"))
    label = tool + (" · " + path if path else "")
    if failed:
        # Keep a short diagnostic only. Never copy a shell transcript.
        text = paragraphs(item.get("content"))
        diagnostic = ""
        if public(text) == HIDDEN:
            diagnostic = HIDDEN
        elif text:
            lines = [s for s in text.splitlines() if s.strip()]
            error = re.compile(
                r"(?i)error|exception|fail|ошиб|не удалось|expected|assert|exit code"
            )
            diagnostic = next((s for s in reversed(lines) if error.search(s)), "")
            if not diagnostic and len(lines) == 1 and len(text) <= 300:
                diagnostic = lines[0]
            if diagnostic.lstrip().startswith(("$ ", "> ", "PS ", "Command:")):
                diagnostic = ""
        msg = (
            label
            + " · ошибка"
            + (" · " + public(diagnostic, 320) if diagnostic else "")
        )
    else:
        msg = label + " · выполнено"
        # Retain short test counts, never arbitrary command output.
        if tool.casefold() in ("shell", "run_shell_command", "execute_command"):
            result = paragraphs(item.get("content"))
            if public(result) != HIDDEN:
                counts = re.findall(
                    r"(?i)\b\d{1,7}\s+(?:passed|failed|skipped|errors?|tests?)\b",
                    result,
                )
                if counts:
                    msg += " · " + ", ".join(counts[:6])
    record(t, "tool", msg, failed=failed, path=path)


def verification(t, proof):
    if proof.get("ok"):
        record(t, "check", "Пройдены · " + ", ".join(proof["checks"]))
    else:
        info = " · ".join(
            str(proof[k]) for k in ("failed", "reason", "line", "exit") if k in proof
        )
        record(t, "check", info, failed=True)


def controlled(t, op, label, result):
    if op in ("verify", "finish"):
        return
    text = label
    if isinstance(result, dict):
        if result.get("error"):
            record(t, "operation", label + " · " + result["error"], failed=True)
            return
        if result.get("missing"):
            text += " · файл отсутствует"
        if "total" in result:
            text += " · " + str(result["total"]) + " симв."
    if isinstance(result, list):
        text += " · найдено " + str(len(result))
    kind = "change" if op in ("write", "replace") else "read"
    record(t, kind, text)
