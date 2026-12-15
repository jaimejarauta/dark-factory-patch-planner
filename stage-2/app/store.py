"""Durable storage: a base document plus an append-only journal (spec section 2).

* `base.json` holds {"gen": n, "doc": <State.to_doc()>}. It is written on reset and import
  (to a temporary file, flushed, then renamed over the old one).
* `journal-<gen>.log` holds one JSON line per accepted request since that base. A line is
  written to the kernel before the response is sent, so it survives a kill of the process
  (and, with FSYNC=1, also a crash of the machine). A torn last line, from a kill in the
  middle of a write, belongs to a request that was never answered and is skipped.
"""
from __future__ import annotations

import json
import os


class Store:
    def __init__(self, directory: str):
        self.dir = directory
        os.makedirs(directory, exist_ok=True)
        self.fsync = os.environ.get("FSYNC", "0") == "1"
        self.gen = 0
        self.fd = None

    def _journal_path(self, gen: int) -> str:
        return os.path.join(self.dir, f"journal-{gen}.log")

    def load(self):
        """Returns (doc or None, [journal entries])."""
        path = os.path.join(self.dir, "base.json")
        doc = None
        if os.path.exists(path):
            with open(path, "rb") as f:
                base = json.loads(f.read())
            self.gen = base["gen"]
            doc = base["doc"]
        entries = []
        jp = self._journal_path(self.gen)
        if os.path.exists(jp):
            with open(jp, "rb") as f:
                data = f.read()
            good = 0
            for line in data.split(b"\n"):
                if not line:
                    continue
                try:
                    entries.append(json.loads(line))
                except ValueError:
                    break  # torn tail: never acknowledged
                good += len(line) + 1
            if good != len(data):
                with open(jp, "r+b") as f:
                    f.truncate(good)
        self._open_journal()
        self._clean_old()
        return doc, entries

    def _open_journal(self):
        if self.fd is not None:
            os.close(self.fd)
        self.fd = os.open(self._journal_path(self.gen), os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                          0o644)

    def _clean_old(self):
        keep = {"base.json", f"journal-{self.gen}.log"}
        for name in os.listdir(self.dir):
            if name not in keep and (name.startswith("journal-") or name.endswith(".tmp")):
                try:
                    os.remove(os.path.join(self.dir, name))
                except OSError:
                    pass

    def write_base(self, doc: dict) -> None:
        gen = self.gen + 1
        tmp = os.path.join(self.dir, "base.json.tmp")
        data = json.dumps({"gen": gen, "doc": doc}, separators=(",", ":")).encode()
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # an empty journal for the new generation exists before the base points at it
        open(self._journal_path(gen), "wb").close()
        os.replace(tmp, os.path.join(self.dir, "base.json"))
        _fsync_dir(self.dir)
        self.gen = gen
        self._open_journal()
        self._clean_old()

    def append(self, entry: dict) -> None:
        line = json.dumps(entry, separators=(",", ":")).encode() + b"\n"
        view = memoryview(line)
        while view:
            n = os.write(self.fd, view)
            view = view[n:]
        if self.fsync:
            os.fdatasync(self.fd) if hasattr(os, "fdatasync") else os.fsync(self.fd)


def _fsync_dir(d: str) -> None:
    try:
        fd = os.open(d, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass
