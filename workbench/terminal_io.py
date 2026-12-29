"""Small VT interface over the console supplied by the operating system."""

import codecs
import os
import signal
import sys
from contextlib import ExitStack, contextmanager

from .terminal_output import plain

START_PASTE = "\x1b[200~"
END_PASTE = "\x1b[201~"
ENTER = "\x1b[?1049h\x1b[?2004h\x1b[?25l\x1b[2J\x1b[H"
LEAVE = "\x1b[?2004l\x1b[0m\x1b[?25h\x1b[?1049l"
KEYS = {
    "\x1b[A": "up",
    "\x1b[B": "down",
    "\x1b[C": "right",
    "\x1b[D": "left",
    "\x1bOA": "up",
    "\x1bOB": "down",
    "\x1bOC": "right",
    "\x1bOD": "left",
    "\x1b[5~": "page_up",
    "\x1b[6~": "page_down",
    "\x1b[Z": "backtab",
    "\x1b[H": "home",
    "\x1b[F": "end",
    "\x1bOH": "home",
    "\x1bOF": "end",
    "\x1b[1~": "home",
    "\x1b[4~": "end",
    "\x1b[3~": "delete",
    "\x1b[17~": "send",
    "\x1b[12~": "next_part",
    "\x1bOQ": "next_part",
    "\x1b[13~": "previous_part",
    "\x1bOR": "previous_part",
    "\x1bOS": "receipt",
    "\x1b[14~": "receipt",
    "\x1b[15~": "refresh",
    "\x1b[18~": "options",
    "\x1b[19~": "discard",
    "\x1b[11~": "help",
    "\x1bOP": "help",
    "\x1b[200~": "begin",
    "\x1b[201~": "ignore",
}
C0 = {
    "\x03": "interrupt",
    "\x04": "eof",
    "\x08": "backspace",
    "\x7f": "backspace",
    "\r": "enter",
    "\n": "enter",
    "\t": "tab",
    "\x01": "home",
    "\x05": "end",
    "\x0c": "refresh",
    "\x0e": "new",
    "\x06": "search",
}


class Unsupported(Exception):
    pass


def capable():
    return (
        sys.stdin is not None
        and sys.stdout is not None
        and sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM", "").casefold() not in ("dumb", "unknown")
        and (os.name == "nt" or bool(os.environ.get("TERM")))
    )


class Keys:
    """Parse complete key sequences. Treat pasted or batched input only as data."""

    def __init__(self):
        self.tail = ""
        self.since = 0.0
        self.pasting = False
        self.too_large = False

    def feed(self, data, now):
        if self.pasting and data == "\x03":
            # A damaged paste must not trap the operator in the alternate screen.
            self.tail = ""
            self.pasting = self.too_large = False
            return [("interrupt", "")]
        if self.pasting and not data:
            return []
        if data:
            self.since = now
        buf = self.tail + data
        self.tail = ""
        events = []
        while buf:
            if self.pasting:
                end = buf.find(END_PASTE)
                if end < 0:
                    if len(buf) > 65536:
                        self.too_large = True
                    self.tail = buf[-len(END_PASTE) :] if self.too_large else buf
                    return events
                self.pasting = False
                large = self.too_large or end > 65536
                self.too_large = False
                text = buf[:end].replace("\r\n", "\n").replace("\r", "\n")
                # No keystroke following a paste terminator in the same read
                # is a separate confirmation, even with embedded VT sequences.
                return [("overflow", "")] if large else [("paste", plain(text, multiline=True))]
            if buf[0] == "\x1b":
                match = next((key for key in KEYS if buf.startswith(key)), None)
                if match is not None:
                    action = KEYS[match]
                    buf = buf[len(match) :]
                    if action == "begin":
                        events.clear()
                        self.pasting = True
                    elif action != "ignore":
                        events.append((action, ""))
                    continue
                if any(key.startswith(buf) for key in KEYS) and now - self.since < 0.06:
                    self.tail = buf
                    break
                if buf == "\x1b":
                    events.append(("escape", ""))
                # Ignore unknown escape and modifier sequences as a unit.
                break
            if buf[0] in C0:
                events.append((C0[buf[0]], ""))
                buf = buf[1:]
                continue
            end = 1
            while end < len(buf) and buf[end] not in C0 and buf[end] != "\x1b":
                end += 1
            events.append(("text", plain(buf[:end])))
            buf = buf[end:]
        if len(events) > 1 and any(k in ("text", "tab", "enter") for k, _ in events):
            text = "".join(
                s if k == "text" else "\n" if k == "enter" else " " if k == "tab" else ""
                for k, s in events
            )
            return [("paste", text)]
        if len(events) > 1 or self.tail:
            events = [(k, s) for k, s in events if k not in ("send", "discard")]
        return events


