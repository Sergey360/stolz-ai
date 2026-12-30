"""Fixed terminal messages. Never include a path, exception or part of stdin in an error."""

import errno
import json
import os
import re
import sys
import unicodedata

from .terminal_protocol import VERSION

ERRORS = {
    "internal": ("Не удалось выполнить команду.", "The command failed."),
    "input": (
        "Проверьте параметры команды. Справка доступна по stolz task --help.",
        "Check the arguments. See stolz task --help.",
    ),
    "request_id": (
        "Укажите --request-id с уникальным ID от 12 до 96 знаков. Подойдёт UUID.",
        "Set --request-id to a unique ID of 12 to 96 characters, such as a UUID.",
    ),
    "stdin": (
        "Передайте непустой текст в UTF-8 через канал или файл с --stdin.",
        "Pipe non-empty UTF-8 input or redirect a file with --stdin.",
    ),
    "limit": (
        "Ввод слишком длинный. Сократите текст и повторите команду.",
        "Input is too long. Shorten it and try again.",
    ),
    "answer": (
        "Проверьте форму ответа и номера вариантов. См. stolz task answer --help.",
        "Check the answer format and option numbers. See stolz task answer --help.",
    ),
    "unavailable": (
        "Нет связи с проверенной службой. Для запуска выполните stolz start --no-browser. Для отдельного профиля используйте stolz --home PATH start --no-browser.",
        "Cannot verify a running service. Start it with stolz start --no-browser or stolz --home PATH start --no-browser.",
    ),
    "profile": (
        "Укажите один доступный профиль через stolz --home PATH task …",
        "Choose one available profile with stolz --home PATH task …",
    ),
    "incompatible": (
        "Обновите службу и клиент до одной версии с поддержкой команд task.",
        "Update the service and client to the same version with task support.",
    ),
    "missing": (
        "Цель недоступна. Проверьте проект, ID задачи и подзадачи.",
        "Target unavailable. Check the project, task ID and subtask ID.",
    ),
    "conflict": (
        "Запрос изменился или устарел. Проверьте задачу и квитанцию.",
        "Request changed or expired. Check the task and receipt.",
    ),
    "unknown": (
        "Исход запроса неизвестен. Проверьте stolz task receipt R перед повтором.",
        "Outcome unknown. Check stolz task receipt R before retrying.",
    ),
    "cursor": (
        "Журнал изменился или курсор не подходит. Получите новый снимок через stolz task show ID --json.",
        "History changed or cursor is invalid. Get a fresh snapshot with stolz task show ID --json.",
    ),
    "timeout": ("За отведённое время новых событий не было.", "No new events before the timeout."),
    "policy": (
        "Проверьте права и правила проекта в Stolz AI.",
        "Check permissions and project rules in Stolz AI.",
    ),
    "spec": (
        "Для проекта нужен OpenSpec. Выберите изменение в Stolz AI.",
        "This project requires OpenSpec. Choose a change in Stolz AI.",
    ),
    "manual": (
        "Подтвердите режим доступа или исполнителя в Stolz AI.",
        "Confirm access mode or provider in Stolz AI.",
    ),
    "question": (
        "Ответьте на открытый вопрос через stolz task answer.",
        "Use stolz task answer to reply to the open question.",
    ),
    "restricted": (
        "Проверьте ввод. В запросе могут быть конфиденциальные данные.",
        "Check the input for sensitive data.",
    ),
    "interrupted": (
        "Команда прервана. Задачи остаются в службе.",
        "Interrupted. Tasks remain with the service.",
    ),
}


def line(text, *, error=False):
    stream = sys.stderr if error else sys.stdout
    try:
        print(text, file=stream, flush=True)
    except OSError as exc:
        # Windows reports a closed anonymous pipe as EINVAL instead of EPIPE.
        if not error and (
            exc.errno == errno.EPIPE or os.name == "nt" and exc.errno == errno.EINVAL
        ):
            raise BrokenPipeError() from None
        raise


