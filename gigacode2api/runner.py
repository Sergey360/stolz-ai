"""Child lifetimes, hard deadlines and bounded output. No user text on a shell."""

import ctypes
import os
import queue
import shutil
import signal
import subprocess as sp
import sys
import threading
import time
from pathlib import Path

# The guardian inherits the same flock file descriptions as the controller.
# An unclean controller exit closes the pipe. The guardian then terminates the
# session's process group before the last inherited lease can be released.
_owner = threading.local()


def leases(locks):
    _owner.fds = tuple(lock.f.fileno() for lock in locks)


_GUARD = """
import os, signal, sys
pipe = int(sys.argv[1])
if os.fork() == 0:
    for fd in (0, 1, 2):
        os.close(fd)
    try:
        os.read(pipe, 1)
    finally:
        os.killpg(os.getpgrp(), signal.SIGKILL)
else:
    os.close(pipe)
    for fd in sys.argv[2].split(','):
        if fd:
            os.close(int(fd))
    os.execv(sys.argv[3], sys.argv[3:])
"""


class Block(Exception):
    """Safe, user-facing reason. Never wrap raw tool output here."""


class Retry(Exception):
    """Transient protocol or process failure."""


def executable(name):
    exe = shutil.which(name)
    if not exe:
        raise Block("Не найден исполняемый файл " + name)
    return str(Path(exe).resolve())


def batch_directory(argv, i):
    """Only allow literal drive paths for the two GigaCode directory options."""
    import re

    return (
        i > 1
        and Path(argv[0]).name.lower() in ("gigacode.cmd", "gigacode.bat")
        and argv[i - 1] in ("--include-directories", "--add-dir")
        and bool(re.fullmatch(r"[a-zA-Z]:[\\/][\w .\\/\-]+", argv[i]))
        and ".." not in argv[i].replace("\\", "/").split("/")
    )


def command(argv):
    if os.name == "nt" and str(argv[0]).lower().endswith((".bat", ".cmd")):
        import re

        # No shell expansions, metacharacters, arbitrary text, UNC or alternate streams.
        if any(not re.fullmatch(r"[a-zA-Z0-9._/-]+", s) and not batch_directory(argv, i)
               for i, s in enumerate(argv[1:], 1)):
            raise Block("Недопустимый параметр командного файла")
        if any(x in str(argv[0]) for x in '%!"&|^<>'):
            raise Block("Недопустимый путь к командному файлу")
    return [str(x) for x in argv]


def _job(process):
    """A Windows job kills descendants when the last controller handle closes."""
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.CloseHandle.argtypes = [w.HANDLE]
    h = k.CreateJobObjectW(None, None)
    if not h:
        raise Block("ОС не разрешила создать группу процессов")
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, LimitFlags in BasicLimitInformation.
    buf = ctypes.create_string_buffer(144 if ctypes.sizeof(w.HANDLE) == 8 else 112)
    ctypes.c_uint32.from_buffer(buf, 16).value = 0x2000
    if not (
        k.SetInformationJobObject(h, 9, buf, len(buf))
        and k.AssignProcessToJobObject(h, w.HANDLE(int(process._handle)))
    ):
        k.CloseHandle(h)
        raise Block("ОС не разрешила контроль дочернего процесса")
    return lambda: k.CloseHandle(h)


class Child:
    def __init__(self, argv, cwd, env=None):
        self.lines = queue.Queue(256)
        self.closed = threading.Event()
        self.job = None
        self.pipe = None
        guard = None
        options = {}
        argv = command(argv)
        if os.name != "nt":
            guard, self.pipe = os.pipe()
            fds = getattr(_owner, "fds", ())
            options["pass_fds"] = (guard, *fds)
            argv = [
                sys.executable,
                "-IS",
                "-c",
                _GUARD,
                str(guard),
                ",".join(map(str, fds)),
                *argv,
            ]
        try:
            self.proc = sp.Popen(
                argv,
                cwd=cwd,
                stdin=sp.PIPE,
                stdout=sp.PIPE,
                **options,
                stderr=sp.DEVNULL,
                env=env,
                start_new_session=os.name != "nt",
                creationflags=getattr(sp, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            if self.pipe is not None:
                os.close(self.pipe)
            raise Block("Не удалось запустить установленный инструмент") from exc
        finally:
            if guard is not None:
                os.close(guard)
        try:
            if os.name == "nt":
                self.job = _job(self.proc)
        except Exception:
            self.proc.kill()
            self.proc.wait()
            raise
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while not self.closed.is_set():
                line = self.proc.stdout.readline(2_000_001)
                if len(line) > 2_000_000:
                    line = None
                while not self.closed.is_set():
                    try:
                        self.lines.put(line, timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if not line:
                    break
        except (ValueError, OSError):
            pass

    def send(self, data, end=False):
        def write():
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
                if end:
                    self.proc.stdin.close()
            except (OSError, ValueError):
                pass

        threading.Thread(target=write, daemon=True).start()

    def read(self, deadline, check):
        while time.monotonic() < deadline:
            check()
            try:
                line = self.lines.get(timeout=0.1)
                if line is None:
                    raise Block("Ответ инструмента превышает лимит")
                return line
            except queue.Empty:
                if not self.reader.is_alive() and self.lines.empty():
                    return b""
        raise Retry("Истекло время ожидания ответа")

    def close(self):
        if self.closed.is_set():
            return
        self.closed.set()
        if self.job:
            self.job()
        elif os.name != "nt":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.close(self.pipe)
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=5)
        self.reader.join(2)
        for pipe in (self.proc.stdout, self.proc.stdin):
            try:
                pipe.close()
            except OSError:
                pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
