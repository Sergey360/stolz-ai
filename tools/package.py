"""Portable desktop builds. Pinned upstream archives; no pip, shell or runtime downloads."""

import argparse
import io
import re
import subprocess
import sys
import tarfile
import time
import urllib.request
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

if __package__:
    from .products import OUT, PRODUCTS, ROOT
    from .inputs import documents, sources
else:
    from products import OUT, PRODUCTS, ROOT
    from inputs import documents, sources

APPLE_BASE = "https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.13.18%2B20261215-"
RUNTIMES = {
    "windows-x64": (
        "https://www.python.org/ftp/python/3.13.17/python-3.13.17-embed-amd64.zip",
        "9e35319bffedab8b36ad44d8f377cb4f1733bcec257a0b6d04d94f01486ddb38",
    ),
    "macos-arm64": (
        APPLE_BASE + "aarch64-apple-darwin-install_only_stripped.tar.gz",
        "d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8",
    ),
    "macos-x64": (
        APPLE_BASE + "x86_64-apple-darwin-install_only_stripped.tar.gz",
        "f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0",
    ),
}


CACHE = OUT / "cache"


def runtime(platform):
    return pinned(platform, RUNTIMES[platform])


def pinned(platform, source):
    """Fetch one approved build input into the shared content-addressed cache."""
    url, expected = source
    cache = CACHE
    cache.mkdir(exist_ok=True, parents=True)
    file = cache / expected
    if not file.exists():
        for attempt in range(3):
            try:
                request = urllib.request.Request(
                    url, headers={"User-Agent": "GigaCode-Desktop-Build"}
                )
                with urllib.request.urlopen(request, timeout=90) as r:
                    blob = r.read(50_000_000)
                if sha256(blob).hexdigest() != expected:
                    raise RuntimeError("archive checksum mismatch: " + platform)
                file.write_bytes(blob)
                return file
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2)
    if sha256(file.read_bytes()).hexdigest() != expected:
        raise RuntimeError("cache checksum mismatch: " + platform)
    return file


def core(product):
    product.dist.mkdir(parents=True, exist_ok=True)
    pyz = product.dist / product.app
    selected = sources(product, ROOT)
    with ZipFile(pyz, "w", compression=ZIP_DEFLATED) as z:
        z.writestr(
            "__main__.py", f"from {product.module}.__main__ import main\nmain()\n"
        )
        for name, f in selected:
            z.writestr(name, f.read_bytes())
    subprocess.run(
        [sys.executable, "-I", str(pyz), "self-test"],
        cwd=product.dist,
        check=True,
        timeout=100,
    )
    return pyz


def portable_documents(product):
    """Relocate local links without shipping source-only examples or developer files."""
    for name, path in documents(product, ROOT):
        data = path.read_bytes()
        if not product.standalone:
            if name == "README.md":
                data = data.replace(b"](../", b"](")
            elif name == "update.md":
                data = data.replace(b"](../SHARING.md)", b"](guide.md#sharing)")
            elif name == "guide.md":
                # Both references describe material in the separate source archive.
                data = re.sub(
                    r"(?<!!)\[([^\]\n]+)\]\(\.\./(SHARING\.md|ADAPTERS\.md)(?:#claude-isolation)?\)",
                    r"\1 (`\2` в архиве исходников)",
                    data.decode("utf-8"),
                ).encode("utf-8")
        yield name, data


def common(product):
    yield product.app, (product.dist / product.app).read_bytes()
    yield from portable_documents(product)


def windows_scripts(product):
    # Keep cmd files ASCII and quote the interpreter's full path, including spaces.
    header = "@echo off\r\nsetlocal DisableDelayedExpansion\r\n"
    invoke = f'"%~dp0runtime\\python.exe" -I -X utf8 -m {product.module}'
    for name in product.commands:
        yield name + ".cmd", header + invoke + " %*\r\nexit /b %errorlevel%\r\n"
    pause = "\r\nif errorlevel 1 (\r\n  pause\r\n  exit /b 1\r\n)\r\n"
    if product.standalone:
        yield "Start.cmd", header + invoke + pause
    else:
        yield (
            "Start.cmd",
            header + 'start "" "%~dp0runtime\\pythonw.exe" -I -m workbench\r\n',
        )
        yield "Start-API.cmd", header + invoke + " api" + pause
        yield (
            "Stop.cmd",
            header
            + 'start "" "%~dp0runtime\\pythonw.exe" -I -m workbench stop-dialog\r\n',
        )
        yield "Shortcuts.cmd", header + invoke + " shortcuts" + pause


