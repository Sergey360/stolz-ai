"""Read-only, bounded evidence for task decisions. No native tools for the responder."""

import difflib
import re
from pathlib import Path

from . import features, memo
from .giga import wire
from .paths import (
    MAX_FILE,
    PRIVATE,
    Block,
    clean,
    component,
    digest,
    folder,
    identity,
    inventory,
    link,
    read,
    relative,
    stamp,
)
from .profile import policy, project, validate
from .runner import Retry

PREFERENCES = "DECISION_POLICY.md"
ACTIONS = {
    "list": "list",
    "read": "read",
    "search": "search",
    "history": "status",
    "diff": "status",
    "branch": "status",
}
MAX_REQUESTS = 6


def _policies(home, root):
    result = {}
    for key, base in (("owner", home), ("project", root)):
        text = read(base / PREFERENCES)
        if text is not None:
            if memo.SENSITIVE.search(text):
                raise Block("В DECISION_POLICY.md обнаружены признаки секрета")
            result[key] = clean(text, 12000)
    return result


def _library(home, path):
    root = project(home, path)
    for part in root.parts[1:]:
        component(part)
    if root in Path.home().parents or root == Path.home():
        raise Block("Выберите отдельный каталог документов")
    return root


def configure(home, root, data, p):
    values = data.get("libraries", [])
    if not isinstance(values, list) or len(values) > 5:
        raise Block("Можно подключить до пяти папок для чтения")
    if data.get("answerBy") != "agent":
        if values:
            raise Block("Подключаемые материалы доступны только для субагента")
        return None
    if values and "research" in p["disabled"]:
        raise Block("Дополнительное чтение запрещено локальной политикой")
    preferences = _policies(home, root)
    folders = {}
    seen = {root}
    for path in values:
        source = _library(home, path)
        if source in seen or root.is_relative_to(source):
            raise Block("Выберите отдельную папку, не содержащую проект")
        seen.add(source)
        folders[f"lib{len(folders) + 1}"] = dict(
            path=str(source), identity=identity(source), name=clean(source.name, 240)
        )
    return dict(
        preferences={k: stamp(v) for k, v in preferences.items()}, libraries=folders
    )


def preferences(home, t):
    cfg = t.get("consultation")
    if not cfg:  # Existing tasks never acquire new implicit sources.
        return {}
    values = _policies(home, Path(t["root"]))
    if {k: stamp(v) for k, v in values.items()} != cfg["preferences"]:
        raise Block(
            "Изменился DECISION_POLICY.md. Ответьте вручную или создайте новую задачу."
        )
    return values


def _roots(home, t):
    root = folder(t["root"])
    if identity(root) != t["root_id"]:
        raise Block("Рабочая папка была заменена")
    result = {"project": root}
    for key, entry in (t.get("consultation") or {}).get("libraries", {}).items():
        value = _library(home, entry["path"])
        if identity(value) != entry["identity"]:
            raise Block("Подключённая папка была заменена")
        result[key] = value
    return result


def _label(label):
    parts = relative(label)
    if any(s.startswith(".") or s.casefold() == PREFERENCES.lower() for s in parts):
        raise Block("Закрытый файл недоступен для исследования")
    return clean(label, 640)


def _file(root, label):
    path = root.joinpath(*relative(_label(label)))
    if not path.parent.is_dir():
        raise Block("Каталог документа недоступен")
    folder(str(path.parent))
    text = read(path)
    if text and (PRIVATE.search(text) or memo.SENSITIVE.search(text)):
        raise Block("Материал исключён фильтром чувствительных данных")
    return text


def _names(root, check, prefix=""):
    if not isinstance(prefix, str) or len(prefix) > 400:
        raise Block("Некорректная папка для поиска")
    if prefix:
        for part in prefix.split("/"):
            component(part)
            if part.startswith("."):
                raise Block("Скрытые папки закрыты")
    candidates = inventory(root, prefix, limit=401)
    names = []
    for i, label in enumerate(candidates[:400]):
        if i % 16 == 0:
            check()
        try:
            names.append(_label(label))
        except Block:
            continue
    return names, len(candidates) > 400


def _git(t, root, *args, check):
    # No repository discovery in parent directories or arbitrary gitdir pointers.
    check()
    dot = root / ".git"
    if not dot.exists() or link(dot.lstat()):
        raise Block("Нет локальной истории Git")
    if not dot.is_dir():
        if not t.get("feature") or root != Path(t["root"]):
            raise Block("Неизвестная привязка рабочей папки Git")
        features.bound(t["feature"], root, full=False)
    else:
        folder(str(dot))
    return features.git(
        root,
        "--no-pager",
        "--literal-pathspecs",
        "-c",
        "log.showSignature=false",
        "-c",
        "protocol.allow=never",
        *args,
        check=check,
        seconds=8,
    )


