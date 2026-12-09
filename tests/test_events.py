"""Event detection: compressor, valve, alarm, boost, and setpoints."""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.detect import diff_events
from poller.model import Register, Sample, Status

T0 = datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)


def _sample(minutes: int, **overrides: float) -> Sample:
    base = {
        "1A01": 0,
        "1A07": 0,
        "1A20": 0,
        "BA91": 0,
        "7209": 0,
        "2205": 1.6,
        "0203": 20,
        "0004": 40,
        "0003": 32,
        "000B": 20,
        "0007": 2,
        "0005": 8,
        "0006": 4,
        "0009": 42,
        "0001": 29,
        "1A04": 0,
        "1A05": 1,
        "1A06": 1,
        "6C55": 10000,
    }
    base.update(overrides)
    registers = {}
    for idx, value in base.items():
        if idx in {"0001", "0003", "0004", "0005", "0006", "0007", "0009", "000B", "0203"}:
            unit = "°C"
        elif idx == "7209":
            unit = "min"
        elif idx == "6C55":
            unit = "h"
        else:
            unit = ""
        number = float(value)
        fitted = not (unit == "°C" and number <= -45)
        registers[idx] = Register(idx, idx, number, unit, fitted)
    alarming = registers["1A20"].value >= 0.5
    code = int(registers["BA91"].value) if alarming else None
    status = Status(
        alarm_active=alarming,
        alarm_code=code if alarming else None,
        alarm_text="High pressure switch (HP) (15)" if code == 15 else None,
        controller="Rego 600",
    )
    return Sample(ts=T0 + timedelta(minutes=minutes), status=status, registers=registers)


def _kinds(events) -> list[str]:
    return [event.kind for event in events]


class EventTests(unittest.TestCase):
    def test_first_quiet_sample_has_no_events(self) -> None:
        events, _boost = diff_events(None, _sample(0), [], preceding=5, boost_started_at=None)
        self.assertEqual(events, [])

    def test_first_sample_records_an_alarm_already_active(self) -> None:
        current = _sample(0, **{"1A20": 1, "BA91": 15, "1A01": 0})
        events, _boost = diff_events(None, current, [], preceding=5, boost_started_at=None)
        self.assertEqual(_kinds(events), ["alarm_raised"])
        self.assertTrue(events[0].payload["observed_on_start"])
        self.assertIsNone(events[0].payload["compressor_run_seconds"])
        self.assertEqual(events[0].payload["code"], 15)

    def test_compressor_and_valve(self) -> None:
        first = _sample(0)
        second = _sample(10, **{"1A01": 1, "1A04": 1, "1A07": 1})
        events, _boost = diff_events(first, second, [first], preceding=5, boost_started_at=None)
        self.assertEqual(_kinds(events), ["compressor_start", "valve_change"])
        self.assertEqual(events[1].payload["mode"], "hot_water")
        third = _sample(20, **{"1A01": 0, "1A07": 1})
        events, _boost = diff_events(second, third, [first, second], preceding=5, boost_started_at=None)
        self.assertEqual(_kinds(events), ["compressor_stop"])

    def test_high_pressure_trip_includes_run_and_preceding(self) -> None:
        history = [
            _sample(0, **{"1A01": 0, "1A07": 1}),
            _sample(10, **{"1A01": 1, "1A04": 1, "1A07": 1, "000B": 80}),
            _sample(20, **{"1A01": 1, "1A04": 1, "1A07": 1, "000B": 100, "0004": 55, "0003": 34}),
        ]
        trip = _sample(
            30,
            **{"1A01": 0, "1A07": 1, "1A20": 1, "BA91": 15, "000B": 112, "0004": 58, "0003": 36},
        )
        events, _boost = diff_events(history[-1], trip, history, preceding=2, boost_started_at=None)
        self.assertEqual(_kinds(events), ["compressor_stop", "alarm_raised"])
        alarm = events[1].payload
        self.assertEqual(alarm["code"], 15)
        self.assertEqual(alarm["description"], "High pressure switch (HP)")
        self.assertEqual(alarm["compressor_run_seconds"], 20 * 60)
        self.assertTrue(alarm["compressor_run_known"])
        self.assertEqual(len(alarm["preceding"]), 2)
        self.assertEqual(alarm["context"]["hot_gas"], 112)
        self.assertEqual(alarm["context"]["hc_delta"], 22)
        ids = {row["id"] for row in alarm["readings"]}
        self.assertIn("000B", ids)
        cleared = _sample(40, **{"1A01": 0, "1A07": 0, "1A20": 0, "BA91": 15})
        # BA91 stays at the last code after the alarm clears. The register
        # value is not itself an active alarm.
        events, _boost = diff_events(trip, cleared, history + [trip], preceding=2, boost_started_at=None)
        self.assertIn("alarm_cleared", _kinds(events))

    def test_boost_start_and_end_skip_the_countdown(self) -> None:
        first = _sample(0, **{"7209": 0})
        started = _sample(10, **{"7209": 30})
        events, boost_at = diff_events(first, started, [first], preceding=3, boost_started_at=None)
        self.assertEqual(_kinds(events), ["boost_start", "setpoint_change"])
        self.assertEqual(events[0].payload["minutes"], 30)
        ticking = _sample(20, **{"7209": 20})
        events, boost_at = diff_events(started, ticking, [first, started], preceding=3, boost_started_at=boost_at)
        self.assertEqual(events, [])
        ended = _sample(40, **{"7209": 0})
        events, boost_at = diff_events(
            ticking, ended, [first, started, ticking], preceding=3, boost_started_at=boost_at
        )
        self.assertEqual(_kinds(events), ["boost_end", "setpoint_change"])
        self.assertEqual(events[0].payload["duration_seconds"], 30 * 60)
        self.assertIsNone(boost_at)

    def test_setpoint_change(self) -> None:
        first = _sample(0, **{"2205": 1.6})
        second = _sample(10, **{"2205": 1.7})
        events, _boost = diff_events(first, second, [first], preceding=3, boost_started_at=None)
        self.assertEqual(_kinds(events), ["setpoint_change"])
        self.assertEqual(events[0].payload["id"], "2205")
        self.assertEqual(events[0].payload["from"], 1.6)
        self.assertEqual(events[0].payload["to"], 1.7)
        self.assertIn("Heat curve", events[0].payload["summary"])


if __name__ == "__main__":
    unittest.main()
