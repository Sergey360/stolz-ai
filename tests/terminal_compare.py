"""Local TUI adapter experiment. The optional library is never part of the build."""

import json
import statistics
import sys
import time

SAMPLE = "Проба\ne\u0301横😃"


def standard():
    from workbench.terminal_io import Keys, screen, write

    with screen() as read:
        keys = Keys()
        write("LAB_READY")
        parts = []
        pastes = 0
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            data = read(0.05)
            for name, value in keys.feed(data, time.monotonic()):
                if name in ("paste", "text"):
                    parts.append(value)
                    pastes += name == "paste"
                if name == "send":
                    return "".join(parts), pastes, True
        return "".join(parts), pastes, False


def library():
    import asyncio

    from prompt_toolkit.application import Application
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.keys import Keys
    from prompt_toolkit.layout import Layout, Window
    from prompt_toolkit.layout.controls import FormattedTextControl

    bindings = KeyBindings()
    parts, pastes = [], []

    @bindings.add(Keys.BracketedPaste)
    def paste(event):
        parts.append(event.data)
        pastes.append(1)

    @bindings.add(Keys.Any)
    def insert(event):
        parts.append(event.data)

    @bindings.add(Keys.F6)
    def done(event):
        event.app.exit(result=True)

    async def timeout():
        await asyncio.sleep(4)
        app.exit(result=False)

    app = Application(
        layout=Layout(Window(FormattedTextControl("LAB_READY", focusable=True))),
        key_bindings=bindings,
        full_screen=True,
        mouse_support=False,
    )
    accepted = app.run(pre_run=lambda: app.create_background_task(timeout()))
    joined = "".join(parts).replace("\r\n", "\n").replace("\r", "\n")
    return joined, len(pastes), accepted


def worker(name):
    value, pastes, action = (standard if name == "stdlib" else library)()
    print(
        "LAB_"
        + ("TEXT" if value == SAMPLE else "DIFFERENT")
        + ("_PASTE" if pastes == 1 else "_KEYS")
        + ("_F6" if action else "_TIMEOUT")
        + "_END",
        flush=True,
    )


def measure(name, runs=3):
    from tests.terminal_console import Console

    measurements = []
    statuses = []
    for _ in range(runs):
        command = [sys.executable, "-B", "-m", "tests.terminal_compare", name]
        with Console(command, env={"NO_COLOR": "1", "PROMPT_TOOLKIT_NO_CPR": "1"}) as term:
            term.expect("LAB_READY", seconds=12)
            measurements.append(round((time.monotonic() - term.started) * 1000))
            term.send("\x1b[200~" + SAMPLE + "\x1b[201~")
            time.sleep(0.16)
            term.send("\x1b[17~")
            output = term.expect("_END", seconds=8)
            result = term.wait()
            markers = ("TEXT", "DIFFERENT", "_PASTE", "_KEYS", "_F6", "_TIMEOUT")
            flags = [m for m in markers if m.encode("ascii") in output]
            statuses.append([flags, result, term.restored()])
            if "_TIMEOUT" in flags or result or not term.restored():
                break
    return {
        "adapter": name,
        "platform": sys.platform,
        "startsMs": measurements,
        "medianMs": statistics.median(measurements),
        "trials": statuses,
    }


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("stdlib", "library"):
        worker(sys.argv[1])
    else:
        import importlib.util

        print(json.dumps(measure("stdlib")), flush=True)
        if importlib.util.find_spec("prompt_toolkit"):
            print(json.dumps(measure("library")), flush=True)
        else:
            print("Optional comparison unavailable")
