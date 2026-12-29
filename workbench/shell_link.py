"""Windows shell links via the Unicode interfaces, including non-ANSI desktop paths.

Method slots follow the Windows SDK definitions of IShellLinkW in ShObjIdl_core.h and
IPersistFile in ObjIdl.h. No PowerShell, shell expansion or extra Python package.
"""

import ctypes as c
import os
import subprocess
import tempfile
import uuid
from contextlib import contextmanager
from pathlib import Path

from .runner import Block
from .shortcuts import ShortcutConflict


def guid(value):
    return c.create_string_buffer(uuid.UUID(value).bytes_le, 16)


LINK_CLASS = guid("00021401-0000-0000-C000-000000000046")
WIDE_LINK = guid("000214F9-0000-0000-C000-000000000046")
PERSIST = guid("0000010B-0000-0000-C000-000000000046")
PTR = c.c_void_p
STR = c.c_wchar_p
INT = c.c_int


def check(status):
    if status < 0:
        raise Block(
            f"Windows не выполнила операцию с ярлыком (0x{status & 0xFFFFFFFF:08X})"
        )


def invoke(obj, slot, types=(), *args):
    vtable = c.cast(obj, c.POINTER(c.POINTER(PTR))).contents
    status = c.WINFUNCTYPE(c.c_long, PTR, *types)(vtable[slot])(obj, *args)
    if slot != 2:
        check(status)


@contextmanager
def interfaces(ole):
    link, persist = PTR(), PTR()
    check(ole.CoCreateInstance(LINK_CLASS, None, 1, WIDE_LINK, c.byref(link)))
    try:
        # IUnknown.QueryInterface(IPersistFile)
        invoke(link, 0, (PTR, PTR), PERSIST, c.byref(persist))
        try:
            yield link, persist
        finally:
            invoke(persist, 2)
    finally:
        invoke(link, 2)


def desktop_directory():
    path = c.create_unicode_buffer(260)
    check(c.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, path))
    if not path.value:
        raise Block("Не определена папка рабочего стола Windows")
    return Path(path.value)


def matches(link, persist, path, folder, exe, arguments, title):
    if path.is_symlink() or not path.is_file():
        return False
    # IPersistFile.Load(STGM_READ), no resolution, no execution.
    invoke(persist, 5, (STR, INT), str(path), 0)
    value = c.create_unicode_buffer(32768)
    invoke(link, 3, (STR, INT, PTR, INT), value, len(value), None, 4)
    if Path(value.value) != Path(exe):
        return False
    for slot, expected in ((6, title), (8, str(folder)), (10, arguments)):
        value.value = ""
        invoke(link, slot, (STR, INT), value, len(value))
        if value.value != expected:
            return False
    return True


def install(desktop, folder, entries, icon):
    target = desktop or desktop_directory()
    if not target.is_dir():
        raise Block("Папка рабочего стола недоступна")
    ole = c.WinDLL("ole32")
    ole.CoCreateInstance.argtypes = [PTR, PTR, c.c_ulong, PTR, PTR]
    setup = ole.CoInitializeEx(None, 2)
    check(setup)
    try:
        queue = []
        for title, _, argv in entries:
            path = target / (title + ".lnk")
            command = subprocess.list2cmdline(argv[1:])
            if not os.path.lexists(path):
                queue.append((path, argv[0], command, title))
                continue
            with interfaces(ole) as (link, persist):
                try:
                    valid = matches(link, persist, path, folder, argv[0], command, title)
                except (OSError, Block):
                    valid = False
                if not valid:
                    raise ShortcutConflict("Ярлык занят или создан не полностью")
        # A rename on Windows refuses to replace an entry created concurrently.
        if queue:
            with tempfile.TemporaryDirectory(dir=target, prefix=".stolz-") as tmp:
                for path, exe, command, title in queue:
                    staged = Path(tmp) / path.name
                    with interfaces(ole) as (link, persist):
                        invoke(link, 20, (STR,), exe)  # SetPath
                        invoke(link, 11, (STR,), command)  # SetArguments
                        invoke(link, 9, (STR,), str(folder))  # SetWorkingDirectory
                        invoke(link, 7, (STR,), title)  # SetDescription
                        invoke(link, 17, (STR, INT), str(icon), 0)
                        invoke(persist, 6, (STR, INT), str(staged), 1)  # Save
                    staged.rename(path)
        return target
    finally:
        ole.CoUninitialize()
