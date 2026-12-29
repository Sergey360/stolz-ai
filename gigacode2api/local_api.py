"""Opt-in loopback API for native clients. Independent of task UI and database."""

import hmac
import json
import os
import re
import secrets
import select
import socket
import threading
import time
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .api_cli import Failure, invoke
from .api_formats import CHAT, RESPONSES, Output, parse
from .api_key import connection_file
from .files import read
from .lock import Lock
from .policy import policy
from .protocol import wire
from .runner import Block

MAX_BODY = 256 * 1024


def unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError()
    return data


def reject(_):
    raise ValueError()


class Handler(BaseHTTPRequestHandler):
    server_version = "GigaCode2API"
    sys_version = ""
    timeout = 8

    def log_message(self, *args):
        pass

    def json(self, status, data):
        body = wire(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if status >= 400:
            self.send_header("x-should-retry", "false")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if status == 429:
            self.send_header("Retry-After", "1")
        self.end_headers()
        self.wfile.write(body)
        if status >= 400:
            # Windows may reset the connection before the client sees an early
            # rejection if a large upload is still in the receive buffer.
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(0.1)
            deadline = time.monotonic() + 0.2
            try:
                while time.monotonic() < deadline and self.rfile.read1(65536):
                    pass
            except OSError:
                pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self.json(
            code, {"error": Failure(code, "http_error", "Неверный HTTP-запрос.").error}
        )

    def connected(self):
        if self.server.stopping.is_set():
            raise ConnectionAbortedError()
        if select.select([self.connection], [], [], 0)[0]:
            # One request per connection. Never interpret pipelined input as a second call.
            raise ConnectionAbortedError()

    def sse(self, frame):
        body = frame.encode()
        if not self.streaming:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.streaming = True
        self.wfile.write(body)
        self.wfile.flush()

    def validate(self):
        if (
            self.headers.get_all("Host") != [self.server.host]
            or "Origin" in self.headers
        ):
            raise Failure(
                403, "local_only", "Используйте локальный адрес из api.json без Origin."
            )
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not hmac.compare_digest(
            auth[0].encode(), self.server.authorization
        ):
            raise Failure(401, "invalid_api_key", "Нужен ключ текущего запуска API.")
        if "Transfer-Encoding" in self.headers:
            raise Failure(
                400, "invalid_length", "Укажите Content-Length без Transfer-Encoding."
            )
        lengths = self.headers.get_all("Content-Length", [])
        if self.command == "GET":
            if self.path != "/v1/models" or lengths not in ([], ["0"]):
                raise Failure(404, "not_found", "Используйте GET /v1/models.")
            return None
        if self.path not in (CHAT, RESPONSES):
            raise Failure(404, "not_found", "Неизвестный путь API.")
        if (
            self.headers.get_content_type() != "application/json"
            or len(self.headers.get_all("Content-Type", [])) != 1
        ):
            raise Failure(415, "invalid_content_type", "Ожидается application/json.")
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdecimal():
            raise Failure(
                400, "invalid_length", "Укажите единственное значение Content-Length."
            )
        if len(lengths[0]) > 9 or int(lengths[0]) > MAX_BODY:
            raise Failure(413, "request_too_large", "Лимит тела запроса 256 КиБ.")
        raw = self.rfile.read(int(lengths[0]))
        try:
            if len(raw) != int(lengths[0]):
                raise ValueError()
            obj = json.loads(
                raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=reject
            )
            wire(obj).encode("utf-8")
        except (ValueError, RecursionError):
            raise Failure(
                400,
                "invalid_json",
                "Требуется корректный JSON в UTF-8 без повторов ключей.",
            ) from None
        return parse(self.path, obj)

    def dispatch(self):
        self.close_connection = True
        self.streaming = False
        self.output = None
        try:
            request = self.validate()
            if not self.server.slot.acquire(blocking=False):
                raise Failure(429, "busy", "Предыдущий вызов GigaCode ещё выполняется.")
            try:
                self.connected()
                if request:
                    self.output = Output(request, self.sse)
                result = invoke(
                    self.server.home,
                    self.server.agent,
                    request,
                    self.output.delta if request else None,
                    self.connected,
                    self.server.load_policy,
                )
                self.connected()
                if self.output:
                    result = self.output.finish(*result)
                if result is not None:
                    self.json(200, result)
            finally:
                self.server.slot.release()
        except (ConnectionError, socket.timeout):
            return
        except Failure as exc:
            self.fail(exc)
        except Exception:
            self.fail(
                Failure(500, "internal_error", "Не удалось выполнить локальный запрос.")
            )

    def fail(self, exc):
        if self.streaming:
            self.output.error(exc)
        else:
            self.json(exc.status, dict(error=exc.error))

    do_GET = do_POST = dispatch


class Server(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def __init__(self, home, agent, port, key, load_policy):
        self.load_policy = load_policy
        self.home, self.agent = home, agent
        self.authorization = ("Bearer " + key).encode()
        self.slot = threading.BoundedSemaphore(1)
        self.connections = threading.BoundedSemaphore(24)
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def process_request(self, sock, address):
        if self.connections.acquire(blocking=False):
            super().process_request(sock, address)
        else:
            self.shutdown_request(sock)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()

    def handle_error(self, request, client_address):
        # A broken pipe during an error response must not print request data.
        pass

    def server_close(self):
        self.stopping.set()
        super().server_close()


@contextmanager
def local_server(home, agent=None, port=8765, *, load_policy=policy):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt" and home.stat().st_mode & 0o077:
        raise Block("Для API нужен личный каталог с правами 0700.")
    lock = Lock(home / "api.lock")
    try:
        key = secrets.token_urlsafe(32)
        try:
            server = Server(home, agent, port, key, load_policy)
        except (OSError, OverflowError):
            raise Block(
                "Не удалось открыть локальный порт API. Укажите другой --port."
            ) from None
        with server:
            url = f"http://{server.host}/v1"
            with connection_file(home, wire(dict(base_url=url, api_key=key)).encode()):
                try:
                    yield server
                finally:
                    server.stopping.set()
    finally:
        lock.close()


def show_models(home, *, command="giga2api"):
    """Local CLI helper for a workstation without an SDK. Never print the key."""
    try:
        cfg = json.loads(read(home / "api.json") or "{}")
        match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})/v1", cfg["base_url"])
        if not match or not re.fullmatch(r"[\w-]{43}", cfg["api_key"], re.ASCII):
            raise ValueError()
        client = HTTPConnection("127.0.0.1", int(match[1]), timeout=1810)
        try:
            client.request(
                "GET",
                "/v1/models",
                headers={"Authorization": "Bearer " + cfg["api_key"]},
            )
            reply = client.getresponse()
            body = json.loads(reply.read(2_000_000))
            if reply.status != 200:
                code = body["error"]["code"]
                if not re.fullmatch("[a-z_]{1,40}", code):
                    raise ValueError()
                if code == "login_required":
                    raise Block("Войдите в GigaCode и повторите запрос.")
                raise Block("API · " + code + ". См. local-api.md.")
            for model in body["data"]:
                print(
                    wire(
                        dict(
                            id=model["id"], reasoning_efforts=model["reasoning_efforts"]
                        )
                    )
                )
            if not body["data"]:
                print("У текущей учётной записи нет доступных моделей.")
        finally:
            client.close()
    except (OSError, KeyError, ValueError, TypeError, HTTPException, OverflowError):
        raise Block(f"Сначала запустите {command} в том же профиле.") from None


def serve(home, agent, port, *, load_policy=policy, title="GigaCode2API"):
    with local_server(home, agent, port, load_policy=load_policy) as server:
        print(
            f"{title} · http://{server.host}/v1\nНастройки клиента · {home / 'api.json'}\nОстановка · Ctrl+C",
            flush=True,
        )
        try:
            server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            pass
