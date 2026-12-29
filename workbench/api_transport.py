"""Direct, bounded, non-streaming OpenAI-compatible requests. No SDK or retries."""

import base64
import http.client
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
             "images": "/images/generations"}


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
    if protocol == "chat":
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

    def request(self, base, protocol, body, authorize, *, seconds=None, attachments=False):
        parts = urlsplit(address(base))
        endpoint = parts.path + RESOURCES[protocol]
        raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode() if body is not None else None
        if raw and len(raw) > (MAX_BINARY_BODY if attachments else 192 * 1024):
            raise Refused("size")
        timeout = CATALOG_TIMEOUT if protocol == "catalog" else TIMEOUT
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
            if raw:
                headers["Content-Type"] = "application/json"
            credential = authorize()  # re-check task, grant, version and one-time send
            if self.interrupted.is_set() or time.monotonic() >= deadline:
                raise Refused("network")
            if credential:
                headers["Authorization"] = "Bearer " + credential
            conn.request("GET" if raw is None else "POST", endpoint, body=raw, headers=headers)
            with conn.getresponse() as response:
                return self.receive(response, protocol, credential)
        except ssl.SSLError:
            raise Refused("tls") from None
        except (OSError, http.client.HTTPException):
            raise Refused("network") from None
        finally:
            timer.cancel()
            conn.close()
            self.sock = None

    def receive(self, response, protocol, credential):
        status = response.status
        if status != 200:
            if 300 <= status < 400:
                raise Refused("redirect")
            if status in (401, 403):
                raise Refused("auth")
            if status == 429:
                raise Refused("quota")
            if status >= 500 or status == 408:
                raise Refused("server")
            raise Refused("rejected")
        if (len(response.headers.get_all("Content-Type", [])) != 1
                or response.headers.get_content_type() != "application/json"
                or response.getheader("Content-Encoding", "identity") != "identity"):
            raise Refused("format")
        limit = MAX_IMAGE_REPLY if protocol == "images" else MAX_BYTES
        lengths = response.headers.get_all("Content-Length", [])
        transfer = response.headers.get_all("Transfer-Encoding", [])
        if len(lengths) > 1 or transfer and (lengths or transfer != ["chunked"]):
            raise Refused("format")
        if lengths and (not re.fullmatch("[0-9]{1,9}", lengths[0]) or int(lengths[0]) > limit):
            raise Refused("size")
        raw = response.read(limit + 1)
        if self.interrupted.is_set() or lengths and len(raw) != int(lengths[0]):
            raise Refused("network")
        if len(raw) > limit:
            raise Refused("size")
        try:
            obj = json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
            if not isinstance(obj, dict):
                raise ValueError
            if protocol != "catalog":
                self.usage = usage(obj, response.headers, credential)
            if protocol == "images":
                return image_result(obj, credential)
            result = catalog(obj) if protocol == "catalog" else text_result(protocol, obj)
            encoded = json.dumps(result, ensure_ascii=False)
            encoded.encode("utf-8")
            if credential and credential in encoded:
                raise Refused("format")
            return result
        except (KeyError, AttributeError, ValueError, TypeError, RecursionError, Block):
            raise Refused("format") from None
