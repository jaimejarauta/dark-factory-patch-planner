"""Test helpers: start the service in a subprocess and talk HTTP to it (stdlib only)."""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class ServiceProcess:
    """The service as a child process. BASE_URL=http://host:port skips the process."""

    def __init__(self, env=None, data_dir=None, root=ROOT):
        self.root = root
        self.port = free_port()
        self.data_dir = data_dir or tempfile.mkdtemp(prefix="exposure-test-")
        self.env = dict(os.environ, PORT=str(self.port), DATA_DIR=self.data_dir, **(env or {}))
        self.proc = None

    def start(self):
        self.log = open(self.data_dir.rstrip("/") + ".log", "ab")
        self.proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=self.root,
                                     env=self.env, stderr=self.log)
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                st, _ = Client("127.0.0.1", self.port).get("/health")
                if st == 200:
                    return self
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("service did not become healthy")

    def kill(self):
        self.proc.kill()
        self.proc.wait()

    def stop(self, remove=True):
        if self.proc and self.proc.poll() is None:
            self.kill()
        if self.proc:
            self.log.close()
        if remove:
            shutil.rmtree(self.data_dir, ignore_errors=True)

    def client(self):
        return Client("127.0.0.1", self.port)


class Client:
    """One kept-alive connection per thread; a fresh one after any connection error."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self._local = threading.local()

    def _conn(self, fresh=False):
        conn = getattr(self._local, "conn", None)
        if fresh or conn is None:
            if conn is not None:
                conn.close()
            conn = http.client.HTTPConnection(self.host, self.port, timeout=30)
            self._local.conn = conn
        return conn

    def request(self, method, path, body=None, token=None, key=None, raw=None, headers=None):
        h = {}
        if token is not None:
            h["Authorization"] = f"Bearer {token}"
        if key is not None:
            h["Idempotency-Key"] = key
        data = None
        if raw is not None:
            data = raw
        elif body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        for attempt in (0, 1):
            conn = self._conn(fresh=attempt > 0)
            try:
                conn.request(method, path, body=data, headers=h)
                r = conn.getresponse()
                text = r.read()
                break
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError,
                    http.client.CannotSendRequest, http.client.ResponseNotReady):
                if attempt:
                    raise
        if r.will_close:
            conn.close()
            self._local.conn = None
        if not text:
            return r.status, None
        if (r.getheader("Content-Type") or "").startswith("application/json"):
            return r.status, json.loads(text)
        return r.status, text

    def get(self, path, token=None):
        return self.request("GET", path, token=token)

    def post(self, path, body, token=None, key=None, **kw):
        return self.request("POST", path, body=body, token=token, key=key, **kw)
