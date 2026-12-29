"""Build a local client offline, or explicitly package a pinned portable runtime."""

import argparse
import json
import os
import platform
import plistlib
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from tools.inputs import NATIVE_SOURCES, safe_path, sources
from tools.products import PRODUCTS
from workbench import VERSION

ROOT = Path(__file__).resolve().parents[1]
MIN_RUST = "1.100.0"
TRIPLES = {
    ("win32", "amd64"): "x86_64-pc-windows-msvc",
    ("win32", "x86_64"): "x86_64-pc-windows-msvc",
    ("linux", "x86_64"): "x86_64-unknown-linux-gnu",
    ("darwin", "arm64"): "aarch64-apple-darwin",
    ("darwin", "x86_64"): "x86_64-apple-darwin",
}
ENTRY = """import sys
if sys.argv[1:2] == ['--window-io']:
    del sys.argv[1]
    from desktop.session import main
else:
    from workbench.__main__ import main
main()
"""


class NotReady(Exception):
    pass


def target(os_id, architecture):
    value = TRIPLES.get((os_id, architecture.lower()))
    if not value or sys.maxsize < 2**32:
        raise NotReady("Use Windows 11 x64, Linux x64 or macOS with native 64-bit Python.")
    return value


def sdk(os_id):
    if os_id == "linux":
        if not shutil.which("cc") or not shutil.which("pkg-config"):
            raise NotReady("A C compiler and pkg-config are required.")
        return "Linux, xkbcommon, X11 and Wayland"
    if os_id == "win32":
        home = Path(os.environ["ProgramFiles(x86)"])
        tool = home / "Microsoft Visual Studio/Installer/vswhere.exe"
        if not tool.is_file():
            raise NotReady(
                "Visual Studio discovery unavailable. Check MSVC C++ Build Tools."
            )
        vs = subprocess.run(
            [
                str(tool),
                "-latest",
                "-products",
                "*",
                "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                "-property",
                "installationPath",
                "-utf8",
            ],
            check=False,
            capture_output=True,
            timeout=10,
            encoding="utf-8",
        ).stdout.strip()
        if not vs or not any(Path(vs).glob("VC/Tools/MSVC/*/bin/Hostx64/x64/link.exe")):
            raise NotReady("MSVC linker for x64 is missing. Check C++ Build Tools.")
        kits = home / "Windows Kits/10/bin"
        compilers = [
            f for f in kits.glob("*/x64/fxc.exe") if (f.parent / "rc.exe").is_file()
        ]
        if not compilers:
            raise NotReady("Check the installed Windows SDK (fxc.exe and rc.exe).")
        return "MSVC, SDK " + max(compilers, key=lambda x: x.parts[-3]).parts[-3]
    developer = subprocess.run(
        ["/usr/bin/xcode-select", "-p"],
        check=False,
        capture_output=True,
        timeout=8,
        text=True,
    )
    if (
        developer.returncode
        or not Path(developer.stdout.strip(), "Platforms/MacOSX.platform").is_dir()
    ):
        raise NotReady("Full Xcode with the macOS SDK is required.")
    for tool in ("clang", "metal", "metallib"):
        check = subprocess.run(
            ["/usr/bin/xcrun", "--sdk", "macosx", "--find", tool],
            check=False,
            capture_output=True,
            timeout=10,
        )
        if check.returncode:
            raise NotReady("Check Xcode and Metal tools. Missing " + tool + ".")
    return "Xcode and Metal"


def tool_version(release):
    return tuple(int(part) for part in release.split("."))


def versions(triple):
    """Use a locally installed stable pair. Never cause rustup to provision one."""
    if os.environ.get("STOLZ_RUST_BIN") or not (proxy := shutil.which("rustup")):
        return None
    opts = dict(os.environ, RUSTUP_AUTO_INSTALL="0", RUSTUP_NO_UPDATE_CHECK="1")
    found = subprocess.run(
        [proxy, "toolchain", "list"],
        check=False,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        env=opts,
    )
    installed = re.findall(
        r"^(stable|\d+\.\d+\.\d+)-" + re.escape(triple) + r"(?=\s|$)",
        found.stdout,
        flags=re.MULTILINE,
    )
    if found.returncode or not installed:
        raise NotReady(
            f"Install a stable Rust toolchain for {triple}, version {MIN_RUST} or newer."
        )
    if "stable" in installed:
        return proxy, "stable-" + triple, opts
    return proxy, max(installed, key=tool_version) + "-" + triple, opts


