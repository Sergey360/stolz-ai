"""Create the API connection file privately before making its name visible."""

import os
import secrets
from contextlib import contextmanager

from .runner import Block


def _windows_create(path):
    # File mode 0600 alone does not set a Windows DACL. Assign a protected
    # descriptor at CREATE_NEW, before even an empty file can be opened.
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as w

    class Attributes(c.Structure):
        _fields_ = [("length", w.DWORD), ("descriptor", w.LPVOID), ("inherit", w.BOOL)]

    adv = c.WinDLL("advapi32", use_last_error=True)
    k = c.WinDLL("kernel32", use_last_error=True)
    convert = adv.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [w.LPCWSTR, w.DWORD, c.POINTER(w.LPVOID), w.LPVOID]
    create = k.CreateFileW
    create.argtypes = [
        w.LPCWSTR,
        w.DWORD,
        w.DWORD,
        c.POINTER(Attributes),
        w.DWORD,
        w.DWORD,
        w.HANDLE,
    ]
    create.restype = w.HANDLE
    k.LocalFree.argtypes = [w.LPVOID]
    k.LocalFree.restype = w.LPVOID
    k.CloseHandle.argtypes = [w.HANDLE]
    info = k.GetVolumeInformationByHandleW
    info.argtypes = [
        w.HANDLE,
        w.LPWSTR,
        w.DWORD,
        w.LPDWORD,
        w.LPDWORD,
        w.LPDWORD,
        w.LPWSTR,
        w.DWORD,
    ]

    descriptor = w.LPVOID()
    # Owner rights, SYSTEM and local administrators only. No inherited ACEs.
    if not convert(
        "D:P(A;;FA;;;OW)(A;;FA;;;SY)(A;;FA;;;BA)", 1, c.byref(descriptor), None
    ):
        raise c.WinError(c.get_last_error())
    try:
        attrs = Attributes(c.sizeof(Attributes), descriptor, False)
        handle = create(str(path), 0xC0000000, 0, c.byref(attrs), 1, 0x80, None)
        if handle == w.HANDLE(-1).value:
            raise c.WinError(c.get_last_error())
    finally:
        k.LocalFree(descriptor)
    try:
        flags = w.DWORD()
        if (
            not info(handle, None, 0, None, None, c.byref(flags), None, 0)
            or not flags.value & 8
        ):
            raise Block("Для файла ключа API требуется локальный том с поддержкой ACL.")
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY | os.O_NOINHERIT)
    except BaseException:
        k.CloseHandle(handle)
        path.unlink(missing_ok=True)
        raise


@contextmanager
def connection_file(home, content):
    path = home / "api.json"
    tmp = home / (".api-" + secrets.token_hex(16) + ".tmp")
    if os.name == "nt":
        fd = _windows_create(tmp)
    else:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    try:
        yield
    finally:
        path.unlink(missing_ok=True)
