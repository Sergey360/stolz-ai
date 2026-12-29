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


def stop_reason(step, remaining, limit):
    if remaining <= 0 or step["round"] > limit:
        return "budget"
    if any(row["version"] == step["version"] for row in step["attempts"]):
        return "unchanged"
    return ""
