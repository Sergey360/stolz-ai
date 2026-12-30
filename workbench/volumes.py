"""Exclude network and automounted volumes before inspecting directory entries."""

import ctypes
import os
import re
import sys
import unicodedata
from contextvars import ContextVar
from functools import wraps
from pathlib import Path

_snapshot = ContextVar("local_filesystems", default=None)


def linux_blocked(lines):
    # Unknown filesystems, including mount brokers, must not be probed.
    local = frozenset(("ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs", "ramfs", "overlay",
                       "zfs", "squashfs", "erofs", "f2fs", "vfat", "exfat", "ntfs3", "jfs",
                       "bcachefs", "reiserfs", "iso9660", "hfsplus"))
    blocked = set()
    for line in lines:
        left, right = line.split(b" - ", 1)
        if os.fsdecode(right.split()[0]) not in local:
            name = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), left.split()[4])
            blocked.add(Path(os.fsdecode(name)))
    return blocked


def mac_key(raw):
    return Path(unicodedata.normalize("NFC", os.fsdecode(raw)).casefold())


def darwin_blocked():
    # Darwin's 64-bit statfs ABI (sys/mount.h). MNT_NOWAIT returns the kernel's
    # cached snapshot without asking a disconnected server for filesystem stats.
    class StatFS(ctypes.Structure):
        _fields_ = [
            ("sizes", ctypes.c_uint32 * 2), ("counters", ctypes.c_uint64 * 5),
            ("fsid", ctypes.c_int32 * 2), ("owner", ctypes.c_uint32), ("type", ctypes.c_uint32),
            ("flags", ctypes.c_uint32), ("subtype", ctypes.c_uint32),
            ("name", ctypes.c_char * 16), ("mount", ctypes.c_char * 1024),
            ("source", ctypes.c_char * 1024), ("reserved", ctypes.c_uint32 * 8),
        ]

    libc = ctypes.CDLL(None)
    statfs = getattr(libc, "getfsstat$INODE64", None)
    if statfs is None and os.uname().machine == "arm64":
        statfs = libc.getfsstat
    if not statfs:
        raise OSError()
    statfs.argtypes = [ctypes.POINTER(StatFS), ctypes.c_int, ctypes.c_int]
    statfs.restype = ctypes.c_int
    count = statfs(None, 0, 2)
    if not 0 < count <= 4096:
        raise OSError()
    table = (StatFS * (count + 16))()
    count = statfs(table, ctypes.sizeof(table), 2)
    if (not 0 < count < len(table)
            or not any(item.mount == b"/" and item.flags & 0x1000 for item in table[:count])):
        raise OSError()
    blocked = {Path("/net"), Path("/network"), Path("/automount")}
    for item in table[:count]:
        if not item.flags & 0x1000 or item.name == b"autofs":
            blocked.add(mac_key(item.mount))
    return blocked


def excluded():
    try:
        if sys.platform == "linux":
            with open("/proc/self/mountinfo", "rb") as stream:
                return linux_blocked(stream)
        if sys.platform == "darwin":
            return darwin_blocked()
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    return {Path("/")}


def snapshot(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if os.name == "nt" or _snapshot.get() is not None:
            return fn(*args, **kwargs)
        token = _snapshot.set(excluded())
        try:
            return fn(*args, **kwargs)
        finally:
            _snapshot.reset(token)
    return wrapped


def local_tree(path):
    """Reject an additional grant that contains even one known remote mount."""
    if not path.is_absolute() or path.anchor.startswith(("//", "\\\\")):
        return False
    if os.name == "nt":
        return local(path)
    path = mac_key(path) if sys.platform == "darwin" else path
    mounts = excluded()
    return all(not (path.is_relative_to(m) or m.is_relative_to(path)) for m in mounts)


def local(path):
    if os.name == "nt":
        return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) in (2, 3, 6)
    if sys.platform == "darwin":
        path = mac_key(path)
    blocked = _snapshot.get()
    if blocked is None:
        blocked = excluded()
    return path not in blocked and blocked.isdisjoint(path.parents)
