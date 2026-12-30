"""Direct, bounded, non-streaming OpenAI-compatible requests. No SDK or retries."""

import base64
import http.client
import io
import json
import re
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from .materials import MAX_BINARY_BODY, MAX_FILE, MAX_IMAGE_REPLY
from .paths import Block, clean


MAX_BYTES = 512 * 1024
MAX_TEXT = 32000
TIMEOUT = 150
CATALOG_TIMEOUT = 15
CONNECT_TIMEOUT = 10
CONNECTING = threading.BoundedSemaphore(2)
RESOURCES = {"chat": "/chat/completions", "responses": "/responses", "catalog": "/models",
             "images": "/images/generations", "messages": "/messages", "messagesCatalog": "/models",
             "asr": "/audio/transcriptions", "speech": "/audio/speech",
             "effect": "/sound-generation?output_format=pcm_24000", "upload": "/files",
             "remove": "/files/{}", "order": "/videos", "status": "/videos/{}",
             "cancel": "/videos/{}/cancel", "download": "/videos/{}/content"}
RAW_JSON = {"asr", "upload", "remove", "order", "status", "cancel"}
BINARY = {"speech": ("audio/wav", "audio/x-wav", "application/octet-stream"),
          "effect": ("audio/pcm", "audio/x-pcm", "application/octet-stream"), "download": ("video/mp4",)}
REMOTE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,159}")


