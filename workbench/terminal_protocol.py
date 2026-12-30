"""Versioned contract shared by the terminal client and the local service."""

import json
import re

VERSION = 1
WRITES = frozenset(("new", "send", "answer"))
READS = frozenset(("providers", "projects", "list", "show", "watch", "receipt"))
MAX_STDIN = 192_000
REQUEST = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{11,95}")
ID = re.compile("[a-f0-9]{32}")
PROJECT = re.compile("[a-f0-9]{64}")
CURSOR = re.compile(r"[A-Za-z0-9_-]{30,512}")
EXIT = {
    "internal": 1,
    "input": 2,
    "request_id": 2,
    "stdin": 2,
    "answer": 2,
    "limit": 2,
    "unavailable": 3,
    "profile": 3,
    "incompatible": 3,
    "missing": 4,
    "conflict": 5,
    "unknown": 5,
    "cursor": 5,
    "timeout": 5,
    "policy": 6,
    "spec": 6,
    "manual": 6,
    "question": 6,
    "restricted": 6,
    "interrupted": 130,
}


class Fault(Exception):
    """Stable public code only. Never copy a service exception into a terminal."""

    def __init__(self, code):
        self.code = code if code in EXIT else "internal"
        super().__init__(self.code)


def valid(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def require(condition, code="input"):
    if not condition:
        raise Fault(code)


def unique_pairs(items):
    result = dict(items)
    require(len(items) == len(result), "answer")
    return result


def argument(text, limit):
    require(isinstance(text, str) and text.strip() and "\0" not in text, "stdin")
    require(len(text) <= limit, "limit")
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise Fault("stdin") from None


def answer_form(value):
    require(isinstance(value, dict) and set(value) == {"id", "revision", "answers"}, "answer")
    require(valid(ID, value["id"]), "answer")
    rev, rows = value["revision"], value["answers"]
    require(type(rev) is int and 1 <= rev < 2**63, "answer")
    require(isinstance(rows, list) and 1 <= len(rows) <= 8, "answer")
    for item in rows:
        require(isinstance(item, dict) and not set(item) - {"choices", "text"}, "answer")
        choices, text = item.get("choices", []), item.get("text", "")
        require(isinstance(choices, list) and len(choices) <= 12, "answer")
        require(all(type(i) is int and 0 <= i < 12 for i in choices), "answer")
        require(len(choices) == len(set(choices)) and isinstance(text, str), "answer")
        require(choices or text.strip(), "answer")
        if text:
            argument(text, 4000)
    return value


def decode(op, raw):
    require(0 < len(raw) <= MAX_STDIN, "limit" if raw else "stdin")
    try:
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")
        if op == "answer":
            return answer_form(json.loads(text, object_pairs_hook=unique_pairs))
        argument(text, 12000)
        return text
    except (ValueError, RecursionError):
        raise Fault("answer" if op == "answer" else "stdin") from None


CONNECTION_STATUS = {
    "found": ("CLI найден. Запросите список моделей.", "CLI found. Check the model list."),
    "configured": ("Подключение настроено. Можно запросить список моделей.", "Connection configured. Check the model list."),
    "pinned": ("Вы выбрали эту установку CLI.", "You selected this CLI installation."),
    "choose": ("Найдено несколько установок. Выберите одну.", "Multiple installations found. Choose one."),
    "changed": ("Настройки или программа изменились. Проверьте подключение заново.", "Settings or the client changed. Check the connection again."),
    "off": ("Автопоиск выключен. Запустите поиск вручную.", "Automatic search is off. Search manually."),
    "missing": ("CLI не найден. Укажите путь или установите клиент.", "CLI not found. Enter the path or install the client."),
    "blocked": ("Проверку запрещает политика профиля.", "Profile policy blocks this check."),
    "catalog": ("Список моделей получен.", "Model list received."),
    "noCatalog": ("Список моделей недоступен. Проверьте адрес и версию.", "No model list returned. Check the address and version."),
    "signin": ("Требуется вход. Войдите в CLI или укажите ключ API.", "Sign in to the CLI or supply an API key."),
    "forbidden": ("Провайдер отказал в доступе. Проверьте права учётной записи.", "Provider denied access. Check account permissions."),
    "version": ("Версия CLI не поддерживает проверку. Обновите клиент.", "CLI version does not support this check. Update the client."),
    "model": ("Модели нет в списке. Уточните её название.", "Model absent from the list. Check the model name."),
    "effort": ("Уровень рассуждения недоступен. Выберите другой или оставьте значение по умолчанию.", "Reasoning level unavailable. Choose another or use the default."),
    "choice": ("CLI не подтвердил модель или уровень рассуждения. Обновите список моделей.", "CLI did not confirm the requested model or reasoning. Check the list."),
    "modelUnverified": ("Ответ получен. Провайдер не подтвердил выбранную модель.", "Response received. The provider did not confirm the selected model."),
    "effortUnverified": ("Ответ получен. Уровень рассуждения не подтверждён.", "Response received. Reasoning level unconfirmed."),
    "answered": ("Модель ответила на пробный запрос.", "The model answered the test request."),
    "protocol": ("Ответ не удалось разобрать. Проверьте формат API или версию CLI.", "Could not read the response. Check the API format or CLI version."),
    "tools": ("Клиент запросил инструменты. Проверка остановлена.", "The client requested tools. Check stopped."),
    "busy": ("Подключение занято. Повторите проверку позже.", "Connection busy. Try again later."),
    "timeout": ("Истекло время проверки. Проверьте соединение.", "Check timed out. Check connectivity."),
    "cancelled": ("Проверка остановлена.", "Check stopped."),
    "unknown": ("Исход запроса неизвестен. Проверьте расход у провайдера. Для повтора откройте запрос заново.", "Outcome unknown. You may have been charged. Check usage before retrying."),
    "network": ("Нет связи. Проверьте сеть и адрес.", "Cannot connect. Check the network and address."),
    "tls": ("Ошибка защищённого соединения. Проверьте сертификат.", "Secure connection failed. Check the certificate."),
    "redirect": ("API перенаправил запрос. Укажите конечный адрес.", "API redirected the request. Enter the final address."),
    "server": ("Провайдер временно недоступен. Повторите позже.", "Provider unavailable. Try again later."),
    "quota": ("Лимит исчерпан. Проверьте квоту провайдера.", "Usage limit reached. Check the provider quota."),
    "rejected": ("Запрос отклонён. Проверьте формат API и модель.", "Request rejected. Check the API format and model."),
    "expired": ("Результат устарел. Повторите проверку.", "Result expired. Check again."),
    "running": ("Идёт проверка…", "Checking…"),
}


def projected(op, data):
    """Only these fields may cross from a service response to terminal output."""

    def fields(row, names):
        require(isinstance(row, dict), "incompatible")
        result = {}
        for key in names.split():
            require(key in row and type(row[key]) in (str, bool, int, float), "incompatible")
            result[key] = row[key]
        return result

    def rows(items, names):
        require(isinstance(items, list), "incompatible")
        return [fields(row, names) for row in items]

    if op == "providers":
        result = fields(data, "version ttl")
        require(result["version"] == 1 and type(result["ttl"]) is int, "incompatible")
        entries = data.get("entries")
        require(isinstance(entries, list) and len(entries) <= 36, "incompatible")
        result["entries"] = []
        for source in entries:
            row = fields(source, "connection status login running canCheck")
            require(isinstance(row["connection"], str) and re.fullmatch(
                r"gigacode|codex|qwen|claude|api-(?:[1-9]|[12][0-9]|3[0-2])", row["connection"]
            ), "incompatible")
            require(all(type(row[k]) is bool for k in ("login", "running", "canCheck"))
                    and row["status"] in CONNECTION_STATUS, "incompatible")
            for name in ("catalog", "probe"):
                if name not in source:
                    continue
                proof = fields(source[name], "version at code " + ("role" if name == "probe" else "count"))
                require(proof["version"] == 1 and type(proof["at"]) is int
                        and 0 <= proof["at"] < 10000000000 and proof["code"] in CONNECTION_STATUS
                        and type(proof.get("count", 0)) is int
                        and proof.get("role", "primary") in
                        ("primary", "reviewer", "planner", "documentation", "delegate"), "incompatible")
                if "stale" in source[name]:
                    require(source[name]["stale"] in ("expired", "changed"), "incompatible")
                    proof["stale"] = source[name]["stale"]
                row[name] = proof
            result["entries"].append(row)
        return result
    if op in ("projects", "list"):
        names = (
            "id name"
            if op == "projects"
            else "id project projectName state revision updated activeNode waiting"
        )
        items = rows(data.get("items"), names)
        pattern = PROJECT if op == "projects" else ID
        require(all(valid(pattern, row["id"]) for row in items), "incompatible")
        return {"items": items}
    if op == "show":
        result = fields(
            data,
            "id project node activeNode revision state mode route provider goal result resultStatus cursor pending",
        )
        result["children"] = rows(data.get("children"), "id state goal")
        question = data.get("question")
        result["question"] = None
        if question is not None:
            form = fields(question, "id")
            require(isinstance(question.get("items"), list), "incompatible")
            form["items"] = []
            for item in question["items"]:
                q = fields(item, "header question multiSelect")
                q["options"] = rows(item.get("options"), "label description")
                form["items"].append(q)
            result["question"] = form
        return result
    if op == "watch":
        return fields(data, "id node cursor type revision at")
    if op in WRITES or op == "receipt":
        return fields(data, "accepted operation id node")
    raise Fault("incompatible")
