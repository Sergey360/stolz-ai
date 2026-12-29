"""Run disposable native shell checks with the installed Python interpreter."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from threading import Thread
from unittest.mock import patch

from workbench.engine import Engine
from workbench.server import Server

ROOT = Path(__file__).resolve().parents[1]
POSIX = r"""
set -eu
sh ./stolz --home "$PROFILE" task list --json > "$REPORT"
sh ./stolz --home "$PROFILE" task show "$TASK_ID" --json | "$GIGA_PYTHON" -IB -c 'import json,sys; assert json.load(sys.stdin)["data"]["goal"]=="Чтение"'
sh ./stolz task completion "$SHELL_NAME" > "$COMPLETION"
if [ "$SHELL_NAME" = zsh ]; then
  autoload -Uz compinit
  compinit -D -i
  . "$COMPLETION"
  whence _stolz_complete
else
  . "$COMPLETION"
  COMP_WORDS=(stolz task --req)
  COMP_CWORD=2
  _stolz_complete
  test "${COMPREPLY[0]}" = --request-id
fi
"""
POWERSHELL = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
.\stolz.cmd --home $env:PROFILE task list --json > $env:REPORT
if ($LASTEXITCODE) { exit $LASTEXITCODE }
$result = .\stolz.cmd --home $env:PROFILE task show $env:TASK_ID --json | ConvertFrom-Json
if ($LASTEXITCODE -or $result.data.goal -ne $env:GOAL) { throw 'show' }
"""
FISH = r"""
sh ./stolz task completion fish | source
complete -C 'stolz task --req' | string match -q -- '--request-id*'
or exit 1
sh ./stolz --home "$PROFILE" task list --json > "$REPORT"
"""


def exercise(tmp, srv):
    profile = srv.app.home
    marker = profile / "service.json"
    marker.write_text(json.dumps({"port": srv.server_port, "token": srv.token}), "utf-8")
    marker.chmod(0o600)
    project = tmp / "Проект проверок"
    project.mkdir()
    goal = "Чтение"
    key = srv.app.submit(
        {"root": str(project), "route": "manual", "mode": "analysis", "goal": goal}
    )
    choices = (
        {"pwsh": POWERSHELL} if os.name == "nt" else {"zsh": POSIX, "bash": POSIX, "fish": FISH}
    )
    checked = []
    for name, script in choices.items():
        binary = shutil.which(name)
        if not binary:
            print(name, "unavailable")
            continue
        report = tmp / (name + ".json")
        env = dict(
            os.environ,
            GIGA_PYTHON=sys.executable,
            PROFILE=str(profile),
            TASK_ID=key,
            GOAL=goal,
            REPORT=str(report),
            SHELL_NAME=name,
            COMPLETION=str(tmp / name),
            HOME=str(tmp),
        )
        args = {
            "pwsh": ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"],
            "fish": ["--no-config", "-c"],
            "zsh": ["-f", "-c"],
            "bash": ["--noprofile", "--norc", "-c"],
        }
        subprocess.run([binary, *args[name], script], cwd=ROOT, env=env, check=True, timeout=50)
        payload = json.loads(report.read_bytes())
        assert payload["ok"] and payload["data"]["items"][0]["id"] == key
        checked.append(name)
        print(name, "OK")
    if not checked:
        raise SystemExit("Install a supported shell to run these checks")


def interactive():
    from tests.terminal_console import Console
    from tests.test_terminal import ServiceCase

    count = 0
    s = ServiceCase()
    s.setUp()
    try:
        s.create(goal="Project notes")
        if os.name == "nt":
            pwsh = ["-NoProfile", "-NoLogo", "-NonInteractive", "-Command"]
            choices = [
                (
                    "pwsh",
                    [
                        *pwsh,
                        r'& $env:GIGA_PYTHON -IB -X utf8 run.py --home "$env:STOLZ_TEST_HOME" tui --lang en --no-color; exit $LASTEXITCODE',
                    ],
                    False,
                ),
                (
                    "pwsh",
                    [
                        *pwsh,
                        r'& .\stolz.cmd --home "$env:STOLZ_TEST_HOME" tui --lang en --no-color; exit $LASTEXITCODE',
                    ],
                    True,
                ),
            ]
        else:
            script = 'exec sh ./stolz --home "$STOLZ_TEST_HOME" tui --lang en --no-color'
            choices = [
                ("zsh", ["-f", "-c", script], False),
                ("bash", ["--norc", "--noprofile", "-c", script], False),
                ("fish", ["--no-config", "-c", script], False),
            ]
        for binary, args, batch in choices:
            path = shutil.which(binary)
            if not path:
                print(binary, "unavailable")
                continue
            command = ["--cmd-baseline", path, *args] if batch else [path, *args]
            with Console(
                command,
                env={
                    "GIGA_PYTHON": sys.executable,
                    "STOLZ_TEST_HOME": str(s.home),
                    "HOME": str(s.root),
                },
            ) as term:
                term.expect("Projects", seconds=12)
                term.send("\r")
                term.expect("> Tasks")
                term.send("\r")
                term.expect("Project notes")
                term.expect("Message")
                term.send("\x1b")
                term.expect("> Tasks")
                term.send("\x1b")
                term.expect("> Projects")
                term.send("\x1b")
                code = term.wait()
                assert (code, term.restored()) == (0, True), code
            count += 1
            print(binary, "batch vs cmd baseline" if batch else "direct", "TUI OK")
    finally:
        s.doCleanups()
    if not count:
        raise SystemExit("Install a supported shell to run these checks")


def main():
    if sys.argv[1:] == ["--interactive"]:
        return interactive()
    with tempfile.TemporaryDirectory() as path:
        tmp = Path(path).resolve()
        with patch("workbench.resources.DIRECTORY", tmp / "leases"):
            app = Engine(tmp / "Профиль")
            try:
                with Server(app) as srv:
                    thread = Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05})
                    thread.start()
                    try:
                        exercise(tmp, srv)
                    finally:
                        srv.shutdown()
                        thread.join()
            finally:
                app.close()


if __name__ == "__main__":
    main()
