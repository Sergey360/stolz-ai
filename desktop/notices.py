"""Collect the notices for the chosen target from the locked Cargo packages."""

import re
import tarfile
import tomllib
from pathlib import PurePosixPath

from tools.package import pinned

# Upstream workspace notices absent from individual crate tarballs, and the
# license collections for the pinned interpreter and optional AppImage runtime.
TERMS = {
    "appimage": (
        "https://codeload.github.com/AppImage/type2-runtime/tar.gz/fedfad51acc2860b2916a1eef32ba4a500ff31ef",
        "e27ea3c837e9c660e1a9a2993b673ae93bbb53077330efba8654031e302d4e8e",
    ),
    "runtime": (
        "https://codeload.github.com/astral-sh/python-build-standalone/tar.gz/refs/tags/20261215",
        "05b0f102c23732e11ebeab2a65e5e16c378cd786eaf59c4337772ec15f023fb0",
    ),
    "taffy": (
        "https://raw.githubusercontent.com/DioxusLabs/taffy/d0ab9cf7344d702d2d24774d31e5237bde989c14/LICENSE",
        "f97daf1a0124413dccf399a4e6626b4b74acd05282f80b6d64ac82225650b77a",
    ),
    "harfrust": (
        "https://raw.githubusercontent.com/harfbuzz/harfrust/efdae3142ab76a2f1524d72cff9e3dfdc5afd7ca/LICENSE",
        "3a7c3f0b887abb7c638faf022d29257418458614c6724b120ceeffb279f9c7d2",
    ),
    "xim": (
        "https://raw.githubusercontent.com/Riey/xim-rs/79288e8e39c58620da46eb2be632b304e81b05bb/LICENSE",
        "efa1224931b98468f5005f77285457f8d2eab0a77a15941aa10abbab1ae9a74e",
    ),
    "dwrote": (
        "https://www.mozilla.org/media/MPL/2.0/index.815ca599c9df.txt",
        "fab3dd6bdab226f1c08630b1dd917e11fcb4ec5e1e020e2c16f83a0a13863e85",
    ),
    "objc_legacy": (
        "https://raw.githubusercontent.com/madsmtm/objc2/4fc083f1c6d6784577e38b0ee8dbd344481e2fd2/LICENSE.txt",
        "e353f37b12aefbb9f9b29490e837cfee05d9bda70804b3562839a3285c1df1e5",
    ),
    "objc": (
        "https://raw.githubusercontent.com/madsmtm/objc2/d7d2fa23ceaa5e6096c923b081040e5d81b3b9df/LICENSE.md",
        "7f976f7e9cb2d87df7230606feb932c3f21ac0e664045a775b600046ff850c54",
    ),
    "seahash": (
        "https://raw.githubusercontent.com/spdx/license-list-data/v3.26.0/text/MIT.txt",
        "6d7c9e9d7d12c8d3753bdb24417b84819ba4d6c2f025c37948113d86dc81eef9",
    ),
}
BANNERS = re.compile(r"^(licen[sc]e|copying|unlicense|copyright|notice)", re.I)


def license_collection(destination, key):
    archive = pinned(key + " terms", TERMS[key])
    with tarfile.open(archive, "r:gz") as source:
        for member in source:
            path = PurePosixPath(member.name)
            if member.isfile() and len(path.parts) == 2 and BANNERS.match(path.name):
                with source.extractfile(member) as f:
                    (destination / (key + "-" + path.name)).write_bytes(f.read())


def supplemental(item, crate):
    name = item["name"]
    declared = item["license"] or ""
    if "Apache-2.0" in declared:
        return "See the Apache License, Version 2.0, in LICENSE.\n"
    if declared == "MPL-2.0":
        return pinned("MPL-2.0", TERMS["dwrote"]).read_text("utf-8")
    if declared != "MIT":
        raise ValueError(f"Unresolved license for {name}.")
    if name in ("taffy", "harfrust") or name.startswith("zed-xim-"):
        key = "xim" if name.startswith("zed-xim-") else name
        return pinned(name, TERMS[key]).read_text("utf-8")
    if name.startswith(("objc", "block2")):
        # Keep the original copyright and permit, plus the current workspace
        # declaration in objc2.txt. Never infer ownership from Cargo authors.
        return pinned("objc2 MIT notice", TERMS["objc_legacy"]).read_text("utf-8")
    if name == "seahash" and item["version"] == "4.1.0":
        # Upstream distributes a license declaration and no copyright line.
        # Quote that declaration as-is, and supply the unaltered reference.
        original = (crate / "Cargo.toml.orig").read_text("utf-8")
        declaration = 'license = "MIT"'
        if declaration in original.splitlines():
            return ("Upstream Cargo.toml.orig: " + declaration
                    + "\nMIT license text (SPDX reference):\n"
                    + pinned("MIT", TERMS["seahash"]).read_text("utf-8"))
    raise ValueError(f"Missing MIT notice for {name}.")


def collect(root, packages, vendor, platform, source):
    dest = root / "THIRD-PARTY"
    dest.mkdir()
    prefix = "runtime/" if platform == "windows-x64" else "runtime/lib/python3.13/"
    runtime = root / prefix / "LICENSE.txt"
    if not runtime.is_file():
        raise ValueError("Missing Python license.")
    # Keep CPython's bundled terms (including the Windows binary conditions).
    # Provide the upstream collection as well, including OpenSSL and libffi.
    license_collection(dest, "runtime")
    if platform == "linux-x64":
        license_collection(dest, "appimage")
    if platform.startswith("macos-"):
        (dest / "objc2.txt").write_bytes(pinned("objc2", TERMS["objc"]).read_bytes())
    with (dest / "Rust.txt").open("x", encoding="utf-8") as out:
        out.write(
            "Stolz AI native dependencies, including build tools and transitive crates.\n"
            "Cargo.lock identifies each release. The source URLs below provide exact, "
            "unmodified source distributions, including crates under MPL-2.0.\n"
            "The application license does not replace third-party terms.\n\n"
            f"Interpreter distribution: {source}\nPython terms: {prefix}LICENSE.txt\n"
            f"Additional Python notices: {TERMS['runtime'][0]}\n"
        )
        if platform == "linux-x64":
            out.write(f"AppImage runtime source and notices: {TERMS['appimage'][0]}\n")
        for item in sorted(packages, key=lambda p: (p["name"], p["version"])):
            name, version = item["name"], item["version"]
            spec = f"{name}-{version}"
            crate = vendor / spec
            if not crate.is_dir():
                # Also support a local directory created without --versioned-dirs.
                crate = vendor / name
            meta = tomllib.loads((crate / "Cargo.toml").read_text("utf-8"))["package"]
            if meta["name"] != name or meta["version"] != version:
                raise ValueError(f"Incorrect package metadata for {name}.")
            out.write(
                f"\n\n{'=' * 62}\n{spec}  {item['license']}\n"
                f"https://static.crates.io/crates/{name}/{spec}.crate\n"
            )
            notices = sorted(
                f for f in crate.iterdir() if BANNERS.match(f.name)
                and f.is_file() and not f.is_symlink()
            )
            if not notices:
                out.write(supplemental(item, crate))
            for notice in notices:
                out.write("\n" + notice.name + "\n")
                out.write(notice.read_text("utf-8", errors="replace"))
