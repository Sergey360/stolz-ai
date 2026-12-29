"""Per-user desktop entries. Do not copy connection details or application settings."""

import os
import plistlib
import shlex
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

from .paths import digest, link
from .runner import Block

TITLE = "Stolz AI"


class ShortcutConflict(Block):
    pass


class PreferenceError(Block):
    pass


def notify_stop(question, *, message=None):
    """Use a native confirmation, separate from the idle check performed by the service."""
    if os.name == "nt":
        import ctypes

        flags = 0x100 | 0x04 | 0x20 if not message else 0x10
        return (
            ctypes.windll.user32.MessageBoxW(0, message or question, TITLE, flags) == 6
        )
    if sys.platform == "darwin":
        script = 'on run argv\nset prompt to item 1 of argv\ndisplay dialog prompt with title "Stolz AI" '
        script += (
            'buttons {"OK"}'
            if message
            else 'buttons {"Cancel", "Stop"} default button 1 cancel button 1'
        )
        argv = [
            "/usr/bin/osascript",
            "-e",
            script + "\nend run",
            "--",
            message or question,
        ]
    else:
        zenity = shutil.which("zenity")
        if not zenity:
            raise Block(
                "Для графического подтверждения нужен zenity. Используйте команду stop."
            )
        argv = [
            zenity,
            "--error" if message else "--question",
            "--no-markup",
            "--title=" + TITLE,
            "--text=" + (message or question),
        ]
    return subprocess.run(argv, check=False, capture_output=True).returncode == 0


def command(home, agent, platform):
    """Use the interpreter chosen at setup, including a virtual environment."""
    exe = Path(sys.executable).absolute()
    if platform == "win32":
        win = exe.with_name("pythonw.exe")
        if not win.is_file():
            raise Block("Для ярлыков нужен pythonw.exe рядом с выбранным Python")
        exe = win
    archive = getattr(__loader__, "archive", None)
    if archive:
        file = Path(archive).resolve(strict=True)
        folder = file.parent
        argv = [str(exe), "-I", "-B", str(file)]
    else:
        folder = Path(__file__).resolve().parents[1]
        argv = [str(exe), "-E", "-s", "-B", "-m", "workbench"]
    argv.extend(("--home", str(home)))
    if agent:
        argv.extend(("--agent", str(agent)))
    if any(any(c in value for c in "\x00\r\n") for value in [*argv, str(folder)]):
        raise Block("Проверьте путь программы и профиля")
    return folder, argv


def desktop_path(platform):
    if platform == "darwin":
        return Path.home() / "Desktop"
    if not os.getenv("DISPLAY") and not os.getenv("WAYLAND_DISPLAY"):
        raise Block("Нет графического рабочего стола. Используйте start и stop.")
    if not shutil.which("zenity"):
        raise Block("Для ярлыка остановки нужен zenity. Используйте start и stop.")
    lookup = shutil.which("xdg-user-dir")
    if not lookup:
        raise Block("Не определена папка рабочего стола. Используйте start и stop.")
    result = subprocess.run(
        [lookup, "DESKTOP"], check=True, capture_output=True, timeout=10
    )
    path = Path(result.stdout.decode("utf-8").strip())
    if not path.is_absolute() or path == Path.home():
        raise Block("Папка рабочего стола недоступна")
    return path


def file_new(path, content, executable=False):
    with path.open("xb") as target:
        target.write(content)
    if executable:
        path.chmod(0o700)


def external_icon(home, name):
    # A zipped Python distribution has no stable filesystem path for the icon.
    if not getattr(__loader__, "archive", None):
        return Path(__file__).resolve().parent / "static" / name
    home.mkdir(parents=True, mode=0o700, exist_ok=True)
    file = home / ("stolz-ai-2." + name.split(".")[-1])
    if not os.path.lexists(file):
        file_new(file, files("workbench").joinpath("static", name).read_bytes())
    if not file.is_file() or file.is_symlink():
        raise Block("Проверьте путь значка в профиле")
    return file


def linux_entry(title, folder, argv, icon):
    # Desktop Entry quoting is distinct from POSIX sh quoting. No shell is invoked.
    def literal(value):
        return str(value).replace("\\", "\\\\").replace("\t", r"\t")

    def arg(value):
        raw = "".join(("\\" if c in '"`$\\' else "") + c for c in str(value))
        return '"' + literal(raw.replace("%", "%%")) + '"'

    return (
        "[Desktop Entry]\nType=Application\nName="
        + title
        + "\nTerminal=false\n"
        + "Path="
        + literal(folder)
        + "\nExec="
        + " ".join(map(arg, argv))
        + "\nIcon="
        + literal(icon)
        + "\n"
        + "X-Stolz-Launcher=2\n"
    ).encode()


