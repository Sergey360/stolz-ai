"""Preflight the entire archive and stream regular files only into a fresh staging tree."""

import gzip
import io
import os
import re
import stat
import tarfile
import tempfile
import time
import unicodedata
import zipfile
import zlib
from pathlib import Path

from .bootstrap_paths import Problem, check, parts
from .paths import link

PACKED = 64 * 1024 * 1024
TOTAL = 256 * 1024 * 1024
SINGLE = 64 * 1024 * 1024
COUNT = 8000
DEADLINE = 90


class Tree:
    def __init__(self):
        self.items = []
        self.seen = {}
        self.total = 0

    def add(self, name, size, directory, entry):
        check(len(self.items) < COUNT and 0 <= size <= SINGLE, "size")
        check(not directory or not size, "unsafeTree")
        self.total += size
        check(self.total <= TOTAL, "size")
        path = parts(name.removesuffix("/") if directory else name)
        for i in range(1, len(path) + 1):
            segment = path[:i]
            key = tuple(unicodedata.normalize("NFKC", x).casefold() for x in segment)
            folder = directory or i < len(path)
            explicit = i == len(path)
            if key in self.seen:
                original, is_dir, listed = self.seen[key]
                check(segment == original and is_dir and folder and not (listed and explicit), "collision")
                explicit |= listed
            self.seen[key] = segment, folder, explicit
        check(len(self.seen) <= COUNT * 2, "size")
        self.items.append((path, size, directory, entry))

    def extract(self, target, opener, tick, name):
        files = sum(not directory for _, _, directory, _ in self.items)
        check(files > 0, "archive")
        roots = {item[0][0] for item in self.items}
        wrapper = next(iter(roots))
        # A README may be inside docs/. Flatten only a known export wrapper
        # or a folder matching the chosen destination.
        export = re.search(r"-(?:main|master|develop|v?\d+(?:\.\d+){1,3})$", wrapper, re.I)
        strip = int(len(roots) == 1 and bool(export or wrapper.casefold() == name.casefold())
                    and all(directory or len(path) > 1 for path, _, directory, _ in self.items))
        target.mkdir(mode=0o700)
        for path, size, directory, entry in self.items:
            tick()
            output = target.joinpath(*path[strip:])
            if directory:
                output.mkdir(exist_ok=True, parents=True, mode=0o700)
                continue
            output.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
            with opener(entry) as stream, output.open("xb") as dest:
                copied = copy_limited(stream, dest, tick, size)
                check(copied == size, "archive")
        return dict(files=files, bytes=self.total, flattened=bool(strip))


def copy_limited(stream, dest, tick, limit):
    written = 0
    while True:
        tick()
        block = stream.read(min(limit - written + 1, 128 * 1024))
        if not block:
            return written
        written += len(block)
        check(written <= limit, "size")
        dest.write(block)


def zip_tree(raw, target, tick, name):
    tree = Tree()
    # Check before ZipFile builds its table. Reject huge central directories,
    # split archives, executable prefixes and ambiguous legacy path fields.
    raw.seek(0, io.SEEK_END)
    length = raw.tell()
    raw.seek(max(0, length - 65557))
    tail = raw.read()
    pos = tail.rfind(b"PK\x05\x06")
    check(pos >= 0 and pos + 22 <= len(tail), "archive")
    footer = tail[pos:pos + 22]
    check(footer[4:8] == b"\0" * 4 and footer[8:10] == footer[10:12]
          and int.from_bytes(footer[10:12], "little") <= COUNT
          and int.from_bytes(footer[12:16], "little") <= 4 * 1024 * 1024, "size")
    raw.seek(0)
    with zipfile.ZipFile(raw) as z:
        for entry in z.infolist():
            tick()
            mode = entry.external_attr >> 16
            check(not entry.flag_bits & 1 and entry.compress_type in (
                zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED
            ), "archive")
            check(entry.filename == entry.orig_filename and not entry.external_attr & 0x400
                  and stat.S_IFMT(mode) in (0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG),
                  "unsafeTree")
            tree.add(entry.filename, entry.file_size, entry.is_dir(), entry)
        return tree.extract(target, z.open, tick, name)


def tar_tree(raw, target, tick, name):
    tree = Tree()
    # Bound expanded header data as well as payloads, then inspect without extraction.
    with tempfile.TemporaryFile(dir=target.parent) as spool:
        with gzip.GzipFile(fileobj=raw) as stream:
            copy_limited(stream, spool, tick, TOTAL + 16 * 1024 * 1024)
        spool.seek(0)
        with tarfile.open(fileobj=spool, mode="r:", errorlevel=2) as tar:
            for entry in tar:
                tick()
                check(entry.type in (tarfile.DIRTYPE, tarfile.REGTYPE, tarfile.AREGTYPE)
                      and entry.sparse is None and not entry.linkname, "unsafeTree")
                name = entry.name
                if name in (".", "./") and entry.isdir():
                    continue
                tree.add(name.removeprefix("./"), entry.size, entry.isdir(), entry)
            return tree.extract(target, tar.extractfile, tick, name)


def unpack(stream, target: Path, check_session, name=""):
    until = time.monotonic() + DEADLINE

    def tick():
        check(time.monotonic() < until, "timeout")
        check_session()

    try:
        with tempfile.TemporaryFile(dir=target.parent) as raw:
            copy_limited(stream, raw, tick, PACKED)
            raw.seek(0)
            magic = raw.read(4)
            raw.seek(0)
            if magic == b"PK\x03\x04":
                return zip_tree(raw, target, tick, name)
            if magic[:2] == b"\x1f\x8b":
                return tar_tree(raw, target, tick, name)
            raise Problem("archive")
    except (OSError, EOFError, ValueError, UnicodeError, zipfile.BadZipFile, tarfile.TarError,
            zlib.error, NotImplementedError, OverflowError, RuntimeError):
        raise Problem("archive") from None


def local_file(raw):
    path = Path(raw)
    info = path.lstat()
    check(not link(info) and stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "unsafeTree")
    check(0 < info.st_size <= PACKED, "size")
    return [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size]


def local_unpack(raw, expected, target, check_session, name=""):
    path = Path(raw)
    check(local_file(raw) == expected, "sourceChanged")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        check(expected == [info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size], "sourceChanged")
        return unpack(stream, target, check_session, name)
