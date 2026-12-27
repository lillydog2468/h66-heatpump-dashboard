"""CSV parsing, tariff windows, gap handling, downsampling, and JSON export."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.electricity import (
    HOUSE_GAP_SECONDS,
    NT_KC,
    VT_KC,
    WASH_GAP_SECONDS,
    HouseLog,
    PowerSample,
    WashSample,
    build_doc,
    downsample,
    integrate_power,
    integrate_wash,
    is_high_tariff,
    load_logs,
    parse_config,
    parse_smappee_rows,
    parse_washing_rows,
    sample_doc,
    tariff_code,
    write_sample_csvs,
)
from poller.export import public_doc, write_docs

PRAGUE = ZoneInfo("Europe/Prague")
T0 = datetime(2026, 12, 27, 10, 0, tzinfo=PRAGUE).astimezone(timezone.utc)


def _house(minutes: int, total: float, *, start: datetime = T0) -> PowerSample:
    stamp = start + timedelta(minutes=minutes)
    third = total / 3
    return PowerSample(ts=stamp, l1=third, l2=third, l3=third, total=total)


class TariffTests(unittest.TestCase):
    def test_d56d_windows_use_prague_local_time(self) -> None:
        cheap = datetime(2026, 12, 27, 7, 14, tzinfo=PRAGUE)
        expensive = datetime(2026, 12, 27, 7, 15, tzinfo=PRAGUE)
        cheap_again = datetime(2026, 12, 27, 8, 15, tzinfo=PRAGUE)
        night = datetime(2026, 12, 27, 22, 35, tzinfo=PRAGUE)
        self.assertFalse(is_high_tariff(cheap))
        self.assertTrue(is_high_tariff(expensive))
        self.assertEqual(tariff_code(expensive), "VT")
        self.assertFalse(is_high_tariff(cheap_again))
        self.assertTrue(is_high_tariff(night))
        self.assertEqual(NT_KC, 3.37)
        self.assertEqual(VT_KC, 4.14)


class ParseTests(unittest.TestCase):
    def test_smappee_csv_and_prague_offset(self) -> None:
        rows = parse_smappee_rows(
            [
                {
                    "timestamp": "2026-12-27T10:43:48+01:00",
                    "L1": "4100.7",
                    "L2": "1391.2",
                    "L3": "1910.1",
                    "total": "7401.9",
                }
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertAlmostEqual(rows[0].total, 7401.9)
        self.assertEqual(rows[0].ts, datetime(2026, 12, 27, 9, 43, 48, tzinfo=timezone.utc))

    def test_missing_and_empty_files_are_safe(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            logs = load_logs(root)
            self.assertEqual(logs.house, [])
            self.assertFalse(logs.house_ok)
            (root / "smappee.csv").write_text("", encoding="utf-8")
            (root / "washing_plug.csv").write_text("timestamp,switch,power_w,energy_kwh\n", encoding="utf-8")
            logs = load_logs(root)
            self.assertEqual(logs.house, [])
            self.assertEqual(logs.washing, [])

    def test_bad_rows_are_skipped(self) -> None:
        rows = parse_smappee_rows(
            [
                {"timestamp": "not-a-time", "L1": "1", "L2": "1", "L3": "1", "total": "3"},
                {"timestamp": "2026-12-27T10:00:00+01:00", "L1": "x", "L2": "", "L3": "", "total": ""},
                {"timestamp": "2026-12-27T10:01:00+01:00", "L1": "10", "L2": "20", "L3": "30", "total": "60"},
            ]
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].total, 60)

    def test_washing_switch_normalises(self) -> None:
        rows = parse_washing_rows(
            [{"timestamp": "2026-12-27T10:00:00+01:00", "switch": "ON", "power_w": "420", "energy_kwh": "1.2"}]
        )
        self.assertEqual(rows[0].switch, "on")
        self.assertEqual(rows[0].power_w, 420)


class GapAndEnergyTests(unittest.TestCase):
    def test_house_hold_integrates_and_skips_gaps_over_six_hours(self) -> None:
        samples = [
            _house(0, 1000),
            _house(60, 1000),
            PowerSample(ts=T0 + timedelta(hours=8), l1=1000, l2=0, l3=0, total=1000),
        ]
        totals = integrate_power(samples, now=T0 + timedelta(hours=8, minutes=1), stale_seconds=600)
        # One hour at 1000 W = 1 kWh. The 7 hour gap is ignored. The last
        # reading is held for one minute only because it is still fresh.
        self.assertAlmostEqual(totals["kwh"], 1 + 1000 * (1 / 60) / 1000, places=4)

    def test_stale_last_reading_is_not_extended_to_now(self) -> None:
        samples = [_house(0, 2000)]
        totals = integrate_power(samples, now=T0 + timedelta(minutes=30), stale_seconds=600)
        self.assertEqual(totals["kwh"], 0)

    def test_washing_gap_over_five_minutes_is_ignored(self) -> None:
        samples = [
            WashSample(ts=T0, switch="on", power_w=600, energy_kwh=1),
            WashSample(ts=T0 + timedelta(minutes=4), switch="on", power_w=600, energy_kwh=1.04),
            WashSample(ts=T0 + timedelta(minutes=20), switch="off", power_w=2, energy_kwh=1.04),
        ]
        totals = integrate_wash(samples, now=T0 + timedelta(minutes=21), stale_seconds=WASH_GAP_SECONDS)
        # 4 minutes at 600 W, then the 16 minute gap is ignored, then 1 minute at 2 W.
        expected = 600 * (4 / 60) / 1000 + 2 * (1 / 60) / 1000
        self.assertAlmostEqual(totals["kwh"], expected, places=5)

    def test_tariff_split_across_a_vt_boundary(self) -> None:
        start = datetime(2026, 12, 27, 7, 0, tzinfo=PRAGUE).astimezone(timezone.utc)
        samples = [
            PowerSample(ts=start, l1=1000, l2=0, l3=0, total=1000),
            PowerSample(ts=start + timedelta(minutes=30), l1=1000, l2=0, l3=0, total=1000),
        ]
        totals = integrate_power(samples, now=start + timedelta(minutes=30), stale_seconds=600)
        self.assertAlmostEqual(totals["nt_kwh"], 0.25, places=4)
        self.assertAlmostEqual(totals["vt_kwh"], 0.25, places=4)
        self.assertAlmostEqual(totals["cost_kc"], 0.25 * NT_KC + 0.25 * VT_KC, places=4)


class DownsampleAndExportTests(unittest.TestCase):
    def test_empty_buckets_stay_null(self) -> None:
        house = [_house(0, 1500), _house(20, 1800)]
        points = downsample(
            house,
            [],
            [],
            start=T0,
            end=T0 + timedelta(minutes=25),
            bucket_seconds=300,
            now=T0 + timedelta(minutes=25),
        )
        totals = [point["total"] for point in points]
        self.assertIn(None, totals)
        self.assertTrue(any(value is not None for value in totals))

    def test_json_export_from_csv_directory(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_sample_csvs(root, now=T0)
            logs = load_logs(root)
            self.assertTrue(logs.house_ok)
            doc = build_doc(logs, now=T0, sample_data=False)
            self.assertTrue(doc["available"])
            self.assertFalse(doc["sample"])
            self.assertIn("series_48h", doc)
            self.assertEqual(doc["series_48h"]["bucket_seconds"], 300)
            self.assertEqual(doc["series_7d"]["bucket_seconds"], 900)
            self.assertEqual(doc["series_30d"]["bucket_seconds"], 3600)
            self.assertTrue(doc["daily"])
            self.assertIsNotNone(doc["daily"][-1]["peak_total_w"])
            self.assertEqual(len(doc["washing_7d"]), 7)
            self.assertIsNotNone(doc["now"]["total_w"])
            dest = root / "docs" / "data"
            write_docs({"electricity.json": doc, "latest.json": {"grid": {"watts": 9}, "ok": True}}, dest)
            written = json.loads((dest / "electricity.json").read_text(encoding="utf-8"))
            self.assertEqual(written["now"]["total_w"], doc["now"]["total_w"])
            latest = json.loads((dest / "latest.json").read_text(encoding="utf-8"))
            self.assertNotIn("grid", latest)
            self.assertEqual(public_doc({"grid": {"watts": 1}, "x": 1})["x"], 1)

    def test_sample_doc_renders_without_csvs(self) -> None:
        doc = sample_doc(now=T0)
        self.assertTrue(doc["sample"])
        self.assertTrue(doc["available"])
        self.assertGreater(len(doc["series_48h"]["points"]), 10)
        blob = json.dumps(doc)
        self.assertNotIn("10.23", blob)
        self.assertNotIn("/Users/keithdudman", blob)

    def test_config_defaults_are_off(self) -> None:
        cfg = parse_config(None)
        self.assertFalse(cfg.enabled)
        self.assertTrue(cfg.publish_public)
        self.assertEqual(cfg.smappee_log_dir, "/Users/keithdudman/smappee_log")
        enabled = parse_config({"enabled": True, "publish_public": False})
        self.assertTrue(enabled.enabled)
        self.assertFalse(enabled.publish_public)

    def test_csv_open_is_read_only(self) -> None:
        source = Path(__file__).resolve().parents[1] / "poller" / "electricity.py"
        text = source.read_text(encoding="utf-8")
        self.assertIn('path.open("r"', text)
        self.assertNotIn("smappee.csv\", \"w", text)


class GapConstantTests(unittest.TestCase):
    def test_gap_limits(self) -> None:
        self.assertEqual(HOUSE_GAP_SECONDS, 6 * 3600)
        self.assertEqual(WASH_GAP_SECONDS, 5 * 60)


if __name__ == "__main__":
    unittest.main()