def compiler(name, triple, selected=None):
    suffix = ".exe" if os.name == "nt" else ""
    tools = os.environ.get("STOLZ_RUST_BIN")
    if tools:
        exe = Path(tools) / (name + suffix)
    elif selected:
        proxy, spec, opts = selected
        probe = subprocess.run(
            [proxy, "which", "--toolchain", spec, name],
            check=False,
            capture_output=True,
            timeout=10,
            encoding="utf-8",
            env=opts,
        )
        exe = Path(probe.stdout.strip()) if not probe.returncode else Path()
    else:
        exe = Path(shutil.which(name) or "")
    if not exe.is_absolute() or not exe.is_file():
        raise NotReady(
            f"Missing {name} for {triple}. Set STOLZ_RUST_BIN to an installed Rust bin directory."
        )
    return exe.resolve(strict=True)


def checked_version(output, triple):
    version = re.search(r"^release: (\d+\.\d+\.\d+)$", output, re.MULTILINE)
    if version is None or tool_version(version[1]) < tool_version(MIN_RUST):
        raise NotReady(f"Use stable Rust and Cargo {MIN_RUST} or newer.")
    if not re.search("^host: " + re.escape(triple) + "$", output, re.MULTILINE):
        raise NotReady("Installed Rust is for a different architecture.")
    return version[1]


