"""Run against the lab client only. No installation or existing profile is involved."""

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

from desktop import build, trial
from tests.project import fixture, structured_gate, verify_gate
from tests.test_runtime import agent
from workbench import workspace


def run(binary, output, language):
    with tempfile.TemporaryDirectory(prefix="stolz-removal-") as directory:
        base = Path(directory).resolve()
        target = build.target(sys.platform, build.platform.machine())
        files = build.sources(build.PRODUCTS["workbench"], build.ROOT)
        files.extend(
            (n, build.safe_path(build.ROOT, n))
            for n in ("desktop/__init__.py", "desktop/session.py")
        )
        program, _ = build.package(base, target, binary, [], files)
        output = output / language
        output.mkdir(parents=True)
        with (
            trial.laboratory(base) as (home, key, service),
            structured_gate(),
            verify_gate(),
        ):
            app = service.app
            app.argv = agent("analysis")
            root = base / "Example"
            root.mkdir()
            change = fixture(root, 2)
            staged = app.submit(
                {
                    "root": str(root),
                    "mode": "analysis",
                    "route": "cli",
                    "goal": "Review all prices",
                    "change": "add-prices",
                    "split": "auto",
                }
            )
            app.drive(staged)
            app.drive(staged)
            task = app.store.get(staged)
            if task["state"] != "review" or len(task["plan"]["items"]) != 2:
                raise RuntimeError("Stage fixture: " + task["reason"])
            if language == "en":
                workspace.api(
                    app,
                    "settings",
                    {"values": {"language": "en", "scale": 125}, "revision": 0},
                )
            subprocess.run(
                [
                    str(program),
                    "--home",
                    str(home),
                    "--lab",
                    str(output),
                    "--scenario",
                    "removal",
                ],
                stdin=subprocess.DEVNULL,
                check=True,
                timeout=85,
                cwd=base,
                **trial.hidden(),
            )
            if (
                app.store.cards([key, staged])
                or not (change / "tasks.md").is_file()
                or not (root / "fees.py").is_file()
            ):
                raise AssertionError("Wrong deletion scope")
            print("Native removal", language, "OK")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("binary", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    for lang in ("ru", "en"):
        run(args.binary.resolve(strict=True), args.output.resolve(), lang)