def write(value):
    sys.stdout.write(value)
    sys.stdout.flush()


def size():
    return os.get_terminal_size(sys.stdout.fileno())


def _windows(stack):
    import ctypes as c
    import msvcrt
    from ctypes import wintypes as w

    k = c.WinDLL("kernel32", use_last_error=True)
    for stream, output in ((sys.stdout, True), (sys.stdin, False)):
        handle = w.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
        mode = w.DWORD()
        if not k.GetConsoleMode(handle, c.byref(mode)):
            raise Unsupported()
        desired = (mode.value | 5) if output else ((mode.value & ~0x5F) | 0x280)
        if not k.SetConsoleMode(handle, desired):
            raise Unsupported()
        stack.callback(k.SetConsoleMode, handle, mode.value)
    # ConPTY can represent a committed Unicode character as Alt+numpad:
    # its code unit is on the Alt key-up, which getwch() discards. Read the
    # foreground console's VT events directly and decode UTF-16 incrementally.
    import struct

    record = struct.Struct("<HxxIHHHHI")  # INPUT_RECORD with a KEY_EVENT_RECORD
    buffer = c.create_string_buffer(1024 * record.size)
    decoder = codecs.getincrementaldecoder("utf-16-le")("replace")
    count = w.DWORD()

    def read(timeout):
        wait = k.WaitForSingleObject(handle, max(0, round(timeout * 1000)))
        if wait == 258:  # WAIT_TIMEOUT
            return ""
        if wait or not k.ReadConsoleInputW(handle, buffer, 1024, c.byref(count)):
            raise EOFError()
        chars = bytearray()
        for kind, down, repeats, vk, _, code, _ in record.iter_unpack(
            buffer.raw[: count.value * record.size]
        ):
            if kind == 1 and code and (down or vk == 0x12):
                if len(chars) + 2 * repeats > 131072:
                    raise Unsupported()
                chars.extend(code.to_bytes(2, "little") * repeats)
        return decoder.decode(chars)

    return read


def _unix(stack):
    import select
    import termios
    import tty

    fd = sys.stdin.fileno()
    try:
        original = termios.tcgetattr(fd)
        tty.setraw(fd, termios.TCSANOW)
    except termios.error:
        raise Unsupported() from None
    stack.callback(termios.tcsetattr, fd, termios.TCSANOW, original)
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def read(timeout):
        if not select.select([fd], [], [], timeout)[0]:
            return ""
        data = os.read(fd, 32768)
        if not data:
            raise EOFError()
        return decoder.decode(data)

    return read


@contextmanager
def screen():
    if not capable():
        raise Unsupported()
    with ExitStack() as stack:

        def interrupted(*_):
            raise KeyboardInterrupt

        for name in ("SIGTERM", "SIGHUP", "SIGTSTP", "SIGBREAK"):
            signum = getattr(signal, name, None)
            if signum is not None:
                previous = signal.signal(signum, interrupted)
                stack.callback(signal.signal, signum, previous)
        read = _windows(stack) if os.name == "nt" else _unix(stack)
        stack.callback(write, LEAVE)
        write(ENTER)
        yield read
