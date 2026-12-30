"""Isolated test HTTP endpoint. Never connects to an external provider."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def completion(text="Check the second line."):
    return dict(model="example-model", choices=[
        dict(finish_reason="stop", message=dict(role="assistant", content=text))
    ])


def answer(text="One small suggestion."):
    return dict(status="completed", model="pinned-2026", output=[
        dict(type="reasoning", summary=[dict(text="not a reply")]),
        dict(type="message", role="assistant", status="completed",
             content=[dict(type="output_text", text=text)]),
    ])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        srv = self.server
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        body = (raw if self.headers.get_content_type() == "multipart/form-data" else json.loads(raw)) if raw else None
        srv.request_headers = dict(self.headers.items())
        srv.calls.append((self.path, body, self.headers.get("Authorization")))
        srv.entered.set()
        if srv.delay:
            srv.release.wait(10)
        if srv.disappear:
            return
        response = srv.response
        if callable(response):
            response = response(self.command, self.path, body, self.headers)
            if response is False:
                return
        if response is None:
            if self.path.endswith("/models"):
                response = dict(data=[{"id": "example-model"}, {"id": "writer", "reasoning_efforts": ["high"]}])
            elif self.path.endswith("/responses"):
                response = answer()
            else:
                response = completion()
        result = response if isinstance(response, bytes) else json.dumps(response).encode()
        self.send_response(srv.code)
        self.send_header("Content-Type", getattr(srv, "mime", "application/json"))
        for price in getattr(srv, "prices", []):
            self.send_header("x-litellm-response-cost", price)
        if srv.redirect:
            self.send_header("Location", srv.redirect)
        self.send_header("Content-Length", str(len(result) + srv.extra))
        self.end_headers()
        try:
            self.wfile.write(result)
        except OSError:
            pass

    do_POST = do_DELETE = do_GET


@contextmanager
def endpoint():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv:
        srv.base = "http://127.0.0.1:" + str(srv.server_port) + "/v1"
        srv.calls = []
        srv.code, srv.extra = 200, 0
        srv.redirect = srv.response = None
        srv.delay = srv.disappear = False
        srv.entered = threading.Event()
        srv.release = threading.Event()
        worker = threading.Thread(target=srv.serve_forever, args=(0.02,))
        worker.start()
        try:
            yield srv
        finally:
            srv.release.set()
            srv.shutdown()
            worker.join(3)
