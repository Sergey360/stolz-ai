"""Disposable OS pseudo terminals for the CLI tests, independent of the app."""

import os
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Some CI hosts supply redirected parent pipes as the child's default handles.
# Attach the actual pseudo console explicitly, just as a foreground shell does.
_WINDOWS_SHELL = """
import ctypes as c
from ctypes import wintypes as w
import msvcrt, os, signal, subprocess, sys
k = c.WinDLL("kernel32", use_last_error=True)
signal.signal(signal.SIGINT, lambda *_: None)
def mode(stream):
    result = w.DWORD()
    handle = w.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
    if not k.GetConsoleMode(handle, c.byref(result)):
        raise c.WinError(c.get_last_error())
    return result.value
with open("CONIN$", "rb", buffering=0) as source, open("CONOUT$", "wb", buffering=0) as sink:
    if sys.argv[1:2] == ["--cmd-baseline"]:
        # cmd.exe itself can clear ENABLE_MOUSE_INPUT, even for "ver".
        # Compare batch-file runs with this shell's stock mode. All direct
        # launches compare against the original, untouched ConPTY settings.
        sys.argv.pop(1)
        subprocess.run([os.environ["COMSPEC"],"/d","/c","ver"], stdin=source, stdout=sink, stderr=sink, check=True)
    initial = mode(source), mode(sink)
    result = subprocess.run(sys.argv[1:], stdin=source, stdout=sink, stderr=sink, check=False)
    if initial != (mode(source), mode(sink)):
        sink.write(b"CONSOLE-MODES-CHANGED")
        sys.exit(124)
    sys.exit(result.returncode)
"""


