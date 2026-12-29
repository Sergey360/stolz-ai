"""AppImage bootstrap. The service must not depend on a transient FUSE mount."""

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile


def inventory(root):
    """Match executable contents, modes AND unexpected importable files on reuse."""
    files = {}
    for here, directories, names in os.walk(root, onerror=fail):
        for name in directories + names:
            path = Path(here) / name
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("Unexpected object in application directory.")
            with path.open("rb") as f:
                files[path.relative_to(root).as_posix()] = [
                    stat.S_IMODE(info.st_mode), hashlib.file_digest(f, "sha256").hexdigest()
                ]
    return files


def fail(error):
    raise error


def private(path):
    if not path.is_absolute():
        raise ValueError("Expected an absolute local path.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o077
        or path.resolve(strict=True) != path
    ):
        raise ValueError("Use a private installation directory without links.")


def install(source, base, manifest):
    name = manifest["build"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+-linux-x64-[0-9a-f]{24}", name):
        raise ValueError("Incompatible application image.")
    private(base)
    dest = base / name
    # Serialize first use without trusting or overwriting a pre-existing directory.
    import fcntl

    fd = os.open(base, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if os.path.lexists(dest):
            private(dest)
            if inventory(dest) != manifest["files"]:
                raise ValueError("Existing application files differ. Use a fresh archive.")
        else:
            with tempfile.TemporaryDirectory(dir=base, prefix=".new-") as work:
                staged = Path(work) / "app"
                shutil.copytree(source, staged, symlinks=True)
                staged.chmod(0o700)
                staged.rename(dest)
        return dest
    finally:
        os.close(fd)


def main():
    root = Path(__file__).resolve().parent
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data and Path(data).is_absolute() else Path.home() / ".local/share"
    try:
        manifest = json.loads((root / "manifest.json").read_text("utf-8"))
        app = install(root / "payload", base / "stolz-ai" / "applications", manifest)
        args = sys.argv[1:]
        cli = args[:1] == ["--cli"]
        program = app / ("stolz" if cli else "StolzAI")
        # Child processes must not inherit temporary AppImage mount paths.
        for key in ("APPIMAGE", "APPDIR", "ARGV0", "OWD"):
            os.environ.pop(key, None)
        os.execv(program, [str(program), *(args[1:] if cli else args)])
    except (OSError, KeyError, ValueError, TypeError) as exc:
        sys.exit(f"Stolz AI could not start. Try the tar.gz package. {exc}")


if __name__ == "__main__":
    main()