def _head(t, root, check):
    head = (
        _git(t, root, "rev-parse", "--verify", "HEAD", check=check)
        .decode("ascii")
        .strip()
    )
    if not features.SHA.fullmatch(head):
        raise Block("Нет подтверждённого HEAD")
    return head


def _baseline(t, root, head, name, check):
    entry = _git(t, root, "ls-tree", "-z", head, "--", name, check=check)
    if not entry:
        return None
    tag, _, label = entry.rstrip(b"\0").partition(b"\t")
    mode, kind, oid = tag.decode("ascii").split()
    if (
        mode not in ("100644", "100755")
        or kind != "blob"
        or not features.SHA.fullmatch(oid)
        or label != name.encode("utf-8")
    ):
        raise Block("Можно сравнить только обычный файл Git")
    raw = _git(t, root, "cat-file", "blob", oid, check=check)
    if len(raw) > MAX_FILE or b"\0" in raw:
        raise Block("Версия Git слишком велика или содержит двоичные данные")
    original = raw.decode("utf-8")
    if PRIVATE.search(original) or memo.SENSITIVE.search(original):
        raise Block("Закрытое содержимое в истории Git")
    return original


def _diff(t, root, name, check):
    head = _head(t, root, check)
    before = _baseline(t, root, head, name, check)
    after = _file(root, name)
    # Git can store LF while the Windows checkout uses CRLF. Compare text for
    # the prompt, but retain the raw fingerprints when validating evidence.
    a = (before or "").replace("\r\n", "\n")
    b = (after or "").replace("\r\n", "\n")
    created = before is None and after is not None
    deleted = before is not None and after is None
    changed = created or deleted or a != b
    if not changed:
        delta = ""
    elif a.rstrip("\n") == b.rstrip("\n") and a != b:
        delta = "Изменилось число переводов строк в конце файла."
    elif max(len(a), len(b)) > 64000 or max(a.count("\n"), b.count("\n")) > 2500:
        delta = "Изменён крупный файл. Запросите нужный фрагмент через read."
    else:
        lines = difflib.unified_diff(
            a.splitlines(), b.splitlines(), fromfile="HEAD", tofile=name, lineterm=""
        )
        delta = "\n".join(lines)
    return dict(head=head, before=stamp(before), after=stamp(after)), dict(
        head=head[:12],
        patch=delta[:3200],
        truncated=len(delta) > 3200,
        changed=changed,
        lineEndingsOnly=before != after and not changed,
        new=created,
        deleted=deleted,
    )


def _history(t, root, name, check):
    head = _head(t, root, check)
    args = [
        "log",
        "-6",
        "--no-decorate",
        "--no-patch",
        "--no-notes",
        "--format=%h %s",
        head,
        "--",
    ]
    if name:
        args.append(_label(name))
    text = _git(t, root, *args, check=check).decode("utf-8", "replace")
    return dict(head=head, log=digest(text)), dict(
        head=head[:12], entries=memo.public(text, 1200)
    )


def _query(t, root, q, check):
    op = q["op"]
    name = q.get("path", "")
    if op == "branch":
        head = _head(t, root, check)
        name = (
            _git(t, root, "rev-parse", "--abbrev-ref", "HEAD", check=check)
            .decode("utf-8")
            .strip()
        )
        return head, dict(branch=clean(name, 512), head=head[:12])
    if op == "history":
        return _history(t, root, name, check)
    if op == "diff":
        return _diff(t, root, _label(name), check)
    if op == "read":
        offset = q.get("offset", 0)
        if type(offset) is not int or not 0 <= offset <= MAX_FILE:
            raise Block("Неверное смещение чтения")
        raw = _file(root, name)
        if raw is None:
            return stamp(raw), dict(missing=True)
        return stamp(raw), dict(
            text=raw[offset : offset + 4000], offset=offset, total=len(raw)
        )
    prefix = q.get("prefix", "")
    names, truncated = _names(root, check, prefix)
    if op == "list":
        return digest(wire(names)), dict(
            files=names[:60], limited=truncated or len(names) > 60
        )
    query = clean(q.get("query"), 160).casefold()
    matches, scope = [], []
    budget = 3_000_000
    for index, name in enumerate(names):
        if index % 8 == 0:
            check()
        try:
            text = _file(root, name)
        except (OSError, Block):
            continue
        if not text:
            continue
        budget -= len(text)
        scope.append((name, stamp(text)))
        for number, line in enumerate(text.splitlines(), 1):
            if query in line.casefold():
                matches.append([name, number, line[:200]])
                if len(matches) == 10:
                    break
        if budget <= 0 or len(matches) == 10:
            break
    return digest(wire([names, scope])), dict(
        matches=matches,
        limited=budget <= 0 or len(matches) == 10 or truncated,
    )


