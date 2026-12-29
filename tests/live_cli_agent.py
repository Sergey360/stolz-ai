"""Opt-in end-to-end CLI check. Only a temporary project and a synthetic question."""

import argparse
import json
import platform
import tempfile
from pathlib import Path
from unittest.mock import patch

from tests.project import fixture
from workbench import preferences, providers, resources
from workbench.engine import Engine
from workbench.workspace import error_code


def report(**info):
    print(json.dumps(info, ensure_ascii=False), flush=True)


def run(base, key, model, effort):
    project, home = base / "demo", base / "profile"
    fixture(project)
    home.mkdir()
    (home / "policy.json").write_text(json.dumps(dict(
        maxSteps=12, maxWorkers=1, rotateAfter=1, turnSeconds=180,
    )), "utf-8")
    app = Engine(home)
    try:
        diagnostic = app.providers.resolve(dict(route="cli", connectionId=key)).catalog()
        grant = diagnostic["profile"]
        report(platform=platform.system(), provider=key, version=grant["version"],
               authenticated=True, catalog=len(diagnostic["models"]))
        if effort and not model:
            raise ValueError("An explicit effort requires an explicit model")
        primary = dict(id=model) if model else {}
        if effort:
            primary["effort"] = effort
        values = dict(connectionId=key, agentProfile=grant,
                      reviewer=dict(enabled=True, model="inherit", rounds=2),
                      models=dict(primary=primary, delegate="inherit"))
        prefs = preferences.update(app.store, dict(revision=0, values=values))
        lookup = preferences.describe(home, str(project))
        task = app.submit(dict(
            settingsRevision=prefs["revision"], projectKey=lookup["key"],
            policyVersion=lookup["policy"], connectionId=key,
            root=str(project), change="add-prices", mode="code", split="manual",
            write=["fees.py"], required=["round(x)"],
            goal=(
                "Учебная проверка в пустом проекте. Сначала обязательно спроси одним "
                "действием ask с полем text, какое выражение вернуть в price(x). "
                "После ответа из decisions примени его в fees.py. Используй ровно одну "
                "операцию за ход, сначала read при необходимости, затем replace и finish. "
                "Укажи результат price(1.6). Если ответ уже есть, повторно не спрашивай."
            ),
        ))
        sid = None
        for stage in range(6):
            app.drive(task)
            t = app.store.get(task)
            step = t.get("reviewStep") or {}
            report(stage=stage, state=t["state"], steps=t["steps"], session=bool(t.get("session")),
                   sameSession=bool(sid and sid == t["session"]), question=bool(t.get("question")),
                   review=step.get("state"), role=t.get("turn", {}).get("role"),
                   phase=t.get("turn", {}).get("phase"), measured=t.get("window", {}).get("status"),
                   reason=error_code(t["reason"]) if t["reason"] else None)
            if stage == 0:
                if not t.get("question") or not t.get("session"):
                    return 1
                sid = t["session"]
                app.close()
                app = Engine(home)
                app.control(task, "answer", [{"text": "Используй return round(x)"}],
                            t["revision"], t["question"]["id"])
                continue
            if sid != t["session"]:
                return 1
            if t["state"] != "queued":
                break
        checks = dict(
            changed="fees.py" in t["modified"], verified=bool(t["proofs"]),
            accepted=step.get("state") == "accepted", resumed=t["session"] == sid,
            completed=t["state"] in ("review", "done"),
            distinct=app.store.db.execute(
                "SELECT COUNT(DISTINCT stamp) FROM session_owners WHERE id=?", (task,)
            ).fetchone()[0] >= 2,
        )
        checks["matched"] = all(
            all(t.get("appliedModels", {}).get(role, {}).get(k) == v for k, v in primary.items())
            for role in ("primary", "reviewer")
        )
        report(explicitModel=bool(model), **checks)
        return 0 if all(checks.values()) else 1
    finally:
        app.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-synthetic", action="store_true", required=True)
    parser.add_argument("--agent", choices=tuple(providers.EXTERNAL), required=True)
    parser.add_argument("--model")
    parser.add_argument("--effort")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="stolz-live-") as directory:
        base = Path(directory).resolve()
        with patch.object(resources, "DIRECTORY", base / "claims"):
            return run(base, args.agent, args.model, args.effort)


if __name__ == "__main__":
    raise SystemExit(main())