class Console:
    def __init__(self, argv, *, width=80, height=24, env=None):
        self.output = queue.Queue()
        self.pending = b""
        self.transcript = bytearray()
        self.input = self.reader = None
        self.process = None
        self.started = time.monotonic()
        options = {**os.environ, "TERM": "xterm-256color", "PYTHONUTF8": "1", **(env or {})}
        if sys.platform == "win32":
            self._windows(argv, options, width, height)
        else:
            import pty
            import termios

            self.reader, self.slave = pty.openpty()
            self.input = self.reader
            self.original = termios.tcgetattr(self.slave)
            self.resize(width, height)
            self.process = subprocess.Popen(
                argv,
                cwd=ROOT,
                stdin=self.slave,
                stdout=self.slave,
                stderr=self.slave,
                env=options,
                start_new_session=True,
            )
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self):
        try:
            while data := os.read(self.reader, 8192):
                self.output.put(data)
        except OSError:
            pass
        finally:
            self.output.put(b"")

    def send(self, data):
        data = data if isinstance(data, bytes) else data.encode("utf-8")
        while data:
            data = data[os.write(self.input, data) :]

    def expect(self, marker, seconds=8):
        if isinstance(marker, str):
            marker = marker.encode("utf-8")
        end = time.monotonic() + seconds
        while marker not in self.pending:
            try:
                chunk = self.output.get(timeout=max(0, end - time.monotonic()))
            except queue.Empty:
                break
            if not chunk:
                break
            self.pending += chunk
            self.transcript.extend(chunk)
        pos = self.pending.find(marker)
        if pos < 0:
            # Tests use only the synthetic profile. Never dump a real pane.
            screen = self.pending[-720:].decode("utf-8", "replace")
            raise AssertionError(f"Expected {marker!r}, last output {screen!r}")
        result, self.pending = self.pending[: pos + len(marker)], self.pending[pos + len(marker) :]
        return result

    def resize(self, width, height):
        if sys.platform == "win32":
            if self.kernel.ResizePseudoConsole(self.hpc, width | height << 16):
                raise OSError("ResizePseudoConsole")
        else:
            import termios

            termios.tcsetwinsize(self.slave, (height, width))

    def wait(self, seconds=8):
        if sys.platform == "win32":
            import ctypes as c

            if self.kernel.WaitForSingleObject(self.process, round(seconds * 1000)):
                raise TimeoutError("terminal process did not stop")
            code = c.c_ulong()
            self.kernel.GetExitCodeProcess(self.process, c.byref(code))
            return code.value
        return self.process.wait(timeout=seconds)

    def restored(self):
        if sys.platform == "win32":
            # A second check in the child compares both Windows console modes.
            return True
        import termios

        return self.original == termios.tcgetattr(self.slave)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if sys.platform == "win32":
                if self.kernel.WaitForSingleObject(self.process, 20) != 0:
                    self.kernel.TerminateProcess(self.process, 123)
                self.kernel.CloseHandle(self.process)
                os.close(self.input)
                self.kernel.ClosePseudoConsole(self.hpc)
            else:
                if self.process.poll() is None:
                    self.process.kill()
                    self.process.wait(timeout=3)
                os.close(self.slave)
        finally:
            self.thread.join(timeout=2)
            os.close(self.reader)

    def _windows(self, argv, env, width, height):
        import ctypes as c
        import msvcrt
        from ctypes.wintypes import BOOL, DWORD, HANDLE, LPVOID, LPWSTR, WORD

        class Startup(c.Structure):
            _fields_ = [
                ("cb", DWORD),
                ("reserved", LPWSTR),
                ("desktop", LPWSTR),
                ("title", LPWSTR),
                ("x", DWORD),
                ("y", DWORD),
                ("width", DWORD),
                ("height", DWORD),
                ("xchars", DWORD),
                ("ychars", DWORD),
                ("fill", DWORD),
                ("flags", DWORD),
                ("show", WORD),
                ("unused", WORD),
                ("reserved2", LPVOID),
                ("input", HANDLE),
                ("output", HANDLE),
                ("err", HANDLE),
                ("attributes", LPVOID),
            ]

        class Child(c.Structure):
            _fields_ = [("process", HANDLE), ("thread", HANDLE), ("pid", DWORD), ("tid", DWORD)]

        self.kernel = k = c.WinDLL("kernel32", use_last_error=True)
        k.CreatePipe.argtypes = [c.POINTER(HANDLE), c.POINTER(HANDLE), LPVOID, DWORD]
        k.CreatePseudoConsole.argtypes = [DWORD, HANDLE, HANDLE, DWORD, c.POINTER(HANDLE)]
        k.ClosePseudoConsole.argtypes = [HANDLE]
        k.ResizePseudoConsole.argtypes = [HANDLE, DWORD]
        k.UpdateProcThreadAttribute.argtypes = [
            LPVOID,
            DWORD,
            c.c_size_t,
            LPVOID,
            c.c_size_t,
            LPVOID,
            LPVOID,
        ]
        k.InitializeProcThreadAttributeList.argtypes = [LPVOID, DWORD, DWORD, c.POINTER(c.c_size_t)]
        k.DeleteProcThreadAttributeList.argtypes = [LPVOID]
        k.CloseHandle.argtypes = [HANDLE]
        k.WaitForSingleObject.argtypes = [HANDLE, DWORD]
        k.TerminateProcess.argtypes = [HANDLE, DWORD]
        k.GetExitCodeProcess.argtypes = [HANDLE, c.POINTER(DWORD)]
        k.CreateProcessW.argtypes = [
            LPWSTR,
            LPWSTR,
            LPVOID,
            LPVOID,
            BOOL,
            DWORD,
            LPVOID,
            LPWSTR,
            c.POINTER(Startup),
            c.POINTER(Child),
        ]

        def ok(result):
            if not result:
                raise c.WinError(c.get_last_error())

        self.hpc = HANDLE()
        r, w, rout, wout = HANDLE(), HANDLE(), HANDLE(), HANDLE()
        ok(k.CreatePipe(c.byref(r), c.byref(w), None, 0))
        ok(k.CreatePipe(c.byref(rout), c.byref(wout), None, 0))
        result = k.CreatePseudoConsole(width | height << 16, r, wout, 0, c.byref(self.hpc))
        k.CloseHandle(r)
        k.CloseHandle(wout)
        if result:
            k.CloseHandle(w)
            k.CloseHandle(rout)
            raise OSError("ConPTY unavailable", result)
        self.reader = msvcrt.open_osfhandle(rout.value, os.O_RDONLY | os.O_BINARY)
        self.input = msvcrt.open_osfhandle(w.value, os.O_WRONLY | os.O_BINARY)
        size = c.c_size_t()
        k.InitializeProcThreadAttributeList(None, 1, 0, c.byref(size))
        attributes = c.create_string_buffer(size.value)
        ok(k.InitializeProcThreadAttributeList(attributes, 1, 0, c.byref(size)))
        try:
            ok(
                k.UpdateProcThreadAttribute(
                    attributes, 0, 0x20016, self.hpc, c.sizeof(HANDLE), None, None
                )
            )
            settings = Startup(cb=c.sizeof(Startup), attributes=c.addressof(attributes))
            child = Child()
            command = c.create_unicode_buffer(
                subprocess.list2cmdline([sys.executable, "-IB", "-c", _WINDOWS_SHELL, *argv])
            )
            environment = c.create_unicode_buffer(
                "\0".join(
                    f"{key}={value}"
                    for key, value in sorted(env.items(), key=lambda row: row[0].upper())
                )
                + "\0"
            )
            ok(
                k.CreateProcessW(
                    None,
                    command,
                    None,
                    None,
                    False,
                    0x80000 | 0x400,
                    environment,
                    str(ROOT),
                    c.byref(settings),
                    c.byref(child),
                )
            )
            k.CloseHandle(child.thread)
            self.process = HANDLE(child.process)
        finally:
            k.DeleteProcThreadAttributeList(attributes)
