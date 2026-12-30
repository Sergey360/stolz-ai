"""Durable, single-owner pipeline steps. A step never owns a worker or CLI itself."""

import time
import uuid

from .paths import Block

TRANSITIONS = {
    "ready": {"sending", "held"},
    "sending": {"accepted", "returned", "held"},
    "held": {"manual"},
}


def address(task):
    return dict(
        root=task["id"],
        node=task.get("focus", ""),
        revision=task["revision"],
    )


def create(task, kind, assignment, snapshot, version, previous=None):
    """Snapshot identifies a particular verified attempt. Version identifies its inputs."""
    target = address(task)
    attempts = []
    if previous and previous["address"] == target and previous["kind"] == kind:
        if previous["state"] not in ("returned", "accepted", "manual"):
            raise Block("Предыдущий шаг ещё не закрыт")
        if previous["state"] == "returned":
            attempts = [*previous["attempts"], receipt(previous)]
    return dict(
        id=uuid.uuid4().hex,
        kind=kind,
        address=target,
        assignment=assignment,
        snapshot=snapshot,
        version=version,
        round=len(attempts) + 1,
        state="ready",
        attempts=attempts,
        at=time.time(),
    )


def receipt(step):
    """Only keep bounded decisions when replacing a candidate."""
    return {
        k: step[k]
        for k in (
            "id",
            "kind",
            "state",
            "round",
            "at",
            "version",
            "snapshot",
            "output",
            "model",
            "manual",
            "reviewers",
            "reports",
            "conflict",
            "reason",
        )
        if k in step
    }


def current(step, task, snapshot, *, expected, state):
    if (
        step is None
        or step["id"] != expected
        or step["state"] != state
        or step["address"] != address(task)
        or step["snapshot"] != snapshot
    ):
        raise Block("Шаг или его входы устарели. Откройте актуальную версию.")


def move(step, target, **fields):
    if target not in TRANSITIONS.get(step["state"], ()):
        raise Block("Недопустимый переход шага")
    step.update(state=target, at=time.time(), **fields)


def next_review(step):
    """A claim belongs to exactly one participant. An unclaimed optional slot can be skipped."""
    if (step["state"] not in ("ready", "sending") or not step.get("reports")
            or len(step["reports"]) >= len(step["panel"])):
        raise Block("Нельзя повторить завершённую рецензию")
    step.update(state="ready", at=time.time())


def finish_panel(step, target, output):
    if (target not in ("accepted", "returned") or not step.get("panel")
            or len(step["reports"]) != len(step["panel"])
            or step["state"] not in ("ready", "sending", "held")
            or step["state"] == "held" and not (
                target == "returned" and step.get("conflict") and step.get("manual"))):
        raise Block("Решение по рецензиям недоступно")
    step.pop("reason", None)
    step.update(state=target, at=time.time(), output=output)


def stop_reason(step, remaining, limit):
    if remaining <= 0 or step["round"] > limit:
        return "budget"
    if any(row["version"] == step["version"] for row in step["attempts"]):
        return "unchanged"
    return ""