def _allowed(p, req):
    if (
        not isinstance(req, dict)
        or not isinstance(req.get("op"), str)
        or req["op"] not in ACTIONS
    ):
        raise Block("Недопустимый запрос исследования")
    op = req["op"]
    fields = {
        "list": {"prefix"},
        "read": {"path", "offset"},
        "search": {"query", "prefix"},
        "history": {"path"},
        "diff": {"path"},
        "branch": set(),
    }[op]
    if set(req) - {"op", "source"} - fields or any(
        not isinstance(v, str) for k, v in req.items() if k != "offset"
    ):
        raise Block("Проверьте параметры исследования")
    if {"research", "read", ACTIONS[op], op}.intersection(p["disabled"]):
        raise Block("Это чтение запрещено локальной политикой")
    clean(wire(req), 1200)
    if memo.SENSITIVE.search(wire(req)):
        raise Block("Исследовательский запрос содержит чувствительные данные")


def inspect(home, t, request, check):
    check()
    p, version = policy(home)
    if version != t["policy"]:
        raise Block("Изменились права чтения")
    _allowed(p, request)
    root = _roots(home, t).get(request.get("source", "project"))
    if root is None:
        raise Block("Источник не подключён к этой задаче")
    basis, value = _query(t, root, request, check)
    check()
    if len(wire(value)) > 9000:
        raise Block("Слишком большой результат чтения. Уточните папку или запрос.")
    clean(wire(value), 9000)
    return digest(wire([basis, value])), value


def validate_receipt(home, t, check):
    """Receipts expire when the primary prompt has consumed this decision."""
    if "pendingSources" not in t:
        return
    check()
    preferences(home, t)
    _roots(home, t)
    for entry in t["pendingSources"]:
        if inspect(home, t, entry["query"], check)[0] != entry["stamp"]:
            raise Block(
                "Изменились источники решения. Обновите снимок и пересмотрите выбор."
            )
    check()


def abandon(t):
    if t.pop("pendingSources", None) is not None:
        progress = t.get("progress", {})
        if progress.get("events") and progress["events"][-1]["kind"] == "decision":
            progress["events"].pop()
        if t.get("decisions"):
            t["decisions"].pop()
        if t.get("decisionLog"):
            t["decisionLog"][-1]["withdrawn"] = True
        t["answerVersion"] = None


def consume(t):
    t.pop("pendingSources", None)
    t.pop("answerVersion", None)


