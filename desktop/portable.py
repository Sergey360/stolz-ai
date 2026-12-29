"""Explicit portable build. No toolchain or interpreter downloads at app startup."""

import json
import os
from pathlib import Path, PurePosixPath
import secrets
import shutil
import stat
import subprocess
import tarfile
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile

from desktop import notices
from tools.inputs import APP_TERMS, OPENSPEC_NOTICE, safe_path
from tools.package import RUNTIMES as PYTHONS, pinned
from tools.products import ROOT
from workbench import VERSION

PLATFORMS = {
    "x86_64-pc-windows-msvc": "windows-x64",
    "aarch64-apple-darwin": "macos-arm64",
    "x86_64-apple-darwin": "macos-x64",
    "x86_64-unknown-linux-gnu": "linux-x64",
}
RUNTIMES = {
    **PYTHONS,
    "linux-x64": (
        "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
        "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
    ),
}
APPIMAGE = (
    "https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64",
    "617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46",
)


def remap(env, root, vendor):
    # Panic locations must not carry a local account name or checkout path.
    flags = []
    for path, dest in ((root, "stolz"), (vendor, "crates")):
        path = path.resolve(strict=True)
        for actual in dict.fromkeys((str(path), path.as_posix())):
            flags.append(f"--remap-path-prefix={actual}={dest}")
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join(flags)


def run(*args, **kwargs):
    subprocess.run(args, check=True, timeout=180, **kwargs)


def unpack_windows(file, dest):
    with ZipFile(file) as arch:
        for obj in arch.infolist():
            name = obj.filename
            if (not name or name in (".", "..") or any(c in name for c in "/\\:")
                    or obj.is_dir() or stat.S_ISLNK(obj.external_attr >> 16)):
                raise ValueError("Unexpected Windows runtime entry.")
            if name in ("python313._pth", "python.cat"):
                continue
            with arch.open(obj) as src, (dest / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
    (dest / "python313._pth").write_bytes(b"python313.zip\r\n.\r\n../Stolz.pyz\r\n")


def runtime_path(name):
    """Select regular files only. Neither links nor archive metadata are installed."""
    path = PurePosixPath(name)
    if (str(path) != name or path.parts[:1] != ("python",) or ".." in path.parts
            or "\\" in name or ":" in name):
        raise ValueError("Unexpected interpreter archive path.")
    relative = path.relative_to("python")
    if relative.as_posix() == "bin/python3.13":
        return relative
    if relative.parent == PurePosixPath("lib") and relative.name.startswith("libpython3"):
        return relative if not relative.name.endswith(".a") else None
    if relative.parts[:2] != ("lib", "python3.13"):
        return None
    if {"__pycache__", "site-packages", "ensurepip", "idlelib", "test", "tkinter"} & set(relative.parts):
        return None
    if relative.name.startswith(("config-", "_tkinter.")) or relative.suffix in (".a", ".pyc"):
        return None
    return relative


def unpack_unix(file, dest):
    with tarfile.open(file, "r:gz") as arch:
        for obj in arch:
            if not obj.isfile():
                continue
            selected = runtime_path(obj.name)
            if selected is None:
                continue
            target = dest / selected
            target.parent.mkdir(parents=True, exist_ok=True)
            with arch.extractfile(obj) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            target.chmod(0o755 if (obj.mode & 0o111) or selected.name == "python3.13" else 0o644)


def install_runtime(resources, target):
    folder = resources / "runtime"
    folder.mkdir()
    file = pinned(target, RUNTIMES[target])
    if target == "windows-x64":
        unpack_windows(file, folder)
        exe = folder / "python.exe"
    else:
        unpack_unix(file, folder)
        exe = folder / "bin/python3.13"
    if not exe.is_file():
        raise ValueError("The requested embedded interpreter is not available.")
    return exe


def prepare(candidate, program, resources, target, env, packages, vendor, inputs):
    exe = install_runtime(resources, target)
    console = program.with_name("stolz.exe" if target == "windows-x64" else "stolz")
    run(
        env["RUSTC"], "--edition=2024", "-C", "opt-level=s", "-C", "strip=debuginfo",
        "--cfg", 'feature="portable"', *env["CARGO_ENCODED_RUSTFLAGS"].split("\x1f"),
        safe_path(ROOT, "desktop/src/console.rs"), "-o", console, env=env, cwd=candidate,
    )
    for name in APP_TERMS:
        shutil.copyfile(inputs[name], resources / name)
    shutil.copyfile(safe_path(ROOT, "desktop/PORTABLE.md"), resources / "README.md")
    notices.collect(resources, packages, vendor, target, RUNTIMES[target][0])
    shutil.copyfile(inputs[OPENSPEC_NOTICE], resources / OPENSPEC_NOTICE)
    if target == "windows-x64":
        for name, argument in (("Start-Web", ""), ("Stop", "stop-dialog")):
            (resources / (name + ".cmd")).write_bytes(
                ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
                 'start "" "%~dp0StolzAI.exe" --web ' + argument + '\r\n').encode("ascii")
            )
    elif target.startswith("macos-"):
        # Nested Mach-O files first. "-" is a local ad-hoc signature, not a
        # Developer ID identity, distribution certificate, or notarization.
        app = program.parents[2]
        native = [exe, console, program, *sorted(exe.parents[1].rglob("*.dylib")),
                  *sorted(exe.parents[1].rglob("*.so"))]
        arch = "arm64" if target.endswith("arm64") else "x86_64"
        for file in native:
            run("/usr/bin/lipo", file, "-verify_arch", arch)
            run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", file)
        run("/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", app)
        run("/usr/bin/codesign", "--verify", "--strict", "--deep", app)
    else:
        shutil.copyfile(inputs["workbench/static/icon.svg"], resources / "stolz.svg")