def cargo_environment(home, triple):
    # No user Cargo configuration, proxy wrappers or implicit toolchain download.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(
            (
                "CARGO_",
                "RUST",
                "SCCACHE",
                "STOLZ_",
                "GIGA_",
                "GIGACODE_",
                "OPENAI_",
                "ANTHROPIC_",
                "QWEN_",
            )
        )
    }
    selected = versions(triple)
    cargo, rustc = (compiler(name, triple, selected) for name in ("cargo", "rustc"))
    if cargo.parent != rustc.parent:
        raise NotReady("Use Cargo and Rust from the same directory.")
    env.update(
        RUSTC=str(rustc),
        RUSTUP_AUTO_INSTALL="0",
        CARGO_NET_OFFLINE="true",
        CARGO_HOME=str(home),
        CARGO_TERM_COLOR="never",
        CARGO_INCREMENTAL="0",
    )
    env["PATH"] = str(rustc.parent) + os.pathsep + os.environ.get("PATH", "")
    actual = []
    for exe in (rustc, cargo):
        result = subprocess.run(
            [str(exe), "-Vv"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=12,
            cwd=home,
        )
        if result.returncode:
            raise NotReady("Cannot determine the Rust or Cargo version.")
        actual.append(checked_version(result.stdout, triple))
    if tool_version(actual[0])[:2] != tool_version(actual[1])[:2]:
        raise NotReady("Use Cargo and Rust from the same toolchain.")
    return cargo, env, actual[0]


def safe_directory(base, name):
    path = base / name
    path.mkdir(mode=0o700, exist_ok=True)
    entry = path.lstat()
    if not stat.S_ISDIR(entry.st_mode) or (
        getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise NotReady("The build directory must be a local directory, not a link.")
    return path


def dependencies(cargo, env, target_id, home, vendor, manifest):
    if any(
        (p / ".cargo" / name).is_file()
        for p in (home, *home.parents)
        for name in ("config", "config.toml")
    ):
        raise NotReady(
            "Build from a clean source directory without parent Cargo configuration."
        )
    if not vendor.is_dir() or str(vendor).startswith(("//", "\\\\")):
        raise NotReady(
            "Local dependencies are missing. Specify --vendor or STOLZ_VENDOR."
        )
    # The Apple shader generator locates ../gpui/src/gpui.rs. With a versioned
    # directory it runs another cargo metadata against its own, different lock.
    if target_id.endswith("-darwin") and not (vendor / "gpui/src/gpui.rs").is_file():
        raise NotReady("On macOS prepare a fresh directory with cargo vendor --locked (without --versioned-dirs).")
    # Cargo has its own manifest and checksum validation for directory sources.
    directory = json.dumps(vendor.resolve(strict=True).as_posix(), ensure_ascii=False)
    (home / "config.toml").write_text(
        '[source.crates-io]\nreplace-with = "local"\n[source.local]\ndirectory = '
        + directory
        + "\n",
        "utf8",
    )
    result = subprocess.run(
        [
            str(cargo),
            "metadata",
            "--frozen",
            "--format-version",
            "1",
            "--manifest-path",
            str(manifest),
            "--filter-platform",
            target_id,
        ],
        cwd=home,
        env=env,
        check=False,
        capture_output=True,
        timeout=180,
        encoding="utf8",
    )
    if result.returncode:
        # Keep command output local. It can contain paths.
        if result.stderr:
            print(result.stderr[-1600:], file=sys.stderr)
        raise NotReady(
            "Local packages do not satisfy Cargo.lock. Use a matching approved set."
        )
    model = json.loads(result.stdout)
    items = [pkg for pkg in model["packages"] if pkg["id"] != model["resolve"]["root"]]
    if any(not (pkg["source"] or "").startswith("registry+") for pkg in items):
        raise NotReady("Unsupported dependency source.")
    if not all(
        any(pkg["name"] == name and pkg["version"] == "0.3.0" for pkg in items)
        for name in ("gpui", "gpui_platform")
    ):
        raise NotReady("GPUI 0.3.0 is required.")
    return [
        {k: p.get(k) for k in ("name", "version", "license", "repository")}
        for p in items
    ]


def native_sources(root):
    paths = {name: safe_path(root, name) for name in NATIVE_SOURCES}
    if any(
        (root / "desktop" / name).exists()
        for name in ("build.rs", ".cargo/config", ".cargo/config.toml")
    ):
        raise NotReady("Build from standalone sources without custom Cargo hooks.")
    for src in (root / "desktop" / "src").rglob("*"):
        if src.relative_to(root).as_posix() not in paths:
            raise NotReady("Unexpected desktop source. Start with a clean source tree.")
    return paths["desktop/Cargo.toml"]


def package(folder, triple, binary, packages, inputs, *, rust_version=None, portable=False):
    if triple.endswith("-darwin"):
        target_dir = folder / "Stolz AI.app/Contents"
        resources = target_dir / "Resources"
        program = target_dir / "MacOS/StolzAI"
        program.parent.mkdir(parents=True)
        resources.mkdir()
        (target_dir / "Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleExecutable": "StolzAI",
                    "CFBundleName": "Stolz AI",
                    "CFBundleIdentifier": "ai.stolz.desktop",
                    "CFBundlePackageType": "APPL",
                    "CFBundleShortVersionString": VERSION,
                    "CFBundleVersion": VERSION,
                    "CFBundleIconFile": "stolz.icns",
                    "NSHighResolutionCapable": True,
                    "LSMinimumSystemVersion": "12.0",
                }
            )
        )
        shutil.copyfile(
            safe_path(ROOT, "workbench/static/stolz.icns"), resources / "stolz.icns"
        )
    elif triple.endswith("-msvc"):
        program = folder / "StolzAI.exe"
        shutil.copyfile(
            safe_path(ROOT, "workbench/static/stolz.ico"), folder / "stolz.ico"
        )
        resources = folder
    else:
        program = folder / "StolzAI"
        resources = folder
    shutil.copy2(binary, program)
    runtime = resources / "Stolz.pyz"
    with ZipFile(runtime, "x", compression=ZIP_DEFLATED) as z:
        z.writestr("__main__.py", ENTRY)
        for name, file in inputs:
            z.write(file, name)
    if portable:
        from desktop.portable import PLATFORMS, RUNTIMES

        platform_id = PLATFORMS[triple]
        runtime_source = RUNTIMES[platform_id][0]
        python_version = re.search(r"python-(3\.13\.\d+)", runtime_source)[1]
        (resources / "Stolz.build").write_text(f"{VERSION} {platform_id}\n", "ascii")
    else:
        python_version = platform.python_version()
        shutil.copyfile(safe_path(ROOT, "desktop/README.md"), resources / "README.md")
        (resources / "python.txt").write_text(str(Path(sys.executable).absolute()), "utf8")
    (resources / "requirements.json").write_text(
        json.dumps(
            {
                "product": "Stolz AI",
                "version": VERSION,
                "target": triple,
                "rust": rust_version,
                "python": python_version,
                "machineLocal": not portable,
                "dependencies": packages,
                "minimumOS": "Windows 11 x64"
                if triple.endswith("-msvc")
                else "macOS with Metal" if triple.endswith("-darwin")
                else "Linux x64 with X11 or Wayland and Vulkan or EGL/OpenGL",
                "framework": "GPUI 0.3.0",
                "localController": "Stolz.pyz",
            },
            ensure_ascii=False,
            indent=2,
        ),
        "utf8",
    )
    return program, runtime


