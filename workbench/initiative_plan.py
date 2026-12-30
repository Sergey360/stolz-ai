"""Editable plan for one project. No model response can select an existing task or grant rights."""

import re
import unicodedata
import uuid

from .paths import Block, clean, relative

ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
KEY = re.compile(r"[a-f0-9]{32}")
LIMIT = 64
FIELDS = ("title", "outcome", "why", "ready", "verify", "sources")
ROW = {*FIELDS, "id", "task", "after", "required", "selected", "mode", "change", "executor",
       "write", "note", "skills", "check"}


class Issue(Block):
    def __init__(self, code, *nodes):
        super().__init__(code)
        self.code, self.nodes = code, nodes


def ensure(ok, code="invalid", *nodes):
    if not ok:
        raise Issue(code, *nodes)


def key(value):
    ensure(isinstance(value, str) and KEY.fullmatch(value))
    return value


def text(value, limit, required=False):
    ensure(isinstance(value, str))
    s = value.strip()
    if not s:
        ensure(not required, "incomplete")
        return ""
    try:
        return clean(s, limit)
    except Block:
        raise Issue("content") from None


def strings(value, limit, size=640):
    ensure(isinstance(value, list) and len(value) <= limit)
    return list(dict.fromkeys(text(v, size, True) for v in value))


def node(raw):
    ensure(isinstance(raw, dict) and not raw.keys() - ROW)
    name = text(raw.get("id"), 48)
    ensure(ID.fullmatch(name))
    item = {f: text(raw.get(f, ""), 120 if f == "title" else 1400) for f in FIELDS}
    item.update(id=name, after=strings(raw.get("after", []), LIMIT, 48),
                task=text(raw.get("task", ""), 32), executor=text(raw.get("executor", "default"), 48),
                change=text(raw.get("change", ""), 101), write=strings(raw.get("write", []), 80),
                skills=strings(raw.get("skills", []), 24, 100), note=text(raw.get("note", ""), 640),
                check=text(raw.get("check", ""), 128), mode=raw.get("mode", "analysis"))
    for flag in ("selected", "required"):
        item[flag] = raw.get(flag, True)
        ensure(type(item[flag]) is bool)
    ensure(not item["task"] or KEY.fullmatch(item["task"]))
    ensure(all(ID.fullmatch(dep) for dep in item["after"]))
    ensure(item["mode"] in ("analysis", "document", "code", "agent"))
    owner = item["executor"]
    ensure(owner in ("default", "manual", "gigacode") or
           owner.startswith("team/") and KEY.fullmatch(owner[5:]))
    if item["note"]:
        relative(item["note"])
    for label in item["write"]:
        relative(label)
    return item


def normalize(raw):
    ensure(isinstance(raw, dict) and not raw.keys() - {"goal", "decisions", "checks", "items"})
    rows = raw.get("items", [])
    ensure(isinstance(rows, list) and len(rows) <= LIMIT, "limit")
    items = [node(d) for d in rows]
    ensure(len({i["id"] for i in items}) == len(items), "duplicate")
    return dict(goal=text(raw.get("goal"), 2400, True), decisions=text(raw.get("decisions", ""), 1600),
                checks=strings(raw.get("checks", []), 20, 600), items=items)


def label(value):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", value).casefold()))


def index(plan):
    return {i["id"]: i for i in (plan or {}).get("items", [])}


def sorted_ids(items):
    order = []
    stack = []

    def visit(ident):
        if ident in order:
            return
        if ident in stack:
            raise Issue("cycle", *stack[stack.index(ident):])
        ensure(ident in items, "dependency", *stack, ident)
        stack.append(ident)
        for parent in items[ident]["after"]:
            visit(parent)
        stack.pop()
        order.append(ident)

    for name in items:
        visit(name)
    return order


def approved(draft, previous=None):
    """Approval uses only selected rows. Previously linked roots require explicit unlinking."""
    plan = dict(draft, items=[dict(i) for i in draft["items"] if i["selected"]])
    items = index(plan)
    ensure(items and any(i["required"] for i in items.values()), "empty")
    ensure(plan["checks"], "criteria")
    for ident, old in index(previous).items():
        ensure(ident in items and items[ident]["task"] == old["task"], "unlink", ident)
    ownership, results = {}, {}
    for ident, item in items.items():
        ensure(all(label(item[f]) for f in FIELDS if f != "sources"), "incomplete", ident)
        if task := item["task"]:
            if task in ownership:
                raise Issue("owner", ownership[task], ident)
            ownership[task] = ident
        outcome = label(item["outcome"])
        if outcome in results:
            raise Issue("duplicate", results[outcome], ident)
        results[outcome] = ident
    sorted_ids(items)
    return plan


def downstream(plan, ident):
    seen = {ident}
    while True:
        found = [i["id"] for i in plan["items"] if i["id"] not in seen and seen.intersection(i["after"])]
        if not found:
            return [i["id"] for i in plan["items"] if i["id"] in seen and i["id"] != ident]
        seen.update(found)


def suggestions(raw, *, base=None):
    """A planner proposes results and edges only. Always create fresh local IDs."""
    ensure(isinstance(raw, dict) and set(raw) == {"items", "checks"}, "reply")
    rows = raw["items"]
    ensure(isinstance(rows, list) and 0 < len(rows) <= LIMIT, "reply")
    refs = {n: uuid.uuid4().hex for n in range(1, len(rows) + 1)}
    result = []
    for pos, entry in enumerate(rows, 1):
        ensure(isinstance(entry, dict) and set(entry) <= {*FIELDS, "after"}, "reply")
        deps = entry.get("after", [])
        ensure(isinstance(deps, list) and all(type(n) is int and n in refs for n in deps), "reply")
        result.append(node(dict(entry, id=refs[pos], after=[refs[n] for n in deps])))
    ensure(len(result) + len((base or {}).get("items", [])) <= LIMIT, "limit")
    return dict(items=result, checks=strings(raw["checks"], 20, 600))
