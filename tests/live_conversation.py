"""Opt-in live GigaCode check in a new empty directory. Only synthetic messages."""

import argparse
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from workbench import conversation, preferences, resources
from workbench.engine import Engine
from workbench.workspace import error_code


def run(base, direct):
    directory, home = base / "demo", base / "profile"
    directory.mkdir()
    home.mkdir()
    (home / "policy.json").write_text(json.dumps(dict(
        maxSteps=8, maxRestarts=1, turnSeconds=100,
        # Native tools run as this user, so they cannot claim a path sandbox.
        **({} if direct else {"allowedRoots": [str(directory)]}),
    )), "utf-8")
    app = Engine(home)
    try:
        info = preferences.describe(home, str(directory))
        key = app.submit(dict(
            settingsRevision=0, projectKey=info["key"], policyVersion=info["policy"],
            trust=info["key"] if direct else None,
            root=str(directory), mode="agent" if direct else "analysis",
            route="auto" if direct else "cli", connectionId="gigacode",
            reviewer=dict(enabled=direct, rounds=2, model="inherit"),
            goal=(
                "Учебный диалог. Никаких действий на компьютере, инструментов, чтения файлов "
                "или команд. Условные цены по дням: вчера 17, сегодня 24. "
                "Назови цену за вчера. Ответь только соответствующим числом."
            ),
        ))
        sid = None
        for phase, expected in enumerate(("17", "24"), 1):
            app.drive(key)
            t = app.store.get(key)
            ok = (
                t["state"] in ("review", "done") and t.get("withoutSpec")
                and t["session"] and (phase == 1 or t["session"] == sid)
                and expected in t["result"] and not t.get("reviewStep")
                and not t.get("modified") and not conversation.pending(app.store, t)
            )
            print(json.dumps(dict(
                phase=phase, route=t["route"], state=t["state"], session=bool(t["session"]),
                answered=expected in t["result"], resumed=bool(sid and sid == t["session"]),
                archived=bool(app.store.result_page(key)["items"]),
                revision=t["revision"], reviewed=bool(t.get("reviewStep")),
                error=error_code(t["reason"]) if t["state"] == "blocked" else None,
            )), flush=True)
            if not ok:
                return 1
            if phase == 1:
                sid = t["session"]
                app.close()
                app = Engine(home)
                conversation.enqueue(app, dict(id=key, revision=t["revision"],
                                                text="А сегодня?", token="next-day-example"))
        return 0 if app.store.result_page(key)["items"] else 1
    finally:
        app.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-synthetic", action="store_true", required=True)
    parser.add_argument("--trusted-auto", action="store_true",
                        help="Use GigaCode's direct tools with the permissions of this process.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="stolz-conversation-") as directory:
        base = Path(directory).resolve()
        with patch.object(resources, "DIRECTORY", base / "claims"):
            raise SystemExit(run(base, args.trusted_auto))
