"""Live grid draw: Smappee parsing, storage migration, live JSON, and failure handling."""

from __future__ import annotations

import json
import sqlite3
import sys
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.config import load_config
from poller.export import _point, build_latest, public_doc
from poller.grid import GridConfig, GridReading, GridSource, REPORT_PATH, fetch_grid, parse_config, parse_report
from poller.model import Register, Sample, Status
from poller.store import Store

REPORT = (
    "Instantaneous values:<BR>voltage=233.4 Vrms<BR>FFTComponents:<BR>Phase 1:<BR>"
    "\tcurrent=12.612 A, activePower=2941.416 W, reactivePower=128.465 var, apparentPower=2944.22 VA, cosfi=99<BR>"
    "\tFFTComponents:<BR>Phase 2:<BR>"
    "\tcurrent=9.149 A, activePower=2132.019 W, reactivePower=127.063 var, apparentPower=2135.802 VA, cosfi=99<BR>"
    "\tFFTComponents:<BR>Phase 3:<BR>"
    "\tcurrent=12.189 A, activePower=2805.48 W, reactivePower=476.379 var, apparentPower=2845.638 VA, cosfi=98<BR>"
    "\tFFTComponents:<BR><BR><BR>Phase 1, peak active power 6193.985 W at 03/12/2026 21:37:40<BR>"
)


class _Smappee(BaseHTTPRequestHandler):
    delay = 0.0
    body = json.dumps({"report": REPORT})
    paths: list = []

    def do_GET(self) -> None:  # noqa: N802
        type(self).paths.append((self.command, self.path))
        time.sleep(type(self).delay)
        data = type(self).body.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:
        return


def _sample(ts: datetime, grid: GridReading | None = None) -> Sample:
    return Sample(
        ts=ts,
        status=Status(controller="Rego 600"),
        registers={"1A01": Register("1A01", "Compressor", 0, "", True)},
        grid=grid,
    )


class ParseTests(unittest.TestCase):
    def test_real_report_gives_total_watts_amps_and_phases(self) -> None:
        for raw in (json.dumps({"report": REPORT}), REPORT):
            reading = parse_report(raw)
            self.assertAlmostEqual(reading.watts, 2941.416 + 2132.019 + 2805.48, places=3)
            self.assertAlmostEqual(reading.amps, 12.612 + 9.149 + 12.189, places=3)
            self.assertEqual(reading.volts, 233.4)
            self.assertEqual(len(reading.phases), 3)
        shown = reading.as_dict()
        self.assertEqual(shown["watts"], 7879)
        self.assertEqual(shown["amps"], 34.0)
        self.assertEqual(shown["phases"][0], {"watts": 2941, "amps": 12.6})

    def test_negative_export_is_kept(self) -> None:
        raw = REPORT.replace("activePower=2941.416", "activePower=-500.5")
        self.assertLess(parse_report(raw).phases[0][0], 0)

    def test_missing_phase_is_an_error(self) -> None:
        with self.assertRaises(ValueError):
            parse_report("Phase 1:<BR> current=1 A, activePower=2 W")

    def test_config_defaults_and_url_clean_up(self) -> None:
        self.assertFalse(parse_config(None).enabled)
        self.assertFalse(parse_config({"enabled": True}).enabled)
        cfg = parse_config({"enabled": True, "url": "10.23.1.22" + REPORT_PATH, "timeout_seconds": 99})
        self.assertEqual(cfg.url, "http://10.23.1.22")
        self.assertEqual(cfg.timeout_seconds, 10.0)

    def test_load_config_reads_grid_power(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(
                json.dumps({"h66_url": "http://192.0.2.65/", "grid_power": {"enabled": True, "url": "http://192.0.2.22"}}),
                encoding="utf-8",
            )
            self.assertTrue(load_config(str(path)).grid.enabled)
            path.write_text(json.dumps({"h66_url": "http://192.0.2.65/"}), encoding="utf-8")
            self.assertFalse(load_config(str(path)).grid.enabled)


class FetchTests(unittest.TestCase):
    def setUp(self) -> None:
        _Smappee.delay = 0.0
        _Smappee.body = json.dumps({"report": REPORT})
        _Smappee.paths = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Smappee)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.cfg = GridConfig(True, f"http://127.0.0.1:{self.server.server_address[1]}", 1.0)

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def test_fetch_is_one_get_to_the_report_path(self) -> None:
        reading = fetch_grid(self.cfg)
        self.assertIsNotNone(reading)
        self.assertEqual(_Smappee.paths, [("GET", REPORT_PATH)])

    def test_disabled_makes_no_request(self) -> None:
        self.assertIsNone(fetch_grid(GridConfig(False, self.cfg.url, 1.0)))
        self.assertEqual(_Smappee.paths, [])

    def test_garbage_and_unreachable_give_none(self) -> None:
        _Smappee.body = "<html>nope</html>"
        self.assertIsNone(fetch_grid(self.cfg))
        self.assertIsNone(fetch_grid(GridConfig(True, "http://127.0.0.1:9", 0.5)))

    def test_slow_smappee_is_cut_off_and_poll_carries_on(self) -> None:
        _Smappee.delay = 2.5
        source = GridSource(self.cfg)
        started = time.monotonic()
        source.begin()
        self.assertIsNone(source.collect())
        self.assertLess(time.monotonic() - started, 2.4)
        source.close()

    def test_source_returns_reading(self) -> None:
        source = GridSource(self.cfg)
        source.begin()
        self.assertIsNotNone(source.collect())
        self.assertIsNone(source.collect())  # nothing pending
        source.close()
        off = GridSource(GridConfig())
        off.begin()
        self.assertIsNone(off.collect())


