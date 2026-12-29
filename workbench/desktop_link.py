"""Prove the specific local owner on the same connection before presenting credentials."""

import hmac
import json
import os
import re
import secrets
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

from . import VERSION
from .giga import wire
from .paths import Block, folder, link

ENDPOINT = "/_stolz/window/1"
LIMIT = 8 * 1024 * 1024


class Offline(Exception):
    """The service could not be authenticated. Never retry a mutation here."""


class Refused(Exception):
    def __init__(self, code="operation"):
        self.code = code


def principal():
    if os.name != "nt":
        return str(os.getuid())
    import ctypes
    from ctypes import wintypes

    # A qualified local/domain account name. Fail closed if there is no user.
    get_name = ctypes.WinDLL("secur32").GetUserNameExW
    get_name.argtypes = (ctypes.c_int, wintypes.LPWSTR, ctypes.POINTER(wintypes.ULONG))
    get_name.restype = ctypes.c_ubyte
    buffer = ctypes.create_unicode_buffer(1024)
    count = wintypes.ULONG(len(buffer))
    if not get_name(2, buffer, ctypes.byref(count)) or not buffer.value:
        raise Offline()
    return buffer.value.casefold()


def proof(token, home, port, challenge, version):
    message = wire(
        [ENDPOINT, version, principal(), os.path.normcase(str(home)), port, challenge]
    )
    return hmac.digest(token.encode("ascii"), message.encode("utf-8"), "sha256").hex()


def handshake(handler):
    """A read-only proof, no bearer, application data, cookies or browser clients."""
    headers = handler.headers
    nonce = headers.get("X-Stolz-Nonce", "")
    if (
        handler.request_version != "HTTP/1.1"
        or headers.get("Connection", "").lower() == "close"
        or not re.fullmatch("[0-9a-f]{64}", nonce)
        or any(
            key in headers
            for key in (
                "Content-Length",
                "Transfer-Encoding",
                "Origin",
                "Authorization",
                "Sec-Fetch-Site",
                "Cookie",
            )
        )
    ):
        return handler.send(403, b"{}")
    try:
        server = handler.server
        signature = proof(
            server.token, server.app.home, server.server_port, nonce, VERSION
        )
    except (Offline, OSError):
        return handler.send(403, b"{}")
    handler.send_response(200)
    handler.send_header("Content-Length", "0")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("Connection", "keep-alive")
    handler.send_header("X-Stolz-Proof", signature)
    handler.end_headers()
    handler.window_until = time.monotonic() + 3
    handler.close_connection = False


def registration(home):
    try:
        if home != folder(str(home)):
            raise Offline()
        path = home / "service.json"
        status = path.lstat()
        if (
            link(status)
            or status.st_nlink != 1
            or status.st_size > 2048
            or not path.is_file()
            or sys.platform != "win32"
            and (status.st_uid != os.getuid() or status.st_mode & 0o077)
        ):
            raise Offline()
        info = json.loads(path.read_text("utf-8"))
        port, token = info["port"], info["token"]
        if (
            type(port) is not int
            or not 1 <= port <= 65535
            or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", token)
        ):
            raise Offline()
        return port, token
    except (Block, OSError, TypeError, KeyError, ValueError):
        raise Offline() from None


class Local:
    """One authenticated request per socket. Session credentials stay in this process."""

    def __init__(self, home):
        self.version = VERSION
        self.home = Path(home)
        self.owner = registration(self.home)

    def call(self, endpoint, **data):
        port, token = self.owner
        if registration(self.home) != self.owner:
            raise Offline()
        nonce = secrets.token_hex(32)
        connection = HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            connection.request("GET", ENDPOINT, headers={"X-Stolz-Nonce": nonce})
            response = connection.getresponse()
            if (
                response.status != 200
                or response.length != 0
                or response.will_close
                or response.chunked
                or not hmac.compare_digest(
                    proof(token, self.home, port, nonce, self.version).encode("ascii"),
                    response.getheader("X-Stolz-Proof", "").encode("latin-1"),
                )
            ):
                raise Offline()
            response.read()
            # HTTPConnection normally reconnects automatically after a peer close.
            # A second TCP connection would not have proven who owns it.
            connection.auto_open = False
            if connection.sock is None:
                raise Offline()
            connection.sock.settimeout(16)
            connection.request(
                "POST",
                "/api/" + endpoint,
                wire(data).encode(),
                {
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + token,
                    "Connection": "close",
                },
            )
            response = connection.getresponse()
            if response.length is None or response.length > LIMIT:
                raise Offline()
            result = json.loads(response.read())
            if response.status != 200:
                raise Refused(result.get("code", "operation"))
            return result
        finally:
            connection.close()