def machine(data=None, *, error=None, context=None):
    value = {"schemaVersion": VERSION, "ok": error is None}
    if error is None:
        value["data"] = data
    else:
        value["error"] = {"code": error, **(context or {})}
    # Printable Unicode stays readable. Escape C1, directional controls and
    # Unicode line boundaries as well as the C0 bytes escaped by json.dumps.
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return re.sub(
        "[\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u206f\ud800-\udfff]",
        lambda m: f"\\u{ord(m[0]):04x}",
        text,
    )


# Treat all task content as data, including OSC/DCS strings split over lines.
_STRINGS = re.compile(r"(?:\x1b[\]PX^_]|[\x90\x98\x9d-\x9f]).*?(?:\x07|\x1b\\|\x9c|\Z)", re.DOTALL)
_CSI = re.compile(r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]")


def plain(value, *, multiline=False):
    text = _CSI.sub("", _STRINGS.sub("", str(value)))
    return "".join(
        "\n"
        if c == "\n" and multiline
        else " "
        if c not in ("\u200c", "\u200d")
        and unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp")
        else c
        for c in text
    )


def human(op, data, en):
    def tr(ru, english):
        return english if en else ru

    if op == "providers":
        from datetime import datetime, timezone

        from .terminal_protocol import CONNECTION_STATUS

        rows = [tr("Подключения", "Connections") + f' · v{data["version"]}']
        for item in data["entries"]:
            code = "running" if item["running"] else "signin" if item["login"] else item["status"]
            rows.append(item["connection"] + "  " + CONNECTION_STATUS[code][en])
            if not item["canCheck"] and item["status"] in ("found", "configured", "pinned"):
                rows.append("  " + CONNECTION_STATUS["blocked"][en])
            for key, label in (("catalog", tr("Каталог", "Catalog")), ("probe", tr("Проба", "Probe"))):
                if key in item:
                    value = item[key]
                    when = datetime.fromtimestamp(value["at"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                    if "role" in value:
                        label += " · " + value["role"]
                    code = value.get("stale", value["code"]) if value["code"] != "unknown" else "unknown"
                    rows.append(f"  {when}  {label}  " + CONNECTION_STATUS[code][en])
        return "\n".join(rows)
    if op in ("list", "projects"):
        if not data["items"]:
            return tr("Список пуст.", "No matches.")
        rows = []
        for item in data["items"]:
            if op == "projects":
                rows.append(f"{item['id']}  {plain(item['name'])}")
            else:
                status = (
                    tr("ждёт ответа", "awaiting reply") if item["waiting"] else plain(item["state"])
                )
                node = "  --node " + plain(item["activeNode"]) if item["activeNode"] else ""
                rows.append(f"{item['id']}  {plain(item['projectName'])}  {status}{node}")
        return "\n".join(rows)
    if op == "show":
        node = f"  --node {data['node']}" if data["node"] else ""
        rows = [
            plain(f"{data['id']}{node}  {data['state']}  {data['provider']} · {data['mode']}"),
            tr("Редакция", "Revision")
            + f" {data['revision']}  ·  "
            + tr("В очереди", "Queued")
            + f" {data['pending']}",
        ]

        def block(title, text):
            rows.append(title)
            rows.extend("  │ " + part for part in plain(text, multiline=True).split("\n"))

        block(tr("Задача", "Task"), data["goal"])
        for child in data["children"]:
            mark = "*" if child["id"] == data["activeNode"] else "-"
            rows.append(f"{mark} " + plain(f"{child['id']}  {child['state']}  {child['goal']}"))
        if data["result"]:
            final = data["resultStatus"] == "final"
            block(
                tr("Результат", "Result")
                if final
                else tr("Предварительный ответ", "Preliminary answer"),
                data["result"],
            )
        if data["question"]:
            form = data["question"]
            rows.append(tr("Нужен ответ", "Reply needed") + "  " + plain(form["id"]))
            for index, item in enumerate(form["items"], 1):
                block(f"[{index}]", item["question"])
                for number, option in enumerate(item["options"]):
                    rows.append(f"  {number}  " + plain(option["label"]))
            rows.append("stolz task answer --help")
        return "\n".join(rows)
    if data.get("accepted"):
        label = tr("Служба приняла запрос", "Request accepted")
        address = data["id"] + (" --node " + data["node"] if data["node"] else "")
        return f"{label} · {data['operation']}\nstolz task show {address}"
    raise ValueError("unsupported operation")
