"""Run Stolz AI from a source directory without installing packages."""

import sys
from pathlib import Path


def run():
    if sys.version_info[:2] not in {(3, 12), (3, 13)}:
        raise SystemExit("Use Python 3.12 or 3.13. Set GIGA_PYTHON to its absolute path.")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if sys.argv[1:2] == ["--build-desktop"]:
        from desktop.build import main as build
        return build(sys.argv[2:])
    if sys.argv[1:] == ["--open-window"]:
        # Start the service separately so closing a launcher's terminal is harmless.
        import os
        import subprocess

        root = Path(__file__).resolve().parent
        exe = Path(sys.executable)
        opts = {"start_new_session": True}
        if os.name == "nt":
            windowless = exe.with_name("pythonw.exe")
            if not windowless.is_file():
                raise SystemExit("Use stolz.cmd start in a terminal (pythonw.exe unavailable).")
            exe = windowless
            opts = {"creationflags": subprocess.CREATE_NO_WINDOW}
        from workbench.__main__ import location
        from workbench.runner import Block

        try:
            home = location()
        except Block as exc:
            raise SystemExit(str(exc)) from None
        subprocess.Popen(
            [str(exe), "-I", "-B", "-X", "utf8", str(root / "run.py"), "--home", str(home), "start"],
            cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, **opts,
        )
        return

    from workbench.__main__ import main

    main()


if __name__ == "__main__":
    run()
