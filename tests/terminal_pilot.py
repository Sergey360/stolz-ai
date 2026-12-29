"""A disposable keyboard exercise. Never open a personal profile or start an agent."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from workbench import VERSION, preferences, questions, terminal
from workbench.terminal_io import capable

from .test_terminal import ServiceCase


@contextmanager
def exercise(en):
    case = ServiceCase()
    case.setUp()
    try:
        case.store.setting("workspace", {"route": "manual", "connectionId": "manual"})
        key = case.create(goal="Check the terminal" if en else "Проверка терминала")
        task = case.store.get(key)
        questions.pending(
            task,
            questions.normalized(
                [
                    {
                        "question": "Select a season with Space. Press F2 for the next question."
                        if en
                        else "Выберите время года пробелом. Нажмите F2, чтобы перейти ко второму вопросу.",
                        "options": ["Spring", "Autumn"] if en else ["Весна", "Осень"],
                        "multiSelect": True,
                    },
                    {
                        "question": "Paste two lines. Exit with Ctrl+C. On the second run, submit with F6."
                        if en
                        else "Вставьте две строки. Выйдите по Ctrl+C. При втором входе отправьте ответ клавишей F6."
                    },
                ]
            ),
        )
        case.store.save(task, "question", task["reason"])
        address = f"task:{key}::{task['question']['id']}"
        yield case, key, address
    finally:
        case.doCleanups()


def automatic(say):
    """Run isolated processes. Report only fixed step names and non-personal diagnostics."""
    if sys.platform == "darwin" and not shutil.which("zsh"):
        say("Для проверки на Mac нужна zsh.", "The Mac check requires zsh.")
        return False
    root = Path(__file__).resolve().parents[1]
    steps = [
        ("tests", ["unittest", "tests.test_terminal", "tests.test_terminal_ui"]),
        ("task", ["tests.terminal_shells"]),
        ("tui", ["tests.terminal_shells", "--interactive"]),
    ]
    system = ("macOS " + platform.mac_ver()[0]) if sys.platform == "darwin" else sys.platform
    print(
        f"Stolz AI {VERSION} · {system} {platform.machine()} · Python {platform.python_version()}",
        flush=True,
    )
    with tempfile.TemporaryDirectory() as name:
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in {
                "PATH",
                "PATHEXT",
                "SYSTEMROOT",
                "WINDIR",
                "COMSPEC",
                "TERM",
                "LANG",
                "LC_ALL",
                "PROGRAMFILES",
                "PROGRAMFILES(X86)",
                "PROGRAMDATA",
                "SYSTEMDRIVE",
                "PSMODULEPATH",
            }
        }
        env.update(
            HOME=name,
            USERPROFILE=name,
            LOCALAPPDATA=name,
            APPDATA=name,
            TMP=name,
            TEMP=name,
            TMPDIR=name,
            PYTHONUTF8="1",
            PYTHONDONTWRITEBYTECODE="1",
        )
        for stage, arguments in steps:
            print(stage, "…", flush=True)
            try:
                result = subprocess.run(
                    [sys.executable, "-B", "-m", *arguments],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    check=False,
                    env=env,
                    cwd=root,
                    timeout=240,
                )
            except (subprocess.TimeoutExpired, OSError):
                say("Проверка прервана.", "Check interrupted.")
                return False
            if result.returncode:
                # The command is reproducible. Keep paths and raw tracebacks out of the summary.
                print("FAIL", stage, "· python -B -m", " ".join(arguments), flush=True)
                return False
            if stage == "tests":
                count = re.search(rb"Ran (\d+) tests?", result.stderr)
                skipped = re.search(rb"skipped=(\d+)", result.stderr)
                if not count or not int(count[1]):
                    return False
                print(
                    f"OK · tests={int(count[1])} skipped={int(skipped[1]) if skipped else 0}",
                    flush=True,
                )
            else:
                shells = sorted(
                    {
                        word.decode()
                        for word in re.findall(
                            rb"(?m)^(pwsh|zsh|bash|fish) (?:[a-z ]+ TUI )?OK\r?$", result.stdout
                        )
                    }
                )
                if not shells or (sys.platform == "darwin" and "zsh" not in shells):
                    print("FAIL", stage, flush=True)
                    return False
                print("OK ·", ", ".join(shells), flush=True)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lang", choices=["ru", "en"], default="ru")
    parser.add_argument("--no-color", action="store_true")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Run the task, TUI and shell checks before the keyboard exercise",
    )
    args = parser.parse_args()
    en = args.lang == "en"

    def say(ru, english):
        print(english if en else ru, flush=True)

    if not capable():
        say("Откройте интерактивный терминал.", "Open an interactive terminal.")
        return 3
    if sys.version_info[:2] not in {(3, 12), (3, 13)}:
        say("Нужен Python 3.12 или 3.13.", "Use Python 3.12 or 3.13.")
        return 3
    if args.check:
        if not automatic(say):
            return 1
        say(
            "Откройте проект и задачу клавишей Enter.",
            "Press Enter to open the project, then the task.",
        )
    with exercise(en) as (case, key, address):
        argv = ["--home", str(case.home), "--lang", args.lang]
        if args.no_color:
            argv.append("--no-color")

        def run():
            return terminal.run("tui", argv.copy(), None)

        first = run()
        if first not in (0, 130):
            return first
        saved = preferences.draft(case.store, {"address": address})["body"]
        answers = json.loads(saved) if saved else []
        if not (
            len(answers) == 2
            and answers[0]["choices"]
            and len(answers[1]["text"].strip().splitlines()) >= 2
            and case.store.get(key).get("question")
        ):
            say(
                "Выберите вариант, введите две строки и выйдите до отправки. Повторите запуск.",
                "Pick an option, enter two lines and exit before sending. Run again.",
            )
            return 1
        say(
            "Черновик сохранён. Нажмите Enter и снова откройте задачу. Проверьте ответ и отправьте его по F6.",
            "Draft saved. Press Enter and reopen the task. Check your answer, then press F6 to send.",
        )
        input()
        second = run()
        if second not in (0, 130):
            return second
        result = case.store.get(key)
        empty = not preferences.draft(case.store, {"address": address})["body"]
        if result.get("question") or len(result["decisions"]) != 1 or not empty:
            say(
                "Проверка не завершена. Отправьте один ответ при втором входе.",
                "Exercise incomplete. Send one reply on the second run.",
            )
            return 1
    say(
        "Готово. Служба приняла один ответ. Временный профиль удалён.",
        "Done. The service accepted one answer. The temporary profile was removed.",
    )
    if args.check:
        say(
            "Проверьте курсор и ввод текста в оболочке.",
            "Check the cursor and typed text in your shell.",
        )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        sys.exit(130)
