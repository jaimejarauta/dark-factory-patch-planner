"""HTTP front end (Python standard library only).

Reads Content-Length or chunked bodies with size limits, answers every method (an unknown
one is 405, never 5xx), and writes each response in one send.

Run: PORT=8080 DATA_DIR=./data python -m app.server
"""
from __future__ import annotations

import json
import os
import socket
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .errors import ApiError
from .service import RawBody, RawJson, Request, Service, data_dir, error_body

MAX_BODY = 32 * 1024 * 1024            # any ordinary request
MAX_IMPORT_BODY = 1024 * 1024 * 1024   # POST /_test/import
DRAIN_LIMIT = 64 * 1024 * 1024         # read and drop at most this much of a refused body


class BodyTooLarge(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "exposure"
    sys_version = ""
    timeout = 60
    service: Service = None  # set in main()

    def setup(self):
        super().setup()
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def log_message(self, fmt, *args):  # quiet: one line per request is too slow
        pass

    # every method goes through dispatch
    def __getattr__(self, name):
        if name.startswith("do_"):
            return self.dispatch
        raise AttributeError(name)

    def send_error(self, code, message=None, explain=None):
        """Used by the base class for malformed request lines and headers."""
        self.close_connection = True
        codes = {400: "bad_request", 405: "method_not_allowed", 408: "timeout",
                 414: "uri_too_long", 431: "headers_too_large"}
        # malformed client input never gets a 5xx: an unknown method is 405, anything
        # else the base class would answer with a 5xx (such as 505 for HTTP/2.0) is 400
        if code == 501:
            code = 405
        elif code >= 500:
            code = 400
        try:
            self._send(code, {"error": {"code": codes.get(code, "bad_request"),
                                        "message": message or "bad request"}})
        except OSError:
            pass

    # ---- body ------------------------------------------------------------------------------

    def _limit(self) -> int:
        return MAX_IMPORT_BODY if self.path.split("?")[0] == "/_test/import" else MAX_BODY

    def _read_body(self) -> bytes:
        if self._body is not None:
            return self._body
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        limit = self._limit()
        if "chunked" in te:
            self._body = self._read_chunked(limit)
        else:
            cl = self.headers.get("Content-Length")
            if cl is None or cl.strip() == "":
                self._body = b""
            else:
                cl = cl.strip()
                if not cl.isdigit():
                    self.close_connection = True
                    raise ApiError(400, "bad_request", "bad Content-Length")
                n = int(cl)
                if n > limit:
                    self._unread = n
                    raise BodyTooLarge()
                self._body = self._read_exact(n)
        return self._body

    def _read_exact(self, n: int) -> bytes:
        chunks = []
        while n > 0:
            b = self.rfile.read(min(n, 1 << 20))
            if not b:
                self.close_connection = True
                raise ApiError(400, "bad_request", "body ended early")
            chunks.append(b)
            n -= len(b)
        return b"".join(chunks)

    def _read_chunked(self, limit: int) -> bytes:
        chunks = []
        total = 0
        while True:
            line = self.rfile.readline(1024)
            if not line.endswith(b"\n"):
                self.close_connection = True
                raise ApiError(400, "bad_request", "bad chunk header")
            size_text = line.split(b";")[0].strip()
            try:
                size = int(size_text, 16)
            except ValueError:
                self.close_connection = True
                raise ApiError(400, "bad_request", "bad chunk size") from None
            if size < 0:
                self.close_connection = True
                raise ApiError(400, "bad_request", "bad chunk size")
            if size == 0:
                # trailers until an empty line
                for _ in range(100):
                    t = self.rfile.readline(8192)
                    if t in (b"\r\n", b"\n", b""):
                        break
                return b"".join(chunks)
            total += size
            if total > limit:
                self.close_connection = True
                raise BodyTooLarge()
            chunks.append(self._read_exact(size))
            self.rfile.readline(8)  # CRLF after the chunk

    def _drain(self):
        """Drop an unread body we refused, so the client can read our answer."""
        n = getattr(self, "_unread", 0)
        if n and n <= DRAIN_LIMIT:
            try:
                while n > 0:
                    b = self.rfile.read(min(n, 1 << 20))
                    if not b:
                        break
                    n -= len(b)
            except OSError:
                pass
        self.close_connection = True

    # ---- dispatch --------------------------------------------------------------------------

    def dispatch(self):
        self._body = None
        self._unread = 0
        req = Request(self.command, self.path, self.headers, self._read_body)
        try:
            status, body = self.service.handle(req)
        except BodyTooLarge:
            self._drain()
            status, body = 413, {"error": {"code": "payload_too_large",
                                           "message": "request body is too large"}}
        except ApiError as e:
            status, body = e.status, error_body(e)
        except Exception:
            traceback.print_exc()
            status, body = 500, {"error": {"code": "internal", "message": "internal error"}}
        # a body we never read (refused before the body check) must not be taken as the
        # next request on this connection
        if self._body is None and not self.close_connection:
            te = (self.headers.get("Transfer-Encoding") or "").lower()
            cl = (self.headers.get("Content-Length") or "").strip()
            if "chunked" in te or (cl and cl != "0"):
                try:
                    self._read_body()
                except (BodyTooLarge, ApiError):
                    self._drain()
        self._send(status, body)

    def _send(self, status: int, body) -> None:
        ctype = "application/json"
        if body is None:
            payload = b""
        elif isinstance(body, RawJson):
            payload = body.text.encode()
        elif isinstance(body, RawBody):
            payload, ctype = body.data, body.ctype
        else:
            payload = json.dumps(body, separators=(",", ":")).encode()
        reason = self.responses.get(status, ("",))[0]
        head = [f"HTTP/1.1 {status} {reason}"]
        if payload or status != 204:
            head.append(f"Content-Type: {ctype}")
            head.append(f"Content-Length: {len(payload)}")
        if self.close_connection:
            head.append("Connection: close")
        if self.command == "HEAD":
            payload = b""
        data = ("\r\n".join(head) + "\r\n\r\n").encode() + payload
        self.wfile.write(data)
        self.wfile.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256
    allow_reuse_address = True


def main():
    port = int(os.environ.get("PORT", "8080"))
    service = Service(data_dir())
    Handler.service = service
    httpd = Server(("0.0.0.0", port), Handler)
    print(f"exposure service listening on {port}", file=sys.stderr, flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
