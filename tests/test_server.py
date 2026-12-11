"""The local live server: memory-backed /data, no-store, read-only, contained."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.server import LiveCache, start_server


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "docs" / "data").mkdir(parents=True)
        (root / "docs" / "index.html").write_text("<h1>hi</h1>", encoding="utf-8")
        (root / "docs" / "data" / "disk.json").write_text('{"disk": true}', encoding="utf-8")
        (root / "secret.txt").write_text("no", encoding="utf-8")
        self.cache = LiveCache(15)
        self.cache.set_all({"latest.json": {"sample": False, "updated": "a"}})
        self.server = start_server(root / "docs", self.cache, bind="127.0.0.1", port=0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def get(self, path: str):
        return urllib.request.urlopen(self.base + path, timeout=5)

    def test_latest_is_live_marked_no_store_and_follows_the_cache(self) -> None:
        with self.get("/data/latest.json") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            body = json.load(response)
        self.assertEqual(body["live_interval_seconds"], 15)
        self.cache.set_latest({"sample": False, "updated": "b"})
        with self.get("/data/latest.json") as response:
            self.assertEqual(json.load(response)["updated"], "b")

    def test_static_files_and_disk_fallback(self) -> None:
        with self.get("/") as response:
            self.assertIn(b"<h1>hi</h1>", response.read())
        with self.get("/data/disk.json") as response:
            self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_series_append_is_throttled(self) -> None:
        self.cache.set("series-24h.json", {"points": [{"t": "2026-12-11T12:00:00Z", "compressor": 0}]})
        self.cache.append_series_point({"t": "2026-12-11T12:00:15Z", "compressor": 0}, "x")
        self.assertEqual(len(self.cache.get_object("series-24h.json")["points"]), 1)
        self.cache.append_series_point({"t": "2026-12-11T12:00:30Z", "compressor": 1}, "x")
        self.assertEqual(len(self.cache.get_object("series-24h.json")["points"]), 2)
        self.cache.append_series_point({"t": "2026-12-11T12:01:40Z", "compressor": 1}, "x")
        self.assertEqual(len(self.cache.get_object("series-24h.json")["points"]), 3)

    def test_no_traversal_and_no_writes(self) -> None:
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/data/../../secret.txt"):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.get(path)
            self.assertEqual(caught.exception.code, 404)
        request = urllib.request.Request(self.base + "/data/latest.json", data=b"x", method="POST")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(request, timeout=5)
        self.assertEqual(caught.exception.code, 501)


if __name__ == "__main__":
    unittest.main()
