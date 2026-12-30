"""Path and publication boundaries for new projects. Never replace a directory."""

import ctypes
import os
import re
import stat
import sys
import unicodedata
from pathlib import Path, PureWindowsPath

from . import clients, features, profile
from .paths import Block, clean, component, folder, identity, link, pinned


class Problem(Block):
    """Stable public code. Never forward a subprocess, URL, or OSError message."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def check(condition, code="invalid"):
    if not condition:
        raise Problem(code)


def leaf(value):
    check(isinstance(value, str) and value == value.strip() and value.isprintable(), "name")
    try:
        component(clean(value, 160))
    except Block:
        raise Problem("name") from None
    check(not value.startswith(("-", ".stolz-")) and not reserved(value), "name")
    return value


def reserved(value):
    # Apply the same restrictions when extracting on a case-sensitive filesystem.
    value = unicodedata.normalize("NFKC", value).casefold()
    return (not value or value in {".", ".."} or not value.isprintable() or value.endswith((".", " "))
            or bool(re.search(r'[\\/:*?"<>|]', value))
            or PureWindowsPath(value).is_reserved()
            or bool(re.fullmatch(r"(?:\.git|git~\d+|\.git~\d+|\.gitmodules|\.stolz-import-.*)", value)))


def parts(value):
    check(value and len(value) <= 1024 and not value.startswith(("\\", "/")), "unsafeTree")
    path = value.split("/")
    check(len(path) <= 40 and all(
        len(p.encode("utf-8")) <= 240 and not reserved(p) for p in path
    ), "unsafeTree")
    return tuple(path)


def location(raw):
    try:
        value = clean(raw, 2048)
        check(clients.local(value), "location")
        result = Path(value)
        check(all(not reserved(v) for v in result.parts[1:]), "location")
        return result
    except Block:
        raise Problem("location") from None


def attr(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise Problem("access") from None


def safe(root, home, limits):
    check("bootstrap" not in limits["disabled"] and "write" not in limits["disabled"], "policy")
    check(root != home and home not in root.parents and root not in home.parents
          and root != Path.home() and not root.is_relative_to(features.pool(home))
          and not any(re.fullmatch("aw-trees-[0-9a-f]{12}", part.casefold()) for part in root.parts)
          and ("allowedRoots" not in limits or str(root) in limits["allowedRoots"]), "policy")


def repository_ancestor(path):
    return attr(path / ".git") is not None or (
        attr(path / "HEAD") is not None and attr(path / "objects") is not None
        and attr(path / "refs") is not None
    )


def inspect(home, parent, name, limits):
    target = location(parent) / leaf(name)
    safe(target, home, limits)
    check(len(target.parts) <= 80 and len(str(target)) <= 2048, "location")
    known, missing = {}, []
    for path in (*reversed(target.parents), target):
        check(clients.local(str(path)), "location")
        if missing:
            missing.append(str(path))
            continue
        info = attr(path)
        if not info:
            missing.append(str(path))
            continue
        check(not link(info), "redirected")
        if path == target:
            raise Problem("existing" if stat.S_ISDIR(info.st_mode) else "occupied")
        check(stat.S_ISDIR(info.st_mode), "occupied")
        check(not repository_ancestor(path), "nested")
        known[str(path)] = [info.st_dev, info.st_ino]
    check(known and 0 < len(missing) <= 32, "location")
    return dict(root=str(target), known=known, missing=missing,
                required=profile.requires_spec(limits, target))


def verify(path, signature):
    try:
        check(folder(str(path)) == path and identity(path) == signature, "redirected")
    except (OSError, Block):
        raise Problem("redirected") from None


def parent_path(path, signature):
    if path.parent != path:
        verify(path, signature)
    else:
        check(identity(path) == signature, "redirected")
    check(not repository_ancestor(path), "nested")


def verify_plan(home, item, limits):
    """Verify every previously observed or created ancestor ahead of the next mutation."""
    root = Path(item["root"])
    safe(root, home, limits)
    for path in reversed(root.parents):
        check(clients.local(str(path)), "location")
        signature = item["known"].get(str(path))
        if not signature:
            check(not attr(path), "occupied")
            return
        parent_path(path, signature)
    if signature := item["known"].get(str(root)):
        verify(root, signature)
    else:
        check(not attr(root), "occupied")


def create(path, parents):
    check(str(path.parent) in parents, "redirected")
    with pinned(path.parent) as fd:
        parent_path(path.parent, parents[str(path.parent)])
        try:
            os.mkdir(path.name if fd is not None else path, mode=0o700, dir_fd=fd)
        except FileExistsError:
            raise Problem("occupied") from None
        except OSError:
            raise Problem("access") from None
        info = os.stat(path.name if fd is not None else path, dir_fd=fd, follow_symlinks=False)
        check(stat.S_ISDIR(info.st_mode) and not link(info), "redirected")
        return [info.st_dev, info.st_ino]


def publish(item):
    """Install a complete, inspected tree on its own volume with no-clobber semantics."""
    root, stage = Path(item["root"]), Path(item["stage"])
    entry = item.get("entry", "tree")
    check(entry in ("tree", ".git"), "invalid")
    source = stage / entry
    check(root.parent == stage.parent, "redirected")
    with pinned(root.parent) as dest, pinned(stage) as src:
        parent_path(root.parent, item["known"][str(root.parent)])
        verify(stage, item["stageId"])
        verify(source, item["treeId"])
        check(not attr(root), "occupied")
        try:
            if os.name == "nt":
                os.rename(source, root)
            else:
                libc = ctypes.CDLL(None, use_errno=True)
                if sys.platform == "linux":
                    move, flag = libc.renameat2, 1  # RENAME_NOREPLACE
                elif sys.platform == "darwin":
                    move, flag = libc.renameatx_np, 4  # RENAME_EXCL
                else:
                    raise Problem("storage")
                move.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                                 ctypes.c_char_p, ctypes.c_uint]
                if move(src, os.fsencode(entry), dest, os.fsencode(root.name), flag):
                    raise OSError()
        except (OSError, AttributeError):
            raise Problem("occupied" if attr(root) else "storage") from None
        verify(root, item["treeId"])
    item["known"][str(root)] = item["treeId"]
    try:
        # Only the empty directory created by this import may be removed.
        verify(stage, item["stageId"])
        stage.rmdir()
    except (OSError, Block):
        pass