def run(argv):
    parser = argparse.ArgumentParser(prog="Build-Desktop")
    parser.add_argument(
        "--check", action="store_true", help="Check locally without compiling."
    )
    parser.add_argument(
        "--vendor",
        default=os.environ.get("STOLZ_VENDOR", ROOT / "desktop/vendor"),
        type=Path,
        help="Local cargo vendor directory",
    )
    parser.add_argument(
        "--portable", action="store_true",
        help="Include the pinned Python runtime and package for this platform. May download build inputs.",
    )
    parser.add_argument(
        "--stage-only", action="store_true",
        help="Stage untested packages for acceptance on separate machines.",
    )
    args = parser.parse_args(argv)
    if args.stage_only and not args.portable:
        parser.error("--stage-only requires --portable")
    triple = target(sys.platform, platform.machine())
    print(
        f"Stolz AI {VERSION} | {triple} | Python {platform.python_version()}",
        flush=True,
    )
    if sys.version_info[:2] not in {(3, 12), (3, 13)}:
        raise NotReady("Use local Python 3.12 or 3.13.")
    inputs = sources(PRODUCTS["workbench"], ROOT)
    inputs.extend(
        (name, safe_path(ROOT, name))
        for name in ("desktop/__init__.py", "desktop/session.py")
    )
    manifest = native_sources(ROOT)
    print("Sources: ready. SDK:", sdk(sys.platform), flush=True)
    dist = safe_directory(ROOT, "dist")
    output = safe_directory(dist, "desktop")
    with tempfile.TemporaryDirectory(dir=output, prefix=".build-") as private:
        stage = Path(private)
        home = safe_directory(stage, "cargo-home")
        cargo, env, rust_version = cargo_environment(home, triple)
        cache = safe_directory(output, "build")
        env["CARGO_TARGET_DIR"] = str(cache)
        if args.portable:
            from desktop import portable

            portable.remap(env, ROOT, args.vendor)
        packages = dependencies(cargo, env, triple, home, args.vendor, manifest)
        print(
            f"Rust {rust_version} and offline dependencies: ready. Compilation and graphics: untested.",
            flush=True,
        )
        if args.check:
            return
        started = time.monotonic()
        command = "build"
        extra = []
        if triple.endswith("-darwin"):
            # Only link the Cocoa adapter into the app. A new staging directory
            # never invalidates the Cargo cache for the framework itself.
            command = "rustc"
            bridge = stage / "menubar.o"
            subprocess.run(
                [
                    "/usr/bin/xcrun",
                    "--sdk",
                    "macosx",
                    "clang",
                    "-fobjc-arc",
                    "-fblocks",
                    "-arch",
                    "arm64" if triple.startswith("aarch64") else "x86_64",
                    "-mmacosx-version-min=12.0",
                    "-c",
                    str(safe_path(ROOT, "desktop/platform/menubar.m")),
                    "-o",
                    str(bridge),
                ],
                env=env,
                cwd=home,
                check=True,
                timeout=90,
            )
            extra = ["--bin", "StolzAI", "--", "-C", f"link-arg={bridge}"]
        subprocess.run(
            [
                str(cargo),
                command,
                "--release",
                "--frozen",
                "--jobs",
                "4",
                "--target",
                triple,
                "--manifest-path",
                str(manifest),
                *(["--features", "portable"] if args.portable else []),
                *extra,
            ],
            env=env,
            cwd=home,
            check=True,
            timeout=3600,
        )
        print(f"Compilation complete in {time.monotonic() - started:.1f} s", flush=True)
        name = "StolzAI.exe" if os.name == "nt" else "StolzAI"
        artifact = cache / triple / "release" / name
        candidate = safe_directory(stage, "application")
        program, runtime = package(
            candidate, triple, artifact, packages, inputs,
            rust_version=rust_version, portable=args.portable,
        )
        if args.portable:
            portable.distribute(
                candidate, triple, program, runtime, env, packages, args.vendor,
                dict(inputs), stage, output, stage_only=args.stage_only,
            )
            return
        subprocess.run(
            [sys.executable, "-I", "-B", str(runtime), "self-test"],
            cwd=candidate,
            check=True,
            timeout=90,
        )
        print("Bundle ready. Checking an isolated profile...", flush=True)
        from desktop.trial import check

        check(program, runtime, stage)
        result = output / f"Stolz-AI-{VERSION}-{triple}-{secrets.token_hex(4)}"
        if os.path.lexists(result):
            raise NotReady("Output path is already occupied.")
        candidate.rename(result)
        print(
            "Native test window: rendered. Interactive use and policy must be checked at this workstation."
        )
        print(
            "Application:",
            result / ("Stolz AI.app" if triple.endswith("-darwin") else name),
        )


def main(argv):
    try:
        run(argv)
    except (NotReady, OSError, subprocess.SubprocessError, RuntimeError, KeyError, ValueError) as exc:
        print(f"Desktop not ready. {exc}", file=sys.stderr)
        print(
            "Use Start.cmd or sh Start.command for the web workspace if the service is available.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main(sys.argv[1:])
