"""Build a narrow, versioned input for a read-only evaluation, never a project copy."""

from pathlib import PurePosixPath

from . import packets, questions
from .giga import wire
from .operations import fetch
from .paths import Block, clean, digest, relative
from .review_protocol import review_conditions

MAX_INPUT = 64000
MAX_FILES = 32


def enabled(task):
    return (
        task.get("reviewer", {}).get("enabled", False)
        and task["mode"] in ("code", "agent")
        and not task.get("exerciseKind")
    )


def advance_baseline(task):
    """Only retire changes after a completed review of this exact set."""
    step = task.get("reviewStep") or {}
    if (
        task.get("withoutSpec") is not True or task.get("change") or task.get("scopeChoice")
        or step.get("state") not in ("accepted", "manual")
        or not step.get("paths")
    ):
        return
    try:
        if materials(task) != step["paths"]:
            return
    except Block:
        return
    files = task["reviewFiles"]
    if task["route"] == "auto":
        # A future change of reviewers still needs previously reviewed files, even if
        # several intervening messages changed nothing. Retain only bounded file stamps.
        prior = {**files.get("acceptedPaths", {}), **files["paths"]}
        if len(prior) > MAX_FILES:
            files["truncated"] = True
        else:
            files["acceptedPaths"] = prior
        files["paths"] = {}
    else:
        for record in files["paths"].values():
            record["base"] = record["version"]
        files["reviewed"] = True
        files.pop("recheck", None)


def reopen(task):
    """Prior approvals cannot waive a newly required review, even after a text-only turn."""
    if not enabled(task):
        return []
    files = task.setdefault("reviewFiles", {"paths": {}})
    paths = files["paths"]
    missing = "Недостаточно данных о ранних правках. Начните новую задачу для проверки файлов."
    if files.get("unsafe") or files.get("pending") or files.get("truncated"):
        raise Block(missing)
    if task["route"] == "auto":
        if task.get("steps") and (not files.get("last") or files["last"] != task.get("nativeVersion")):
            raise Block(missing)
        paths = {**files.get("acceptedPaths", {}), **paths}
        files["paths"] = paths
    else:
        for label, version in task["modified"].items():
            if paths.get(label, {}).get("version") == version:
                continue
            edits = [r for r in task.get("diffs", []) if r["path"] == label]
            if not edits or edits[-1]["after"] != version or len(task["diffs"]) >= 40:
                raise Block(missing)
            paths[label] = dict(base=edits[0]["before"], version=version)
        files["recheck"] = True
    if len(paths) > MAX_FILES:
        raise Block(missing)
    return sorted(paths)


def before_turn(task):
    """The transient manifest never enters a task, prompt, event or archive."""
    if not enabled(task):
        return None
    files = task.setdefault("reviewFiles", {"paths": {}})
    before = {}
    anchor = questions.project_version(task, manifest=before)
    if files.get("pending") or files.get("last", anchor) != anchor:
        files["unsafe"] = True
    # Saved by the author intent. If interrupted we cannot prove the whole delta.
    files["pending"] = True
    return before


def permitted(label):
    parts = relative(label)
    name = PurePosixPath(label).name.casefold()
    if (
        any(part.startswith(".") for part in parts)
        or parts[0].casefold() == "openspec"
        or name in {"agents.md", "gigacode.md", "skill.md", "policy.json"}
        or name.startswith("decision_policy")
    ):
        raise Block("Файл вне области рецензии")
    clean(label, 640)


def after_turn(task, before):
    if before is None:
        return
    files = task["reviewFiles"]
    after = {}
    files["last"] = questions.project_version(task, manifest=after)
    files.pop("pending", None)
    for name in before.keys() | after.keys():
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        try:
            permitted(name)
        except Block:
            files["unsafe"] = True
            continue
        # A text-only reviewer cannot evaluate link, mode or deletion semantics.
        if (
            not new
            or not new[2]
            or (old and (not old[2] or old[0] != new[0]))
            or len(files["paths"]) >= MAX_FILES
            and name not in files["paths"]
        ):
            files["unsafe"] = True
            continue
        item = files["paths"].setdefault(name, {"base": old[1] if old else None})
        item["version"] = new[1]
        if item["base"] == new[1]:
            files["paths"].pop(name)


def materials(task):
    """Content version excludes author prose, order of writes and test timestamps."""
    if task["route"] == "auto":
        files = task.get("reviewFiles") or {}
        paths = files.get("paths", {})
        if (
            not files.get("last")
            or files.get("pending")
            or files.get("unsafe")
            or files.get("last") != task.get("nativeVersion")
        ):
            raise Block("Не подтверждён полный состав правок для рецензии")
        return {k: v["version"] for k, v in paths.items()}
    files = task.get("reviewFiles") or {}
    paths = files.get("paths", {})
    if (
        files.get("unsafe")
        or {k: v["version"] for k, v in paths.items()} != task["modified"]
    ):
        raise Block("Не подтверждена последовательность правок для рецензии")
    return {k: v["version"] for k, v in paths.items()
            if files.get("recheck") or v["base"] != v["version"]}


def content_version(paths):
    return digest(wire(sorted(paths.items())))


def build(task, proof, paths):
    conditions = review_conditions(task, proof)
    if not paths or len(paths) > MAX_FILES or not conditions:
        raise Block("Не определена область рецензии кода")
    if materials(task) != paths:
        raise Block("Материалы рецензии изменились")
    # Explicit projection: no goals, dependency summaries, decisions or private notes.
    spec = {"scenarios": []} if task.get("withoutSpec") else packets.select(task, "reviewer")
    request = {
        "scenarios": spec["scenarios"],
        "conditions": [
            {
                "id": c["id"],
                "name": c["name"],
                "requirement": c["requirement"],
                "criteria": c["criteria"],
                "platform": c["platform"],
                "observed": c["id"] in proof.get("criteria", {}),
            }
            for c in conditions
        ],
        "checks": proof["checks"],
        "files": [],
    }
    remaining = MAX_INPUT - len(wire(request))
    for label, version in sorted(paths.items()):
        permitted(label)
        text = fetch(task, label)
        if not text or len(text) > remaining or digest(text) != version:
            raise Block("Материал рецензии недоступен, изменился или превышает предел")
        item = {"path": label, "text": text}
        if task["route"] == "auto":
            item["created"] = task["reviewFiles"]["paths"][label]["base"] is None
        else:
            # Include a bounded trace when available. The full current file is mandatory.
            changes = [r for r in task.get("diffs", []) if r["path"] == label]
            if changes and changes[-1]["after"] == version:
                last = changes[-1]["diff"]
                if 0 < len(last) < 18000 and len(last) + len(text) < remaining:
                    item["lastEdit"] = last
        remaining -= len(wire(item))
        request["files"].append(item)
    return clean(wire(request), MAX_INPUT)