class StoreTests(unittest.TestCase):
    def test_migration_adds_columns_once_and_keeps_old_rows(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "h66.db"
            db = sqlite3.connect(path)
            db.executescript(
                "CREATE TABLE samples (id INTEGER PRIMARY KEY, ts TEXT NOT NULL UNIQUE, payload TEXT NOT NULL);"
                "INSERT INTO samples (ts, payload) VALUES ('2026-12-12T10:00:00Z', '{\"status\":{},\"registers\":{}}');"
            )
            db.commit()
            db.close()
            for _ in range(2):  # second open must not fail
                store = Store(path)
                store.close()
            cols = {row[1] for row in sqlite3.connect(path).execute("PRAGMA table_info(samples)")}
            self.assertTrue({"grid_w", "grid_a", "grid_v", "grid_phases"} <= cols)
            store = Store(path)
            old = store.latest()
            self.assertIsNone(old.grid)
            store.close()

    def test_grid_round_trips_and_missing_stays_null(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "h66.db"
            store = Store(path)
            grid = GridReading(2450.4, 10.5, 233.0, [(800.0, 3.5), (800.2, 3.5), (850.2, 3.5)])
            t0 = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)
            store.add_sample(_sample(t0, grid))
            store.add_sample(_sample(t0.replace(second=15), None))
            store.close()
            rows = sqlite3.connect(path).execute("SELECT grid_w, grid_a, grid_v FROM samples ORDER BY ts").fetchall()
            self.assertEqual(rows[0], (2450.4, 10.5, 233.0))
            self.assertEqual(rows[1], (None, None, None))
            store = Store(path)
            samples = store.all_samples()
            self.assertAlmostEqual(samples[0].grid.watts, 2450.4)
            self.assertEqual(len(samples[0].grid.phases), 3)
            self.assertIsNone(samples[1].grid)
            self.assertAlmostEqual(store.latest().ts.second, 15)
            store.close()


class ExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.t0 = datetime(2026, 12, 12, 10, 0, 0, tzinfo=timezone.utc)

    def test_latest_carries_grid_or_null(self) -> None:
        grid = GridReading(2450.4, 10.5, 233.0, [(800.0, 3.5)] * 3)
        self.assertEqual(build_latest(_sample(self.t0, grid), sample_data=False)["grid"]["watts"], 2450)
        self.assertIsNone(build_latest(_sample(self.t0), sample_data=False)["grid"])

    def test_points_average_in_buckets_and_none_without_grid(self) -> None:
        a = _sample(self.t0, GridReading(1000, 4.0, 230, []))
        b = _sample(self.t0.replace(second=15), GridReading(2000, 8.0, 230, []))
        self.assertEqual(_point([a, b], duty=True)["grid_w"], 1500)
        self.assertEqual(_point([a, b], duty=False)["grid_w"], 2000)
        self.assertIsNone(_point([_sample(self.t0)], duty=False)["grid_w"])

    def test_published_files_never_carry_grid_draw(self) -> None:
        doc = {"grid": {"watts": 1}, "x": 1, "points": [{"t": "a", "grid_w": 5, "grid_a": 1, "compressor": 0}]}
        clean = public_doc(doc)
        self.assertNotIn("grid", clean)
        self.assertEqual(clean["points"], [{"t": "a", "compressor": 0}])
        self.assertIn("grid", doc)  # the live copy is untouched


if __name__ == "__main__":
    unittest.main()
