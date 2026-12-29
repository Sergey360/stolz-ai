"""Optional live test. The operator explicitly chooses to send an artificial project."""

import argparse
import json
import sys
import tempfile
from pathlib import Path

from tests.project import fixture
from workbench.engine import Engine
from workbench.paths import digest


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--send-synthetic", action="store_true", required=True)
    parser.add_argument("--route", default="cli", choices=("cli", "acp"))
    parser.add_argument("--stages", action="store_true")
    parser.add_argument("--allow-cli-recovery", action="store_true")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="stolz-live-") as directory:
        base = Path(directory).resolve()
        project, home = base / "demo", base / "state"
        change = fixture(project, 2 if options.stages else 1)
        targets = ["fees.py"]
        if options.stages:
            targets.append("retail.py")
            (project / "retail.py").write_text(
                "def price(x):\n    return int(x)\n", "utf-8"
            )
            task_list = change / "tasks.md"
            plan = task_list.read_text("utf-8")
            for i, name in enumerate(targets, 1):
                plan = plan.replace(
                    f"Check region {i} rounding",
                    f"Region {i} in {name} replace int(x) with round(x)",
                )
            task_list.write_text(
                plan.replace(
                    "  - **DoR** — OpenSpec.current\n  - **DoD** — Confirm observed value for region 2.",
                    "  - **DoR** — 1.1\n  - **DoD** — Confirm observed value for region 2.",
                ),
                "utf-8",
            )
        app = Engine(home)
        try:
            python = Path(sys.executable).resolve()
            rule = dict(
                argv=[
                    str(python),
                    "-IB",
                    str(Path(__file__).with_name("rounding_observer.py").resolve()),
                ],
                sha256=digest(python.read_bytes()),
            )
            (home / "policy.json").write_text(
                json.dumps(
                    dict(
                        maxSteps=22 if options.stages else 9,
                        maxRestarts=1,
                        turnSeconds=110,
                        checks={"rounding": rule},
                        requiredCheck="rounding",
                        allowedRoots=[str(project)],
                    )
                ),
                "utf-8",
            )
            key = app.submit(
                dict(
                    root=str(project),
                    goal="In the authorized file for each region replace int(x) with round(x) in price. "
                    "Keep other text unchanged. Read the file first. After saving, finish with a short summary.",
                    mode="code",
                    route=options.route,
                    change="add-prices",
                    write=targets,
                    split="auto" if options.stages else "manual",
                )
            )
            recovered = False
            for _ in range(6):
                current = app.store.get(key)
                if (
                    current.get("acpUnavailable")
                    and options.allow_cli_recovery
                    and not recovered
                ):
                    app.control(
                        key,
                        "useCli",
                        revision=current["revision"],
                        expected=current["generation"],
                    )
                    recovered = True
                if app.store.get(key)["state"] != "queued":
                    break
                app.drive(key)
            task = app.store.get(key)
            proof = (task["proofs"] or [{}])[-1]
            observed = len(proof.get("criteria", {}))
            # The current content of an allowed small target is already in the first prompt.
            # Saving it and finishing in two turns is a valid continuation.
            items = (task.get("plan") or {}).get("items", [])
            if options.stages:
                observed = sum(
                    len(item["evidence"])
                    for item in items
                    if item["state"] == "verified"
                )
            turns = [
                row.get("dialog", {}).get("session_turns", 0) for row in items
            ] or [task.get("session_turns", 0)]
            accepted = (
                task["state"] == "done"
                and observed == len(targets)
                and min(turns) >= 2
                and len(task.get("used_sessions", [])) == len(targets)
                and (
                    not options.stages
                    or task["plan"]["status"] == "integrated"
                    and len(items) == 2
                    and items[1]["after"] == [items[0]["id"]]
                )
            )
            print(
                json.dumps(
                    dict(
                        route=task["route"],
                        recovered=recovered,
                        state=task["state"],
                        steps=task["steps"],
                        sessions=len(task.get("used_sessions", [])),
                        turns=turns,
                        checks=proof.get("checks", []),
                        observations=observed,
                        accepted=accepted,
                        login=app.login,
                    ),
                    ensure_ascii=False,
                )
            )
            if not accepted:
                from workbench.workspace import error_code

                print(error_code(task["reason"]) if task["reason"] else "not-accepted")
                return 1
        finally:
            app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
