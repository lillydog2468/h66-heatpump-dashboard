"""Export hides network details and shapes the JSON the site expects."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.export import PUBLISHED_FILES, export_all
from poller.model import Register, Sample, Status
from poller.parse import parse_html
from poller.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "h66_home.html"
T0 = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def _from_capture(when: datetime) -> Sample:
    parsed = parse_html(FIXTURE.read_text(encoding="utf-8"))
    return Sample(ts=when, status=parsed.status, registers=parsed.registers)


def _quiet(when: datetime, **overrides: float) -> Sample:
    parsed = parse_html(FIXTURE.read_text(encoding="utf-8"))
    registers = parsed.registers
    registers["1A01"] = Register("1A01", "Compressor", 0, "", True)
    registers["1A20"] = Register("1A20", "Alarm", 0, "", True)
    registers["1A07"] = Register("1A07", "Switch valve 1", 0, "", True)
    registers["7209"] = Register("7209", "Extra Warm Water", 0, "min", True)
    for idx, value in overrides.items():
        reg = registers[idx]
        registers[idx] = Register(idx, reg.name, float(value), reg.unit, reg.fitted)
    status = Status(
        version=parsed.status.version,
        controller=parsed.status.controller,
        system_time="12:00:00",
        uptime=parsed.status.uptime,
        boot_count=parsed.status.boot_count,
        set_count=parsed.status.set_count,
        hd_online=parsed.status.hd_online,
        alarm_active=False,
    )
    return Sample(ts=when, status=status, registers=registers)


class ExportTests(unittest.TestCase):
    def test_capture_round_trip_hides_network_and_dead_sensors(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "h66.db")
            store.add_sample(_from_capture(T0), preceding=5)
            export_all(
                store,
                root / "docs" / "data",
                commissioned_year=2004,
                timezone_name="Europe/London",
                sample_data=False,
                now=T0,
            )
            store.close()
            blob = ""
            for name in PUBLISHED_FILES:
                text = (root / "docs" / "data" / name).read_text(encoding="utf-8")
                blob += text
                json.loads(text)
            self.assertNotIn("192.0.2.65", blob)
            self.assertNotIn("02:00:00:00:00:01", blob)
            self.assertNotIn("Strong", blob)
            self.assertNotIn("82%", blob)
            latest = json.loads((root / "docs" / "data" / "latest.json").read_text(encoding="utf-8"))
            by_id = {row["id"]: row for row in latest["readings"]}
            self.assertAlmostEqual(by_id["0004"]["value"], 43.0)
            self.assertEqual(by_id["0004"]["label"], "Heat carrier forward")
            self.assertNotIn("0002", by_id)
            self.assertNotIn("0008", by_id)
            self.assertNotIn("000A", by_id)
            self.assertNotIn("CFAA", by_id)
            self.assertNotIn("5FAB", by_id)
            self.assertFalse(latest["power_configured"])
            self.assertEqual(latest["compressor"], "idle")
            self.assertEqual(latest["mode"], "hot_water")
            self.assertEqual(latest["boost_minutes"], 0)
            self.assertEqual(latest["counters"]["compressor_heating_h"], 10035)
            self.assertEqual(latest["counters"]["compressor_hot_water_h"], 13033)
            self.assertEqual(latest["status"]["alarm_code"], 15)
            self.assertAlmostEqual(latest["heat_carrier_delta"], 9.9)
            alarms = json.loads((root / "docs" / "data" / "alarms.json").read_text(encoding="utf-8"))
            self.assertEqual(len(alarms["alarms"]), 1)
            self.assertEqual(alarms["alarms"][0]["code"], 15)
            self.assertTrue(alarms["alarms"][0]["active"])
            lifetime = json.loads((root / "docs" / "data" / "lifetime.json").read_text(encoding="utf-8"))
            self.assertEqual(lifetime["commissioned_year"], 2004)
            self.assertEqual(lifetime["age_years"], 22)
            self.assertEqual(lifetime["age_label"], "approx., ~22 years")
            self.assertEqual(lifetime["totals"]["compressor_h"], 23068)
            self.assertEqual(lifetime["totals"]["aux_h"], 2450)
            self.assertEqual(lifetime["totals"]["heating_h"], 11053)
            self.assertEqual(lifetime["totals"]["hot_water_h"], 14465)
            self.assertFalse(lifetime["power_configured"])

    def test_series_and_setpoint_history(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "h66.db")
            store.add_sample(_quiet(T0, **{"2205": 1.6}), preceding=5)
            second = _quiet(T0 + timedelta(minutes=10), **{"1A01": 1, "1A04": 1, "2205": 1.7, "000B": 90})
            store.add_sample(second, preceding=5)
            tripped = _from_capture(T0 + timedelta(minutes=20))
            # Keep the curve change and a real trip an hour after the run started.
            tripped.registers["2205"] = Register("2205", "Heat set 1, CurveL", 1.7, "", True)
            store.add_sample(tripped, preceding=5)
            export_all(
                store,
                root / "out",
                commissioned_year=2004,
                timezone_name="Europe/London",
                sample_data=True,
                now=tripped.ts,
            )
            store.close()
            events = json.loads((root / "out" / "events.json").read_text(encoding="utf-8"))
            kinds = [event["kind"] for event in events["events"]]
            self.assertIn("compressor_start", kinds)
            self.assertIn("setpoint_change", kinds)
            curve = next(event for event in events["events"] if event["kind"] == "setpoint_change")
            self.assertEqual(curve["id"], "2205")
            self.assertEqual(curve["to"], 1.7)
            alarms = json.loads((root / "out" / "alarms.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(alarms["alarms"]), 1)
            trip = alarms["alarms"][-1]
            self.assertEqual(trip["code"], 15)
            self.assertEqual(trip["compressor_run_seconds"], 10 * 60)
            self.assertTrue(trip["preceding"])
            series = json.loads((root / "out" / "series-24h.json").read_text(encoding="utf-8"))
            self.assertEqual(series["binary"], "sample")
            self.assertGreaterEqual(len(series["points"]), 3)
            self.assertIn("hc_delta", series["points"][-1])
            week = json.loads((root / "out" / "series-7d.json").read_text(encoding="utf-8"))
            self.assertEqual(week["binary"], "duty")
            self.assertTrue(series["sample"])


if __name__ == "__main__":
    unittest.main()
