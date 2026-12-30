"""Decode the entire MP4 with explicit local handles and resource limits."""

import os
import subprocess
import sys
import tempfile

from . import studio_media
from .paths import Block

RAM = 768 * 1024 * 1024
TIMEOUT = 15
# A separate Python child sets POSIX limits. preexec_fn can deadlock the threaded service.
LIMITS = """import os, resource, sys
for kind, value in ((resource.RLIMIT_AS,int(sys.argv[1])), (resource.RLIMIT_CPU,14)):
    maximum = resource.getrlimit(kind)[1]
    capped = value if maximum == resource.RLIM_INFINITY else min(maximum, value)
    resource.setrlimit(kind,(capped,capped))
os.execv(sys.argv[2], sys.argv[2:])"""


def constrain_windows(proc, message):
    import ctypes
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.CloseHandle.argtypes = [w.HANDLE]
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise Block(message)
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION. Kill-on-close plus process commit limit.
    wide = ctypes.sizeof(w.HANDLE) == 8
    buf = ctypes.create_string_buffer(144 if wide else 112)
    ctypes.c_uint32.from_buffer(buf, 16).value = 0x2100
    ctypes.c_size_t.from_buffer(buf, 112 if wide else 96).value = RAM
    if not (k.SetInformationJobObject(job, 9, buf, len(buf))
            and k.AssignProcessToJobObject(job, w.HANDLE(int(proc._handle)))):
        k.CloseHandle(job)
        if proc.poll() == 0:
            return None
        raise Block(message)
    return lambda: k.CloseHandle(job)


def validate_timeline(out, expected, message):
    """Use decoded PTS, durations and frame geometry, independently of MP4 headers."""
    base, ends, counts = {}, {}, {0: 0, 1: 0}
    size = f"{expected['width']}x{expected['height']}".encode("ascii")
    if len(out) > 1024 * 1024 or b"#dimensions 0: " + size not in out.splitlines():
        raise Block(message)
    for line in out.splitlines():
        if line.startswith(b"#tb "):
            stream, scale = line[4:].split(b": ")
            top, bottom = map(int, scale.split(b"/"))
            if top <= 0 or bottom <= 0:
                raise Block(message)
            base[int(stream)] = 1000 * top / bottom
        elif not line.startswith(b"#"):
            index, _, start, length = map(int, line.split(b",", 4)[:4])
            pts, duration = start * base[index], length * base[index]
            # Allow for timestamp rounding and an AAC frame of encoder delay.
            if duration <= 0 or abs(pts - ends.get(index, 0)) > (2 if index == 0 else 80):
                raise Block(message)
            counts[index] += 1
            ends[index] = pts + duration
    if (counts[0] != expected["frames"] or (1 in ends) != ("audioMs" in expected)
            or abs(ends[0] - expected["durationMs"]) > 2 or ends[0] > 60000
            or 1 in ends and (abs(ends[1] - expected["audioMs"]) > 100 or ends[1] > 60200)):
        raise Block(message)


def check(data, expected, message):
    argv = [studio_media.decoder(), "-v", "error", "-nostdin", "-max_alloc", "67108864", "-xerror",
            "-max_pixels", "2073600", "-protocol_whitelist", "fd", "-codec_whitelist", "h264,aac",
            "-f", "mov", "-enable_drefs", "0", "-threads", "1", "-i", "fd:",
            "-map", "0:v:0", "-map", "0:a:0?", "-frames:v", "1801", "-frames:a", "3001",
            "-fps_mode", "passthrough", "-threads", "1", "-nostats", "-enc_time_base:v", "demux",
            "-c:v", "wrapped_avframe", "-f", "framecrc", "pipe:1"]
    if os.name != "nt":
        argv = [sys.executable, "-I", "-S", "-c", LIMITS, str(RAM), *argv]
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
    data.file.flush()
    data.file.seek(0)
    try:
        with tempfile.TemporaryDirectory() as isolated:
            process = subprocess.Popen(argv, stdin=data.file, stdout=subprocess.PIPE,
                                       stderr=subprocess.DEVNULL, env=env, cwd=isolated,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            release = None
            try:
                if os.name == "nt":
                    release = constrain_windows(process, message)
                out, _ = process.communicate(timeout=TIMEOUT)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
                if release:
                    release()
        if process.returncode:
            raise Block(message)
        validate_timeline(out, expected, message)
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        raise Block(message) from None