def windows(candidate, file):
    with ZipFile(file, "x", ZIP_DEFLATED, compresslevel=6) as out:
        for path in sorted(candidate.rglob("*")):
            if path.is_file():
                out.write(path, "Stolz AI/" + path.relative_to(candidate).as_posix())


def macos(candidate, file):
    (candidate / "Applications").symlink_to("/Applications", target_is_directory=True)
    run(
        "/usr/bin/hdiutil", "create", "-volname", "Stolz AI", "-srcfolder", candidate,
        "-fs", "HFS+", "-format", "UDZO", file,
    )


def canonical(info):
    info.uid = info.gid = 0
    info.uname = info.gname = "root"
    return info


def linux_image(candidate, stage, file):
    from desktop.linux_entry import inventory

    runtime = pinned("AppImage runtime", APPIMAGE)
    image = stage / "AppDir"
    image.mkdir()
    (image / "StolzAI.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Stolz AI\nIcon=stolz\n"
        "Exec=StolzAI\nTerminal=false\nCategories=Development;\n", "utf-8"
    )
    shutil.copyfile(candidate / "stolz.svg", image / "stolz.svg")
    shutil.copyfile(candidate / "stolz.svg", image / ".DirIcon")
    shutil.copyfile(safe_path(ROOT, "desktop/linux_entry.py"), image / "launch.py")
    entry = image / "AppRun"
    entry.write_text(
        '#!/bin/sh\nbase="${0%/*}"\n'
        'exec "$base/payload/runtime/bin/python3.13" -I -B -S "$base/launch.py" "$@"\n',
        "ascii",
    )
    entry.chmod(0o755)
    manifest = {
        "build": f"{VERSION}-linux-x64-{secrets.token_hex(12)}",
        "files": inventory(candidate),
    }
    (image / "manifest.json").write_text(json.dumps(manifest), "utf-8")
    candidate.rename(image / "payload")
    squash = stage / "files.squashfs"
    run(
        "mksquashfs", image, squash, "-root-owned", "-noappend", "-no-xattrs",
        "-no-progress", "-processors", "2", "-comp", "gzip",
    )
    with file.open("xb") as out:
        for part in (runtime, squash):
            with part.open("rb") as src:
                shutil.copyfileobj(src, out)
    file.chmod(0o755)


def linux_archive(candidate, file):
    with tarfile.open(file, "x:gz") as out:
        out.add(candidate, arcname="Stolz AI", filter=canonical)


def formats(target, candidate, stage):
    if target == "windows-x64":
        return {".zip": lambda file: windows(candidate, file)}
    if target.startswith("macos-"):
        return {".dmg": lambda file: macos(candidate, file)}
    return {
        ".tar.gz": lambda file: linux_archive(candidate, file),
        ".AppImage": lambda file: linux_image(candidate, stage, file),
    }


def deliver_each(builders, target, stage, output, stage_only):
    from desktop import accept

    state = "pending" if stage_only else "portable"
    dest = output / f"{state}-{VERSION}-{secrets.token_hex(6)}"
    dest.mkdir()
    failures = []
    for extension, build in builders.items():
        name = f"Stolz-AI-{target}{extension}"
        file = stage / name
        try:
            build(file)
            if not stage_only:
                print(f"Testing {name} from a new location.", flush=True)
                with tempfile.TemporaryDirectory(dir=stage) as sandbox:
                    accept.exercise(file, Path(sandbox))
            file.rename(dest / name)
            status = "Requires independent acceptance" if stage_only else "Accepted"
            print(f"{status}: {dest / name}", flush=True)
        except Exception as exc:
            # Preserve accepted formats independently even when a sibling fails.
            print(f"Unavailable: {name}. {exc}", flush=True)
            failures.append(exc)
    if failures:
        raise ExceptionGroup("Package failures", failures)


def distribute(candidate, triple, program, runtime, env, packages, vendor, inputs,
               stage, output, *, stage_only=False):
    target = PLATFORMS[triple]
    print(f"Bundling the interpreter and notices for {target}.", flush=True)
    prepare(candidate, program, runtime.parent, target, env, packages, vendor, inputs)
    deliver_each(formats(target, candidate, stage), target, stage, output, stage_only)