class Evidence:
    def __init__(self, home, t, check):
        self.home, self.t, self.check = home, t, check
        p, rules = validate(home, t, "ask")
        self.disabled = set(p["disabled"])
        self.rules = rules
        self.preferences = preferences(home, t)
        self.roots = _roots(home, t)
        self.sources = {
            "goal": "Поручение и требования",
            "question": "Вопрос и пояснения",
            "progress": "Сводка задачи",
        }
        if t["decisions"]:
            self.sources["decisions"] = "Предыдущие решения и уточнения"
        if t["change"]:
            self.sources["change"] = "OpenSpec · " + t["change"]
        if rules:
            self.sources["rules"] = "Правила проекта и выбранные навыки"
        for key in self.preferences:
            self.sources[key + "Policy"] = (
                ("Личный" if key == "owner" else "Проектный") + " " + PREFERENCES
            )
        self.material = {}
        self.branch = None
        self.receipts = []
        self.details = {}
        self.asked = set()
        self.pending = 0
        self.automatic()

    def provide(self, q, *, automatic=False):
        _allowed(dict(disabled=self.disabled), q)
        # Some CLI builds echo the display name. Resolve only a unique match
        # within the explicitly granted set. Never interpret a source as a path.
        original = q.get("source", "project")
        if original not in self.roots:
            matches = [
                k
                for k, p in self.roots.items()
                if k != "project" and p.name == original
            ]
            if len(matches) != 1:
                raise Block("Источник отсутствует или имя неоднозначно")
            q = dict(q, source=matches[0])
        if q.get("source") in self.roots and q.get("source") != "project":
            for name in (q["source"], original):
                prefix = name + "/"
                if q.get("path", "").startswith(prefix):
                    q = dict(q, path=q["path"][len(prefix) :])
                    break
        if not automatic:
            if self.pending >= MAX_REQUESTS:
                raise Block("Исчерпан лимит дополнительных материалов")
            self.pending += 1
        normalized = {"source": "project", **q}
        if q["op"] == "read":
            normalized.setdefault("offset", 0)
        if q["op"] in ("list", "search"):
            normalized.setdefault("prefix", "")
        key = wire(dict(sorted(normalized.items())))
        if key in self.asked:
            raise Block("Субагент повторил запрос материала")
        version, value = inspect(self.home, self.t, q, self.check)
        if automatic and not value.get("changed"):
            return
        # A silent probe of an unchanged target supplied no evidence to the model.
        self.asked.add(key)
        label = q.get("source", "project") + " · " + q["op"]
        if "path" in q or "prefix" in q:
            label += " · " + q.get("path", q.get("prefix", ""))
        if "head" in value:
            label += " · " + value["head"]
        index = "R" + str(len(self.material) + 1)
        self.material[index] = dict(request=q, result=value)
        meta = dict(
            version=version[:12],
            limited=bool(value.get("limited") or value.get("truncated")),
        )
        if q["op"] == "search":
            meta.update(
                query=memo.public(q["query"], 160),
                matches=[dict(path=name, line=n) for name, n, _ in value["matches"]],
            )
        elif q["op"] == "read":
            meta.update(offset=q.get("offset", 0), missing=value.get("missing", False))
        elif q["op"] == "list":
            meta.update(files=value["files"])
        self.details[index] = meta
        self.sources[index] = label
        self.receipts.append(dict(query=q, stamp=version))

    def automatic(self):
        # Prefer observed edits and explicitly named targets. No repository-wide diff.
        if self.disabled.intersection({"research", "status", "read"}):
            return
        t = self.t
        if (self.roots["project"] / ".git").exists() and "branch" not in self.disabled:
            query = dict(op="branch")
            try:
                version, self.branch = inspect(self.home, t, query, self.check)
                self.receipts.append(dict(query=query, stamp=version))
                self.sources["git"] = (
                    "Git · " + self.branch["branch"] + " · " + self.branch["head"]
                )
            except (Block, Retry, OSError, ValueError):
                self.check()
        if "diff" in self.disabled:
            return
        seen = []
        for item in reversed(t.get("progress", {}).get("events", [])):
            if item.get("path"):
                seen.append(item["path"])
        for match in re.findall(r"[\w./-]+\.[\w]{1,12}", wire(t["question"]["items"])):
            seen.append(match)
        candidates = list(dict.fromkeys([*reversed(t["modified"]), *seen, *t["write"]]))
        if (self.roots["project"] / ".git").exists():
            for path in candidates[:4]:
                try:
                    self.provide(dict(op="diff", path=path), automatic=True)
                except (Block, OSError, ValueError, Retry):
                    self.check()
        # A controlled edit can also be evidenced outside Git.
        for change in reversed(t.get("diffs", [])):
            path = change["path"]
            if (
                path == "@note"
                or path not in t["modified"]
                or t["modified"][path] != change["after"]
                or any(s["request"].get("path") == path for s in self.material.values())
            ):
                continue
            if len(self.material) >= 4:
                break
            delta = change.get("diff", "")
            if not delta or PRIVATE.search(delta) or memo.SENSITIVE.search(delta):
                continue
            idx = "R" + str(len(self.material) + 1)
            self.material[idx] = dict(
                request=dict(path=path, op="edit"), result=dict(patch=delta[:3200])
            )
            self.sources[idx] = "Правка Stolz AI · " + path

    def inputs(self):
        return dict(
            preferences=self.preferences,
            git=self.branch,
            sources=self.sources,
            materials=self.material,
            folders={
                k: ("Проект" if k == "project" else v.name)
                for k, v in self.roots.items()
            },
            available=[]
            if "research" in self.disabled
            else [
                op
                for op, gate in ACTIONS.items()
                if not {op, gate}.intersection(self.disabled)
            ],
        )

    def bind(self, citations):
        if (
            not isinstance(citations, list)
            or len(citations) > len(self.sources)
            or any(not isinstance(s, str) or s not in self.sources for s in citations)
        ):
            raise Block("Не подтверждён источник ответа субагента")
        self.t["pendingSources"] = self.receipts
        self.t["question"]["evidence"] = dict(
            sources=self.sources,
            cited=list(dict.fromkeys(citations)),
            requests=self.pending,
            materials=self.details,
        )