def apple_entry(title, folder, argv, kind):
    plist = plistlib.dumps(
        dict(
            CFBundleName=title,
            CFBundleDisplayName=title,
            CFBundlePackageType="APPL",
            CFBundleIdentifier="local.stolzai." + kind,
            CFBundleIconFile="stolz.icns",
            CFBundleExecutable="launch",
            CFBundleVersion="2",
            LSUIElement=True,
            LSMultipleInstancesProhibited=False,
        )
    )
    # Finder must be able to reopen the UI while the service from the previous click runs.
    script = (
        '#!/bin/sh\nset -eu\nexport PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
        + "cd "
        + shlex.quote(str(folder))
        + "\n"
        + "nohup "
        + shlex.join(argv)
        + " </dev/null >/dev/null 2>&1 &\n"
    ).encode("utf-8")
    return {
        "Contents/Info.plist": plist,
        "Contents/Resources/stolz.icns": files("workbench")
        .joinpath("static", "stolz.icns")
        .read_bytes(),
        "Contents/MacOS/launch": script,
    }


def install(home, agent=None, *, desktop=None, platform=None):
    platform = platform or sys.platform
    if agent and (len(agent) != 1 or not Path(agent[0]).is_absolute() or any(
        c in str(agent[0]) for c in "\x00\r\n"
    )):
        raise Block("Для ярлыка нужен путь к одному исполняемому файлу")
    folder, argv = command(home, None, platform)
    entries = [
        (
            "Stolz AI",
            "start",
            [*argv, *(["--agent", agent[0]] if agent else []), "start"],
        ),
        ("Stolz AI - Stop", "stop", [*argv, "stop-dialog"]),
    ]
    if platform == "win32":
        from . import shell_link

        return shell_link.install(
            desktop, folder, entries, external_icon(home, "stolz.ico")
        )
    dest = desktop or desktop_path(platform)
    if not dest.is_dir() or dest.is_symlink():
        raise Block("Не найден рабочий стол пользователя")
    queue = []
    for title, kind, args in entries:
        if platform == "darwin":
            path = dest / (title + ".app")
            data = apple_entry(title, folder, args, kind)
        else:
            path = dest / (title + ".desktop")
            data = {
                "": linux_entry(title, folder, args, external_icon(home, "icon.svg"))
            }
        if os.path.lexists(path):
            # Never complete an unfamiliar or partially written bundle in place.
            if link(path.lstat()):
                raise ShortcutConflict("Имя ярлыка уже занято")
            if platform == "darwin":
                for sub in ("Contents", "Contents/MacOS", "Contents/Resources"):
                    directory = path / sub
                    if not directory.is_dir() or link(directory.lstat()):
                        raise ShortcutConflict("Проверьте прежний пакет приложения")
            for relative, item in data.items():
                file = path / relative if relative else path
                if not file.is_file() or link(file.lstat()):
                    raise ShortcutConflict("Имя ярлыка уже занято")
                if not relative or relative.endswith("/launch"):
                    if os.name != "nt" and not file.stat().st_mode & 0o100:
                        raise ShortcutConflict("Ярлык недоступен для запуска")
                with file.open("rb") as prior:
                    if prior.read(len(item) + 1) != item:
                        raise ShortcutConflict("Ярлык занят или создан не полностью")
        else:
            queue.append((path, data))
    for path, data in queue:
        if platform == "darwin":
            path.mkdir(mode=0o700)
            for relative, item in data.items():
                target = path / relative
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                file_new(target, item, relative.endswith("/launch"))
        else:
            file_new(path, data[""], True)
    return dest


def marker(home, agent):
    """Distinguish a moved program from a successful setup of this installation."""
    exe = Path(sys.executable).absolute()
    if sys.platform == "win32":
        exe = exe.with_name("pythonw.exe")
    program = getattr(__loader__, "archive", None) or __file__
    parts = (Path(program).absolute(), exe, *(agent or ()))
    key = digest("\0".join(os.path.normcase(str(item)) for item in parts))
    return home / (".shortcuts-" + key)


def offered(home, agent):
    return not (
        (home / ".shortcuts-hidden").is_file() or marker(home, agent).is_file()
    )


def remember(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        file_new(path, b"")
    except FileExistsError:
        if not path.is_file() or path.is_symlink():
            raise


def setup(home, agent):
    dest = install(home, agent)
    try:
        remember(marker(home, agent))
    except OSError as exc:
        raise PreferenceError("Ярлыки готовы, но выбор не удалось сохранить.") from exc
    return dest


def handle(app, data):
    if data == {"action": "dismiss"}:
        create = False
    elif set(data) == {"action", "confirmed"} and data["action"] == "create" and data["confirmed"] is True:
        create = True
    else:
        raise Block("Выберите действие с ярлыками")
    with app.shortcut_lock:
        app.authorize()
        if not create:
            try:
                remember(app.home / ".shortcuts-hidden")
            except OSError:
                return {"status": "failed"}
            status = "hidden"
        else:
            try:
                setup(app.home, app.argv)
            except PreferenceError:
                return {"status": "partial"}
            except (ShortcutConflict, FileExistsError):
                return {"status": "conflict"}
            except (Block, OSError, subprocess.SubprocessError, ValueError):
                return {"status": "unavailable"}
            status = "installed"
        app.store.notify()
        return {"status": status}
