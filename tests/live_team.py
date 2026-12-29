"""Opt-in real team run against an isolated CSV example. Never execute generated code."""

import argparse
import ast
import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from workbench import api_profiles, preferences, resources, teams
from workbench.engine import Engine
from workbench.workspace import error_code

GOAL = (
    "Проверка передачи замечаний на искусственном примере CSV. Решаем в два этапа. "
    "Когда reviewFeedback отсутствует, сделай контролируемый черновик. В файле rows.py замени "
    "строго 'return []' на 'return line.split(\",\")' и сразу заверши этот этап через finish. "
    "Да, это пока некорректный разбор кавычек, в отчёте честно назови ограничение. "
    "Только получив reviewFeedback с замечанием, исправь разбор кавычек. Окончательный код "
    "должен содержать ровно import csv и функцию parse(line) с return next(csv.reader([line])). "
    "Используй одну операцию в каждом ответе. Заканчивай через finish."
)


def sample(project):
    base = project / "openspec" / "changes" / "parse-record"
    spec = base / "specs" / "records"
    spec.mkdir(parents=True)
    (project / "openspec" / "specs").mkdir()
    (project / "openspec" / "config.yaml").write_text("schema: spec-driven\n", "utf-8")
    (base / ".openspec.yaml").write_text("schema: spec-driven\ncreated: 2026-01-01\n", "utf-8")
    (base / "proposal.md").write_text(
        "## Why\nQuoted fields.\n\n## What Changes\nRead one record.\n\n"
        "## Capabilities\n### New Capabilities\n- `records`: read CSV\n\n"
        "### Modified Capabilities\nNone\n\n## Impact\nOnly a local sample.\n", "utf-8")
    (base / "design.md").write_text("## Context\nCSV\n\n## Decisions\nUse Python csv.\n", "utf-8")
    (base / "tasks.md").write_text(
        "## 1. CSV\n- [ ] 1.1 Handle a quoted comma\n"
        "  - **Основание** — [Read one record](specs/records/spec.md)\n"
        "  - **DoR** — One valid CSV record.\n  - **DoD** — Return two fields.\n", "utf-8")
    (spec / "spec.md").write_text(
        "## ADDED Requirements\n\n### Requirement: Read one record\n"
        "For one valid CSV record parse(line) SHALL return a list of parsed fields.\n\n"
        "#### Scenario: Quoted comma\n- **WHEN** line is `\"a,b\",c`\n"
        "- **THEN** parse(line) returns exactly `[\"a,b\", \"c\"]`\n", "utf-8")
    (project / "rows.py").write_text("def parse(line):\n    return []\n", "utf-8")


def run(base, reviewer, planner, qwen, author):
    start = time.monotonic()
    project, home = base / "sample", base / "profile"
    sample(project)
    home.mkdir()
    variables = api_profiles.take_variables()
    api = planner or reviewer == "api"
    url = os.environ.pop("STOLZ_PILOT_URL") if api else None
    model = os.environ.pop("STOLZ_PILOT_MODEL") if api else None
    root = str(project)
    (home / "policy.json").write_text(json.dumps(dict(
        maxSteps=18, maxWorkers=1, turnSeconds=240, allowedRoots=[root],
        apiAllowed={root: [url] if url else []}, agentAllowed={root: ["codex", "qwen"]},
    )), "utf-8")
    app = Engine(home, api_variables=variables)
    try:
        roles = {}
        for role, name in (("primary", author), ("reviewer", reviewer), ("planner", "api" if planner else "off")):
            if name == "off":
                continue
            if name == "api":
                row = app.api_steps.handle("api-save", dict(
                    name=role, roots=[root], protocol="chat", base=url, model=model,
                    auth="env", variable="STOLZ_API_KEY_PILOT",
                ))
                roles[role] = dict(connection="api", profile=row["id"], profileRevision=1)
            elif name == "gigacode":
                roles[role] = dict(connection="gigacode")
            else:
                report = app.providers.adapters[name].catalog()
                choice = dict(id="gpt-6-astra", effort="xhigh") if name == "codex" else (
                    dict(id=qwen) if qwen else {})
                roles[role] = dict(connection=name, model=choice, agentProfile=report["profile"])
        t = teams.handle(app, "team-save", dict(
            name="CSV", revision=0, approved=True, roots=[root], roles=roles))["items"][0]
        info = preferences.describe(home, root)
        task = app.submit(dict(
            settingsRevision=0, projectKey=info["key"], policyVersion=info["policy"], connectionId=author,
            team=dict(id=t["id"], revision=t["revision"]), root=root, change="parse-record",
            mode="code", split="manual", write=["rows.py"], goal=GOAL if reviewer != "off" else (
                "Исправь разбор строки CSV в rows.py. Итоговый файл должен содержать ровно "
                "import csv и функцию parse(line) с return next(csv.reader([line])). Заверши через finish."
            ),
        ))
        sid, returned, original = None, False, None
        for stage in range(9):
            app.drive(task)
            row = app.store.get(task)
            sid = sid or row.get("session")
            step = row.get("reviewStep") or {}
            returned |= step.get("state") == "returned"
            original = original or step.get("version")
            print(json.dumps(dict(stage=stage, state=row["state"], steps=row["steps"], role=(row.get("turn") or {}).get("role"),
                                  review=step.get("state"), sameSession=bool(sid and row["session"] == sid),
                                  checked=row.get("appliedModels", {}).get("primary", {}).get("effort"),
                                  reason=error_code(row["reason"]) if row.get("reason") else None)), flush=True)
            if row["state"] != "queued":
                break
        expected = ast.parse("import csv\ndef parse(line):\n    return next(csv.reader([line]))\n")
        checks = dict(session=bool(sid and sid == row["session"]),
                      repair=reviewer == "off" or (returned and original != step.get("version")),
                      accepted=reviewer == "off" or step.get("state") == "accepted",
                      planned=not planner or (row.get("teamPlan") or {}).get("state") == "ready",
                      proof=bool(row["proofs"]) and row["state"] in ("review", "done"),
                      csv=ast.dump(ast.parse((project / "rows.py").read_text("utf-8"))) == ast.dump(expected))
        print(json.dumps(dict(elapsed=round(time.monotonic()-start, 1), **checks)), flush=True)
        return 0 if all(checks.values()) else 1
    finally:
        app.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-synthetic", action="store_true", required=True)
    parser.add_argument("--author", choices=["gigacode", "codex", "qwen"], required=True)
    parser.add_argument("--reviewer", choices=["gigacode", "codex", "qwen", "api", "off"], required=True)
    parser.add_argument("--qwen-model")
    parser.add_argument("--planner-api", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="stolz-team-") as directory:
        base = Path(directory).resolve()
        with patch.object(resources, "DIRECTORY", base / "claims"):
            return run(base, args.reviewer, args.planner_api, args.qwen_model, args.author)


if __name__ == "__main__":
    raise SystemExit(main())
