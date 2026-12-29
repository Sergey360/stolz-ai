"""Versioned contract shared by the terminal client and the local service."""

import json
import re

VERSION = 1
WRITES = frozenset(("new", "send", "answer"))
READS = frozenset(("projects", "list", "show", "watch", "receipt"))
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
