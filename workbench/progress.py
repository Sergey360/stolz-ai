"""Owner-only OpenSpec checkboxes. Proofs survive failure or loss of the acknowledgement."""

import time
import uuid
from pathlib import Path

from . import conversation, planning, resources, scope
from .giga import wire
from .operations import check_snapshot, snapshot
from .paths import Block, clean, commit, digest, read, reconcile_backup, stamp, target
from .profile import instructions, spec_text, validate


def allowed(t, policy):
    source = (t.get("feature") or {}).get("source", t["root"])
    return (
        source in policy.get("progressRoots", [])
        and t["mode"] in ("code", "agent")
        and not {"progress", "write"}.intersection(policy["disabled"])
        and t.get("semanticSpec")
        and not t.get("released")
    )


def evidence(t, book):
    """List evidence by obligation. A checkmark never contributes to this map."""
    if not t.get("scopeChoice") or t["scopeChoice"].get("version") != book["version"]:
        return {}
    result = {}
    for entry in (t.get("plan") or {}).get("items", []):
        if entry["state"] != "verified":
            continue
        for key, proof in entry.get("evidence", {}).items():
            if proof["snapshot"] == entry["candidate"]["snapshot"]:
                result[key] = dict(proof, node=entry["id"])
    if not t.get("focus") and t["proofs"]:
        receipt = t["proofs"][-1]
        for key, proof in receipt.get("criteria", {}).items():
            if proof["snapshot"] == receipt["snapshot"]:
                result.setdefault(key, dict(proof, node=""))
    return result


def confirmed(t, book, evidence_map):
    obligations = planning.obligations(t, book)
    verified = set()
    for task in t["scopeChoice"]["tasks"]:
        required = {
            key for key, condition in obligations.items() if task in condition["tasks"]
        }
        if required and required.issubset(evidence_map):
            verified.add(task)
    return verified


def done(app, t, op, outcome):
    t.pop("syncIntent")
    note = dict(
        task=op["task"],
        request=op["request"],
        fingerprint=op["fingerprint"],
        at=time.time(),
        snapshot=op["snapshot"],
        outcome=outcome,
        before=op["before"],
        after=op["after"] if outcome == "marked" else op["before"],
    )
    t.setdefault("syncHistory", []).append(note)
    t["generation"] += 1
    t["progressMarks"][op["task"]] = outcome == "marked"
    app.store.save(
        t,
        "progress",
        "Пункт OpenSpec отмечен"
        if outcome == "marked"
        else "Проверка сохранена. Отметка не применена.",
    )
    return note


def version(app, data):
    t = app.store.get(data["id"])
    if (
        t["state"] != "done"
        or t.get("released")
        or t["id"] in app.active
        or t.get("focus")
        or t["revision"] != data.get("revision")
        or t["generation"] != data.get("generation")
        or conversation.pending(app.store, t)
        or not t["proofs"]
        or data.get("snapshot") != t["proofs"][-1]["snapshot"]
        or snapshot(t) != data.get("snapshot")
    ):
        raise Block("Для отметки нужен принятый актуальный результат")
    return t


def synchronize(app, data):
    """Grant a single exact edit after validation. A lost intent is inspected, never resent."""
    app.authorize()
    request = clean(data["request"], 96)
    fingerprint = digest(wire(data))
    with app.store.mutex:
        t = app.store.get(data["id"])
        for row in t.get("syncHistory", []):
            if row["request"] == request:
                if row["fingerprint"] != fingerprint:
                    raise Block("Этот ключ уже относится к другой отметке")
                return row
        t = version(app, data)
        policy, _ = validate(app.home, t, "write")
        if data.get("confirmed") is not True or not allowed(t, policy):
            raise Block(
                "Для записи отметок нужен разрешённый проект и явное подтверждение"
            )
        if bool(t.get("syncIntent")) != (data.get("inspect") is True):
            raise Block("Проверьте состояние последней отметки без повторной записи")
        locks = resources.acquire(t, app.home, hold=True)
        if not locks:
            raise Block("Рабочее дерево занято")
    keep = False
    try:
        label = scope.task_label(t)
        path = target(t, label)
        if t.get("syncIntent"):
            keep = True
            with app.store.mutex:
                t = version(app, data)
                op = t["syncIntent"]
                if data.get("task") != op["task"] or data.get("intent") != op["nonce"]:
                    raise Block("Сверка относится к другому пункту")
                validate(app.home, t, "write")
                reconcile_backup(path, op)
                observed = stamp(read(path))
                if observed not in (op["before"], op["after"]):
                    raise Block(
                        "У файла есть другие изменения. Сверьте обе версии вручную."
                    )
                out = done(
                    app, t, op, "marked" if observed == op["after"] else "unchanged"
                )
                keep = False
                return out
        # The external validator may take several seconds. Other projects stay responsive.
        scope.spec_gate(t, app.authorize)
        with app.store.mutex:
            app.authorize()
            t = version(app, data)
            validate(app.home, t, "write")
            local = instructions(Path(t["root"]), [label])
            if (
                not {k: digest(v) for k, v in local.items()}.items()
                <= t["rules"].items()
            ):
                raise Block(
                    "Для tasks.md действуют отдельные правила. Обновите отметку по правилам проекта."
                )
            check_snapshot(t)
            documents = spec_text(t)
            book = scope.index(t, documents)
            scope.check_version(t, book)
            key = data["task"]
            if (
                book["files"] != data.get("files")
                or key not in confirmed(t, book, evidence(t, book))
                or book["tasks"][key]["done"]
            ):
                raise Block("Пункт изменился, уже отмечен или подтверждён не полностью")
            source = documents[label]
            hit = next(
                (
                    m
                    for m in scope.matches(scope.WORK, source)
                    if source.count("\n", 0, m.start()) + 1
                    == book["tasks"][key]["line"]
                ),
                None,
            )
            if not hit or hit[1] != " ":
                raise Block("Ссылка на пункт устарела")
            pos = hit.start(1)
            changed = source[:pos] + "x" + source[pos + 1 :]
            op = dict(
                nonce=uuid.uuid4().hex,
                task=key,
                before=digest(source),
                after=digest(changed),
                request=request,
                fingerprint=fingerprint,
                snapshot=data["snapshot"],
            )
            t.update(syncIntent=op, generation=t["generation"] + 1)
            keep = True
            app.store.save(t, "intent", "Подготовлена одна отметка в tasks.md")
            commit(path, op["before"], changed, op["nonce"])
            out = done(app, t, op, "marked")
            keep = False
            return out
    finally:
        resources.release(locks, keep=keep)
