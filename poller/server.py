"""A small read-only web server for the local live dashboard.

It runs as a daemon thread inside the poller, so there is still one process.
Static files come from ``docs/``. Anything under ``/data/`` that the poller has
built is served from memory, so a 15 second poll never touches the disk or git.
Only GET and HEAD are answered. The server never talks to the heat pump.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

log = logging.getLogger("h66poller.server")

LIVE_POINT_SECONDS = 60


class LiveCache:
    """Latest JSON documents, as bytes, shared between the poller and the server."""

    def __init__(self, live_interval_seconds: int) -> None:
        self.live_interval_seconds = live_interval_seconds
        self._lock = threading.Lock()
        self._docs: dict[str, bytes] = {}
        self._objects: dict[str, dict] = {}

    def set(self, name: str, payload: dict) -> None:
        body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        with self._lock:
            self._objects[name] = payload
            self._docs[name] = body

    def get(self, name: str) -> bytes | None:
        with self._lock:
            return self._docs.get(name)

    def get_object(self, name: str) -> dict | None:
        with self._lock:
            return self._objects.get(name)

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._docs)

    def set_all(self, docs: dict[str, dict]) -> None:
        for name, payload in docs.items():
            if name == "latest.json":
                self.set_latest(payload)
            else:
                self.set(name, payload)

    def _mark_payload(self, name: str, payload: dict) -> dict:
        if name == "latest.json":
            payload = dict(payload)
            payload["live_interval_seconds"] = self.live_interval_seconds
        return payload

    def set_latest(self, payload: dict) -> None:
        self.set("latest.json", self._mark_payload("latest.json", payload))

    def append_series_point(self, point: dict, updated: str) -> None:
        """Add one reading to the in-memory 24 hour graph, at most one a minute."""
        from datetime import datetime, timedelta

        doc = self.get_object("series-24h.json")
        if not doc:
            return
        points = list(doc.get("points") or [])
        stamp = datetime.fromisoformat(point["t"].replace("Z", "+00:00"))
        if points:
            last = datetime.fromisoformat(points[-1]["t"].replace("Z", "+00:00"))
            if (stamp - last).total_seconds() < LIVE_POINT_SECONDS and not _state_changed(points[-1], point):
                return
        points.append(point)
        cutoff = (stamp - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        points = [item for item in points if item["t"] >= cutoff]
        fresh = dict(doc)
        fresh["points"] = points
        fresh["to"] = point["t"]
        fresh["from"] = cutoff
        fresh["updated"] = updated
        self.set("series-24h.json", fresh)


_STATE_KEYS = ("compressor", "valve", "pump_cold", "pump_heat", "pump_rad", "add1", "add2", "alarm")


def _state_changed(previous: dict, current: dict) -> bool:
    return any(previous.get(key) != current.get(key) for key in _STATE_KEYS)


def _make_handler(docs_dir: Path, cache: LiveCache):
    root = docs_dir.resolve()

    class Handler(BaseHTTPRequestHandler):
        server_version = "h66-live/1.0"
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep the poller log quiet
            return

        def _send(self, status: int, body: bytes, content_type: str, *, no_store: bool, head: bool) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if no_store:
                self.send_header("Cache-Control", "no-store")
            else:
                self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if not head:
                self.wfile.write(body)

        def _serve(self, head: bool) -> None:
            path = unquote(urlsplit(self.path).path)
            if path.startswith("/data/"):
                name = path[len("/data/"):]
                if "/" not in name and name.endswith(".json"):
                    body = cache.get(name)
                    if body is not None:
                        self._send(200, body, "application/json; charset=utf-8", no_store=True, head=head)
                        return
            if path == "/" or path == "":
                path = "/index.html"
            target = (root / path.lstrip("/")).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                self._send(404, b"Not found\n", "text/plain; charset=utf-8", no_store=False, head=head)
                return
            if target.is_file():
                kind = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
                if kind.startswith("text/") or kind in {"application/javascript", "application/json"}:
                    kind += "; charset=utf-8"
                no_store = path.startswith("/data/")
                self._send(200, target.read_bytes(), kind, no_store=no_store, head=head)
                return
            self._send(404, b"Not found\n", "text/plain; charset=utf-8", no_store=False, head=head)

        def do_GET(self) -> None:  # noqa: N802
            self._serve(head=False)

        def do_HEAD(self) -> None:  # noqa: N802
            self._serve(head=True)

    return Handler


def start_server(docs_dir: Path, cache: LiveCache, *, bind: str, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((bind, port), _make_handler(docs_dir, cache))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, name="h66-live-server", daemon=True)
    thread.start()
    log.info("local live server on %s:%s", bind, port)
    return server
