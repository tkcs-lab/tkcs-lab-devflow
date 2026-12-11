"""Relay the pinned client's requests to one loopback Bifrost chat endpoint."""

import hmac
import json
from contextlib import contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4


CHAT = "/openai/chat/completions"
REQUEST_HEADERS = ("Content-Type", "Accept", "X-Session-Id", "X-Session-Affinity")
RESPONSE_HEADERS = ("Content-Type", "Content-Encoding")
MAX_BODY = 64 * 1024 * 1024


@contextmanager
def local_gateway(host, port, *, model=None):
    route = uuid4().hex
    route_path = f"/{route}{CHAT}".encode()

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, fmt, *args):
            pass

        def reply_error(self, status, message):
            body = json.dumps({"error": {"message": message}}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if not hmac.compare_digest(self.path.encode(), route_path) or "Origin" in self.headers:
                self.reply_error(404, "the local Bifrost route accepts chat completions only")
                return
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or self.headers.get("Transfer-Encoding"):
                self.reply_error(400, "the local Bifrost route requires a fixed-length request")
                return
            if len(length) > len(str(MAX_BODY)) or int(length) > MAX_BODY:
                self.reply_error(413, "the local Bifrost request exceeds the relay size limit")
                return
            size = int(length)
            body = self.rfile.read(size)
            if len(body) != size:
                self.reply_error(400, "the local Bifrost request ended before its declared length")
                return
            if model is not None:
                try:
                    request = json.loads(body)
                    if not isinstance(request, dict) or request.get("model") != model:
                        raise ValueError
                    # Forward one interpretation of the model field even if the request had duplicate keys.
                    body = json.dumps(request, allow_nan=False).encode()
                except (ValueError, RecursionError):
                    self.reply_error(400, "the worker relay requires the configured local model")
                    return
            request_headers = {name: self.headers[name] for name in REQUEST_HEADERS if name in self.headers}
            # http.client never follows redirects. Do not pass Location on to the inference client.
            connection = HTTPConnection(host, port, timeout=300)
            try:
                try:
                    connection.request("POST", CHAT, body=body, headers=request_headers)
                    response = connection.getresponse()
                except (OSError, HTTPException):
                    self.reply_error(400, "the local Bifrost gateway is unavailable")
                    return
                if 300 <= response.status < 400:
                    self.reply_error(400, "the local Bifrost gateway returned a redirect, which is disabled")
                    return
                self.send_response(response.status)
                for name in RESPONSE_HEADERS:
                    if name in response.headers:
                        self.send_header(name, response.headers[name])
                self.end_headers()
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
            except (OSError, HTTPException):
                # The client may close the stream on cancellation. Closing upstream ends that request.
                return
            finally:
                connection.close()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/{route}/openai"
        finally:
            server.shutdown()
            thread.join()