class Refused(Exception):
    """Only these local error codes may cross the HTTP boundary."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def address(value):
    """Accept an origin and plain path segments, never a request URL with parameters."""
    clean(value, 512)
    try:
        if not re.fullmatch(r"https?://[a-zA-Z0-9.\[\]:_-]+(?:/[a-zA-Z0-9._~-]+)*/?", value):
            raise ValueError
        parts = urlsplit(value)
        host = parts.hostname
        if not host or parts.port == 0 or parts.netloc.endswith(":"):
            raise ValueError
        if parts.scheme == "http" and host not in ("127.0.0.1", "::1", "localhost"):
            raise ValueError
        if any(segment in (".", "..") for segment in parts.path.split("/")):
            raise ValueError
        authority = f"[{host}]" if ":" in host else host
        if parts.port is not None:
            authority += ":" + str(parts.port)
        if authority != parts.netloc.lower():
            raise ValueError
        return f"{parts.scheme}://{authority}" + parts.path.rstrip("/")
    except (ValueError, UnicodeError):
        raise Block("Укажите базовый адрес API по HTTPS или локальный HTTP без параметров.") from None


def identifier(value, size=192):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/@:+~-]*", value):
        raise Block("Проверьте идентификатор модели или уровень рассуждения.")
    return clean(value, size)


def payload(protocol, model, effort, instruction, fragment):
    body = {"model": model}
    if protocol == "chat":
        body["messages"] = [
            {"role": "system", "content": instruction},
            {"role": "user", "content": fragment},
        ]
        if effort:
            body["reasoning_effort"] = effort
    elif protocol == "messages":
        body.update(system=instruction, messages=[dict(role="user", content=fragment)], max_tokens=4096)
        if effort:
            body["output_config"] = dict(effort=effort)
    elif protocol == "responses":
        body.update(instructions=instruction, input=fragment, store=False)
        if effort:
            body["reasoning"] = {"effort": effort}
    else:
        raise Block("Неизвестный формат API.")
    return body


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def invalid(_):
    raise ValueError


def catalog(data):
    entries = data["data"]
    if not isinstance(entries, list) or len(entries) > 2000:
        raise Refused("catalog")
    result = {}
    for item in entries:
        name = identifier(item["id"])
        options = item.get("reasoning_efforts") or []
        if not isinstance(options, list) or len(options) > 24 or name in result:
            raise Refused("catalog")
        result[name] = [identifier(opt, 32) for opt in options]
    return result


def usage(data, headers, credential):
    """Report only bounded numeric receipt fields. Unknown spend must stay unknown."""
    result = {}
    counts = data.get("usage")
    if isinstance(counts, dict):
        total = counts.get("total_tokens")
        if total is None and all(type(counts.get(k)) is int and counts[k] >= 0
                                 for k in ("input_tokens", "output_tokens")):
            total = counts["input_tokens"] + counts["output_tokens"]
        if type(total) is int and 0 <= total < 10**12:
            result["tokens"] = total
    prices = headers.get_all("x-litellm-response-cost", [])
    if len(prices) == 1 and re.fullmatch(r"\d{1,7}(?:\.\d{1,20})?(?:[eE]-\d{1,2})?", prices[0]):
        result["usd"] = prices[0]
    return {} if credential and credential in json.dumps(result) else result


def image_result(data, credential):
    if data.get("error") or data.get("tool_calls") or data.get("url"):
        raise Refused("format")
    item, = data["data"]
    if not isinstance(item, dict) or item.get("url") or not isinstance(item.get("b64_json"), str):
        raise Refused("format")
    raw = base64.b64decode(item["b64_json"], validate=True)
    if not raw or len(raw) > MAX_FILE or credential and credential.encode() in raw:
        raise Refused("format")
    return dict(image=raw, reportedModel=identifier(data["model"]) if data.get("model") else None)


def text_result(protocol, data):
    if data.get("error") or data.get("incomplete_details"):
        raise Refused("incomplete")
    if any(data.get(k) for k in ("tool_calls", "tools", "function_call", "required_action")):
        raise Refused("tools")
    if protocol == "messages":
        if (data.get("type") != "message" or data.get("role") != "assistant"
                or data.get("stop_reason") != "end_turn" or not data.get("model")
                or not isinstance(data.get("content"), list) or data.get("stop_sequence") is not None):
            raise Refused("incomplete")
        texts = []
        for part in data["content"]:
            if part.get("type") in ("thinking", "redacted_thinking"):
                continue
            if (part.get("type") != "text" or not isinstance(part.get("text"), str)
                    or part.keys() - {"type", "text", "citations"}):
                raise Refused("tools")
            texts.append(part["text"])
        text = "\n".join(texts)
        effort = (data.get("output_config") or {}).get("effort")
    elif protocol == "chat":
        choice, = data["choices"]
        message = choice["message"]
        if message.get("tool_calls") or message.get("function_call"):
            raise Refused("tools")
        if (choice.get("finish_reason") != "stop" or message["role"] != "assistant"
                or message.get("refusal")):
            raise Refused("incomplete")
        text = message["content"]
        effort = data.get("reasoning_effort")
    else:
        if data.get("status") != "completed":
            raise Refused("incomplete")
        texts = []
        for message in data["output"]:
            if any(message.get(k) for k in ("tool_calls", "function_call", "refusal")):
                raise Refused("tools")
            if message["type"] == "reasoning":
                continue  # never retain or return reasoning traces
            if message["type"] != "message":
                raise Refused("tools")
            if message["role"] != "assistant" or message.get("status", "completed") != "completed":
                raise Refused("incomplete")
            for part in message["content"]:
                if part["type"] != "output_text":
                    raise Refused("incomplete")
                texts.append(part["text"])
        text = "\n".join(texts)
        effort = (data.get("reasoning") or {}).get("effort")
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise Refused("size")
    return dict(text=clean(text, MAX_TEXT),
                reportedModel=identifier(data["model"]) if data.get("model") else None,
                reportedEffort=identifier(effort, 32) if effort else None)


class ReplyReader(io.RawIOBase):
    """Bound each receive, including the first status line, without replaying bytes.

    A blocking Winsock read in another thread may outlive shutdown(SHUT_RDWR).
    The ordinary socket makefile cannot be reused after a timeout. Instead retain
    its reference for HTTPResponse's lifetime and read from the same socket.
    """

    def __init__(self, sock, interrupted, deadline):
        self.sock, self.interrupted, self.deadline = sock, interrupted, deadline
        self.owner = sock.makefile("rb", buffering=0)

    def makefile(self, mode):
        if mode != "rb":
            raise ValueError("read-only")
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        while not self.interrupted.is_set():
            left = self.deadline - time.monotonic()
            if left <= 0:
                break
            self.sock.settimeout(min(left, 0.25))
            try:
                return self.sock.recv_into(buffer)
            except TimeoutError:
                continue
        raise TimeoutError("request interrupted")

    def close(self):
        if not self.closed:
            self.owner.close()
        super().close()


class Call:
    """One outstanding call. Cancellation interrupts an active socket, never retries."""

    def __init__(self):
        self.interrupted = threading.Event()
        self.sock = None
        self.usage = {}

    def stop(self):
        self.interrupted.set()
        sock = self.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def connect(self, conn, deadline):
        # Socket timeouts alone cannot interrupt system DNS. A bounded worker may
        # only establish a connection. It never sees a key, payload or callback.
        if not CONNECTING.acquire(blocking=False):
            raise Refused("network")
        done = threading.Event()
        errors = []

        def open_socket():
            try:
                conn.connect()
            except ssl.SSLError:
                errors.append("tls")
            except Exception:
                errors.append("network")
            finally:
                done.set()
                if self.interrupted.is_set():
                    conn.close()
                CONNECTING.release()

        try:
            threading.Thread(target=open_socket, daemon=True).start()
        except RuntimeError:
            CONNECTING.release()
            raise Refused("network") from None
        while not done.wait(0.05):
            if self.interrupted.is_set() or time.monotonic() >= deadline:
                self.stop()
                raise Refused("network")
        if errors:
            raise Refused(errors[0])
        self.sock = conn.sock
        if self.interrupted.is_set() or self.sock is None:
            raise Refused("network")

    def request(self, base, protocol, body, authorize, *, seconds=None, attachments=False,
                resource=None, sink=None, boundary=None):
        parts = urlsplit(address(base))
        route = RESOURCES[protocol]
        if "{}" in route:
            if not isinstance(resource, str) or not REMOTE_ID.fullmatch(resource):
                raise Refused("format")
            route = route.format(resource)
        if (protocol in BINARY) != (sink is not None):
            raise Refused("format")
        endpoint = parts.path + route
        if boundary:
            if protocol not in ("upload", "asr") or not re.fullmatch("[a-f0-9]{32}", boundary):
                raise Refused("format")
            raw = body
        else:
            raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
        if raw and len(raw) > (MAX_BINARY_BODY if attachments else 192 * 1024):
            raise Refused("size")
        timeout = CATALOG_TIMEOUT if protocol in ("catalog", "messagesCatalog") else TIMEOUT
        if seconds is not None:
            timeout = min(seconds, timeout)
        deadline = time.monotonic() + timeout
        timer = threading.Timer(timeout, self.stop)
        timer.daemon = True
        if parts.scheme == "https":
            conn = http.client.HTTPSConnection(parts.hostname, parts.port,
                                                timeout=min(10, timeout), context=ssl.create_default_context())
        else:
            host = "127.0.0.1" if parts.hostname == "localhost" else parts.hostname
            conn = http.client.HTTPConnection(host, parts.port, timeout=min(10, timeout))
        timer.start()
        try:
            if self.interrupted.is_set():
                raise Refused("network")
            self.connect(conn, min(deadline, time.monotonic() + CONNECT_TIMEOUT))
            self.sock.settimeout(max(0.1, deadline - time.monotonic()))
            if self.interrupted.is_set():
                raise Refused("network")
            headers = {"Accept": "application/json", "Connection": "close", "Host": parts.netloc}
            if sink is not None:
                headers["Accept"] = ", ".join(BINARY[protocol])
            if raw:
                headers["Content-Type"] = "multipart/form-data; boundary=" + boundary if boundary else "application/json"
            credential = authorize()  # re-check task, grant, version and one-time send
            if self.interrupted.is_set() or time.monotonic() >= deadline:
                raise Refused("network")
            if protocol in ("messages", "messagesCatalog"):
                headers["anthropic-version"] = "2023-06-01"
                if credential:
                    headers["x-api-key"] = credential
            elif credential:
                if protocol == "effect":
                    headers["xi-api-key"] = credential
                else:
                    headers["Authorization"] = "Bearer " + credential
            method = "DELETE" if protocol == "remove" else "GET" if raw is None else "POST"
            conn.request(method, endpoint, body=raw, headers=headers)

            def response_reader(sock, *args, **kwargs):
                return http.client.HTTPResponse(ReplyReader(sock, self.interrupted, deadline), *args, **kwargs)

            conn.response_class = response_reader
            with conn.getresponse() as response:
                result = self.receive(response, protocol, credential, sink=sink)
                if protocol == "messages" and (
                        result["reportedModel"] != body["model"] or result.get("reportedEffort")
                        and (body.get("output_config") or {}).get("effort") not in (None, result["reportedEffort"])):
                    raise Refused("format")
                return result
        except ssl.SSLError:
            raise Refused("tls") from None
        except (OSError, http.client.HTTPException):
            raise Refused("network") from None
        finally:
            timer.cancel()
            conn.close()
            self.sock = None

    def receive(self, response, protocol, credential, *, sink=None):
        status = response.status
        if status != 200 and not (protocol in ("order", "upload", "cancel") and status in (201, 202)):
            if 300 <= status < 400:
                raise Refused("redirect")
            if status in (401, 403):
                denied = Refused("auth")
                denied.status = status
                raise denied
            if status == 429:
                raise Refused("quota")
            if status >= 500 or status == 408:
                raise Refused("server")
            if status in (404, 410) and protocol in ("status", "download"):
                raise Refused("expired")
            raise Refused("rejected")
        if (len(response.headers.get_all("Content-Type", [])) != 1
                or response.headers.get_content_type() not in BINARY.get(protocol, ("application/json",))
                or response.getheader("Content-Encoding", "identity") != "identity"
                or response.headers.get_all("Content-Range") or response.headers.get_all("Location")):
            raise Refused("format")
        limit = MAX_IMAGE_REPLY if protocol == "images" else MAX_BYTES
        if sink is not None:
            limit = sink.limit - len(sink)
        lengths = response.headers.get_all("Content-Length", [])
        transfer = response.headers.get_all("Transfer-Encoding", [])
        if len(lengths) > 1 or transfer and (lengths or transfer != ["chunked"]):
            raise Refused("format")
        if lengths and (not re.fullmatch("[0-9]{1,9}", lengths[0]) or int(lengths[0]) > limit):
            raise Refused("size")
        if sink is not None:
            self.usage = usage({}, response.headers, credential)
            count = 0
            while not self.interrupted.is_set():
                block = response.read(min(128 * 1024, limit + 1 - count))
                if not block:
                    break
                count += len(block)
                if count > limit:
                    raise Refused("size")
                sink.append(block)
            if self.interrupted.is_set() or not count or lengths and count != int(lengths[0]):
                raise Refused("network")
            return {}
        raw = response.read(limit + 1)
        if self.interrupted.is_set() or lengths and len(raw) != int(lengths[0]):
            raise Refused("network")
        if len(raw) > limit:
            raise Refused("size")
        try:
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
            if not isinstance(obj, dict):
                raise ValueError
            if protocol not in ("catalog", "messagesCatalog"):
                self.usage = usage(obj, response.headers, credential)
            if protocol in RAW_JSON:
                if obj.get("error") or obj.get("tool_calls") or obj.get("url") or obj.get("download_url"):
                    raise Refused("format")
                if credential and credential in json.dumps(obj, ensure_ascii=False):
                    raise Refused("format")
                return obj
            if protocol == "images":
                return image_result(obj, credential)
            result = catalog(obj) if protocol in ("catalog", "messagesCatalog") else text_result(protocol, obj)
            encoded = json.dumps(result, ensure_ascii=False)
            encoded.encode("utf-8")
            if credential and credential in encoded:
                raise Refused("format")
            return result
        except (KeyError, AttributeError, ValueError, TypeError, RecursionError, Block):
            raise Refused("format") from None
