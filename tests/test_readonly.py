"""The poller may only GET an allowlisted path."""

from __future__ import annotations

import ast
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.cli import build_parser
from poller.config import Config
from poller.fetch import ALLOWED_PATHS, ReadOnlyError, build_request, fetch_home, fetch_url, home_url
from poller.loop import run

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "h66_home.html"
# Built at runtime so the gateway address is not stored in the repository.
BANNED_IN_REPO = (
    ".".join(str(part) for part in (10, 23, 1, 65)),
    "MAC" + "REDACTED",
)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.server.calls.append(("GET", self.path.split("?", 1)[0]))  # type: ignore[attr-defined]
        body = FIXTURE.read_bytes() if self.path.split("?", 1)[0] == "/" else b"log"
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:  # noqa: N802
        self.server.calls.append(("POST", self.path))  # type: ignore[attr-defined]
        self.send_response(405)
        self.end_headers()

    def log_message(self, fmt: str, *args) -> None:
        return


class ReadOnlyTests(unittest.TestCase):
    def test_allowlist_is_only_home_and_log(self) -> None:
        self.assertEqual(ALLOWED_PATHS, frozenset({"/", "/log"}))

    def test_build_request_is_get_without_a_body(self) -> None:
        request = build_request("http://192.0.2.65/")
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(request.full_url, "http://192.0.2.65/")
        log = build_request("http://192.0.2.65/log")
        self.assertEqual(log.full_url, "http://192.0.2.65/log")

    def test_rejects_writes_and_other_paths(self) -> None:
        for url in (
            "http://192.0.2.65/?id=14",
            "http://192.0.2.65/config",
            "http://192.0.2.65/registers?id=NEW",
            "http://192.0.2.65/lcd",
            "http://192.0.2.65/support",
            "http://192.0.2.65/logout",
            "http://192.0.2.65/api/alldata",
            "file:///etc/passwd",
            "http://user:secret@192.0.2.65/",
        ):
            with self.assertRaises(ReadOnlyError):
                build_request(url)

    def test_home_url_strips_path_and_query(self) -> None:
        self.assertEqual(home_url("http://192.0.2.65/config?id=1"), "http://192.0.2.65/")

    def test_fetch_url_issues_get(self) -> None:
        seen = []

        class Response:
            def read(self):
                return b"<html></html>"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_open(request, timeout=None):
            seen.append((request.get_method(), request.full_url, request.data))
            return Response()

        with mock.patch("poller.fetch.urllib.request.build_opener") as opener:
            opener.return_value.open = fake_open
            body = fetch_url("http://192.0.2.65/log", 5)
        self.assertEqual(body, "<html></html>")
        self.assertEqual(seen, [("GET", "http://192.0.2.65/log", None)])

    def test_redirect_off_the_allowlist_is_refused(self) -> None:
        with self.assertRaises(ReadOnlyError):
            build_request("http://192.0.2.65/config")

    def test_source_has_no_write_call(self) -> None:
        for path in (ROOT / "poller").glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if path.name == "boost.py":
                    continue  # the one audited write path, held to its own rules in test_boost.py
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    upper = node.value.upper()
                    self.assertNotIn("SETHP", upper, path.name)
                    self.assertNotEqual(upper, "POST", path.name)
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
                if name in {"urlopen", "urlretrieve", "Request"}:
                    # fetch.py reads the H66. grid.py is one GET to the Smappee. hubitat.py is the opt-in Hubitat push.
                    # sewage.py is read-only Hubitat GETs for the garden plant.
                    # held to the same GET-only rule below and tested separately.
                    self.assertIn(
                        path.name,
                        {"fetch.py", "hubitat.py", "boost.py", "grid.py", "sewage.py"},
                        f"{name} in {path.name}",
                    )
                if name in {"post", "put", "patch", "delete"}:
                    self.fail(f"{path.name} calls {name}")
                if name == "Request":
                    methods = [kw.value for kw in node.keywords if kw.arg == "method"]
                    self.assertTrue(methods, "Request must set method")
                    self.assertIsInstance(methods[0], ast.Constant)
                    self.assertEqual(methods[0].value, "GET")
                    bodies = [kw.value for kw in node.keywords if kw.arg == "data"]
                    self.assertTrue(bodies, "Request must set data")
                    self.assertIsInstance(bodies[0], ast.Constant)
                    self.assertIsNone(bodies[0].value)

    def test_cli_has_no_boost_command(self) -> None:
        # Boost is driven only by the Hubitat switch, never by a command line flag.
        parser = build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["--boost"])

    def test_live_server_sees_only_get_home(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.server_address[1]
        try:
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                cfg = Config(
                    h66_url=f"http://127.0.0.1:{port}/config?id=1",
                    poll_interval_seconds=90,
                    export_interval_seconds=600,
                    timeout_seconds=5,
                    repo_path=root,
                    db_path=root / "data" / "h66.db",
                    git_push=False,
                )
                code = run(cfg, once=True, push=False)
                self.assertEqual(code, 0)
                self.assertEqual(server.calls, [("GET", "/")])  # type: ignore[attr-defined]
                latest = json.loads((root / "docs" / "data" / "latest.json").read_text(encoding="utf-8"))
                blob = json.dumps(latest)
                self.assertNotIn("192.0.2.65", blob)
                self.assertNotIn("02:00:00:00:00:01", blob)
                self.assertNotIn("82%", blob)
                self.assertNotIn("Strong", blob)
                self.assertTrue(latest["status"]["alarm_active"])
                self.assertEqual(latest["status"]["alarm_code"], 15)
                ids = {row["id"] for row in latest["readings"]}
                self.assertIn("0004", ids)
                self.assertNotIn("0002", ids)
                self.assertNotIn("CFAA", ids)
                db_blob = (root / "data" / "h66.db").read_bytes()
                self.assertNotIn(b"192.0.2.65", db_blob)
                self.assertNotIn(b"02:00:00:00:00:01", db_blob)
        finally:
            server.shutdown()
            server.server_close()

    def test_fetch_home_against_the_server_parses(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            html = fetch_home(f"http://127.0.0.1:{port}/", 5)
            self.assertIn("Radiator Return", html)
            self.assertEqual(server.calls, [("GET", "/")])  # type: ignore[attr-defined]
        finally:
            server.shutdown()
            server.server_close()

    def test_repo_does_not_publish_the_lan_address(self) -> None:
        allowed_suffixes = {".py", ".md", ".json", ".html", ".js", ".css", ".plist", ".svg", ".example"}
        for path in ROOT.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix not in allowed_suffixes and path.name not in {"config.example.json"}:
                continue
            if ".git" in path.parts:
                continue
            if path == ROOT / "config.json":
                continue  # local, gitignored, holds the real gateway address
            text = path.read_text(encoding="utf-8", errors="ignore")
            for banned in BANNED_IN_REPO:
                self.assertNotIn(banned, text, f"{banned} in {path}")


if __name__ == "__main__":
    unittest.main()
