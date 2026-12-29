"""Bounded read-only profile access. Pin ancestors and reject links and swaps."""

import io
import os
import stat
from contextlib import ExitStack, contextmanager
from hashlib import sha256

from .runner import Block

MAX_FILE = 512_000
ABSENT = "missing"


def digest(data):
    return sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


def link(st):
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & 0x400
    )


def win_pin(stack, path):
    import ctypes
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.argtypes = [
        w.LPCWSTR,
        w.DWORD,
        w.DWORD,
        w.LPVOID,
        w.DWORD,
        w.DWORD,
        w.HANDLE,
    ]
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    h = k.CreateFileW(str(path), 0, 3, None, 3, 0x02200000, None)
    if h in (None, w.HANDLE(-1).value):
        raise Block("Не удалось зафиксировать папку")
    stack.callback(k.CloseHandle, h)


@contextmanager
def pinned(parent):
    """Pin each ancestor while opening a file or committing a replacement."""
    with ExitStack() as stack:
        fd = None
        for part in [*reversed(parent.parents), parent]:
            if os.name == "nt":
                win_pin(stack, part)
                if link(part.lstat()):
                    raise Block("Обнаружено перенаправление пути")
            else:
                fd = os.open(
                    part.anchor if fd is None else part.name,
                    os.O_NOFOLLOW | os.O_DIRECTORY | os.O_RDONLY,
                    dir_fd=fd,
                )
                stack.callback(os.close, fd)
        yield fd


def load(path, fd):
    name = path if fd is None else path.name
    try:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if (
        link(st)
        or not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or st.st_size > MAX_FILE
    ):
        raise Block("Можно работать только с отдельными текстовыми файлами до 512 КБ")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with io.FileIO(os.open(name, flags, dir_fd=fd), "rb") as f:
        if not os.path.samestat(st, os.fstat(f.fileno())):
            raise Block("Файл подменён во время чтения")
        data = f.read(MAX_FILE + 1)
    if len(data) > MAX_FILE or b"\0" in data:
        raise Block("Недопустимый формат файла")
    try:
        return data.decode("utf-8")
    except UnicodeError as e:
        raise Block("Для работы с файлом требуется UTF-8") from e


def read(path):
    with pinned(path.parent) as fd:
        return load(path, fd)


def stamp(text):
    return digest(text) if text is not None else ABSENT