def windows(product):
    outfile = product.dist / (product.stem + "-windows-x64.zip")
    prefix = product.stem + "/"
    with (
        ZipFile(runtime("windows-x64")) as runtime_zip,
        ZipFile(outfile, "w", ZIP_DEFLATED) as z,
    ):
        for name in runtime_zip.namelist():
            content = runtime_zip.read(name)
            if name.endswith("._pth"):
                content = f"python313.zip\r\n.\r\n../{product.app}\r\n".encode("ascii")
            z.writestr(prefix + "runtime/" + name, content)
        for name, content in common(product):
            z.writestr(prefix + name, content)
        for name, script in windows_scripts(product):
            z.writestr(prefix + name, script)
    return outfile


def mac_scripts(product):
    header = b"""#!/bin/sh
set -eu
folder="$(cd "$(dirname "$0")" && pwd)"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
"""
    launch = f'"$folder/python/bin/python3" -I -B "$folder/{product.app}"'
    cli = header + f'exec {launch} "$@"\n'.encode("ascii")
    for name in product.commands:
        yield name, cli
    if product.standalone:
        yield "Start.command", cli
    else:
        yield "Stop.command", header + f"exec {launch} stop-dialog\n".encode("ascii")
        yield "Shortcuts.command", header + f"exec {launch} shortcuts\n".encode("ascii")
        yield (
            "Start.command",
            header
            + b"""if ! profile=$("$folder/gigasdlc" profile); then
    if [ -t 0 ]; then
        printf 'Press Enter to close. '
        read -r answer || true
    fi
    exit 1
fi
"""
            + f'nohup {launch} --home "$profile" </dev/null >/dev/null 2>&1 &\n'.encode(
                "ascii"
            ),
        )


def mac(product, platform):
    outfile = product.dist / (product.stem + "-" + platform + ".tar.gz")
    prefix = product.stem + "/"
    with (
        tarfile.open(runtime(platform), "r:gz") as src,
        tarfile.open(outfile, "w:gz", compresslevel=5) as z,
    ):
        for member in src:
            if (
                not member.name.startswith("python/") and member.name != "python"
            ) or ".." in Path(member.name).parts:
                raise RuntimeError("unexpected archive path")
            data = src.extractfile(member) if member.isfile() else None
            member.name = prefix + member.name
            if member.islnk():
                member.linkname = prefix + member.linkname
            z.addfile(member, data)
        for name, data in [*common(product), *mac_scripts(product)]:
            entry = tarfile.TarInfo(prefix + name)
            entry.mode = (
                0o755
                if name in product.commands or name.endswith(".command")
                else 0o644
            )
            entry.size = len(data)
            entry.mtime = int(time.time())
            z.addfile(entry, io.BytesIO(data))
    return outfile


def verify(product, files):
    prefix = product.stem + "/"
    with ZipFile(product.dist / product.app) as z:
        if product.standalone and any(
            name.startswith("workbench/") for name in z.namelist()
        ):
            raise RuntimeError("standalone package includes task modules")
    for f in files:
        if f.suffix == ".zip":
            with ZipFile(f) as z:
                with z.open(prefix + "runtime/python.exe") as exe:
                    if exe.read(2) != b"MZ":
                        raise RuntimeError("Missing Windows runtime")
                z.getinfo(prefix + product.app)
                for name, _ in windows_scripts(product):
                    z.getinfo(prefix + name)
        if f.suffix == ".gz":
            with tarfile.open(f) as z:
                z.getmember(prefix + "python/bin/python3")
                z.getmember(prefix + product.app)
                for name, _ in mac_scripts(product):
                    if not z.getmember(prefix + name).mode & 0o100:
                        raise RuntimeError("Missing executable permission")


def package(product, selection):
    outputs = [core(product)]
    for target in RUNTIMES:
        if selection in (target, "all"):
            print("Packaging", product.stem, target, flush=True)
            outputs.append(
                windows(product) if target == "windows-x64" else mac(product, target)
            )
    verify(product, outputs)
    results = {x.name: sha256(x.read_bytes()).hexdigest() for x in outputs}
    (product.dist / "SHA256SUMS").write_text(
        "".join(v + "  " + k + "\n" for k, v in results.items()), "utf-8"
    )
    print(product.stem, "built", ", ".join(results), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", choices=["all", "core", *RUNTIMES], default="all")
    available = [key for key in PRODUCTS if (ROOT / key / "__main__.py").is_file()]
    if not available:
        parser.error("No product in this source directory")
    choices = ["both", *available] if len(available) > 1 else available
    parser.add_argument("--product", choices=choices, default=available[0])
    parser.add_argument(
        "--cache", type=Path, help="directory for pinned runtime archives"
    )
    args = parser.parse_args()
    if args.cache:
        CACHE = args.cache.resolve()
    for key, product in PRODUCTS.items():
        if args.product in ("both", key):
            package(product, args.target)
