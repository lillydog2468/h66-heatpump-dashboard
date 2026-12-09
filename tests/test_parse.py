"""The sample H66 home page parses into registers and status."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.parse import parse_html
from poller.summary import summarise
from poller.model import Sample, utc_now

FIXTURE = Path(__file__).parent / "fixtures" / "h66_home.html"

EXPECTED = {
    "0001": (28.7, "°C", True),
    "0002": (-48.3, "°C", False),
    "0003": (33.1, "°C", True),
    "0004": (43.0, "°C", True),
    "0005": (9.7, "°C", True),
    "0006": (9.1, "°C", True),
    "0007": (1.7, "°C", True),
    "0008": (-48.3, "°C", False),
    "0009": (43.0, "°C", True),
    "000A": (-48.3, "°C", False),
    "000B": (11.5, "°C", True),
    "3104": (0.0, "%", True),
    "0107": (26.7, "°C", True),
    "0111": (43.9, "°C", True),
    "0203": (20.0, "°C", True),
    "2204": (5.0, "", True),
    "2205": (1.7, "", True),
    "0207": (1.1, "°C", True),
    "0208": (43.9, "°C", True),
    "020B": (5.0, "°C", True),
    "7209": (0.0, "min", True),
    "1215": (0.0, "", True),
    "B21B": (1.0, "", True),
    "1233": (0.0, "", True),
    "020A": (18.0, "°C", True),
    "2210": (0.0, "", True),
    "12F2": (1.0, "", True),
    "1A01": (0.0, "", True),
    "1A02": (0.0, "", True),
    "1A03": (0.0, "", True),
    "1A04": (0.0, "", True),
    "1A05": (1.0, "", True),
    "1A06": (1.0, "", True),
    "1A07": (1.0, "", True),
    "1A20": (1.0, "", True),
    "BA91": (15.0, "", True),
    "6C55": (10035.0, "h", True),
    "6C56": (13033.0, "h", True),
    "6C58": (1018.0, "h", True),
    "6C59": (1432.0, "h", True),
    "CFAA": (0.0, "W", True),
    "5FAB": (0.0, "kWh", True),
}


class ParseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.parsed = parse_html(FIXTURE.read_text(encoding="utf-8"))

    def test_every_register(self) -> None:
        self.assertEqual(set(self.parsed.registers), set(EXPECTED))
        for idx, (value, unit, fitted) in EXPECTED.items():
            reg = self.parsed.registers[idx]
            self.assertEqual(reg.unit, unit, idx)
            self.assertEqual(reg.fitted, fitted, idx)
            self.assertAlmostEqual(reg.value, value, places=2, msg=idx)

    def test_power_link_is_not_part_of_the_name(self) -> None:
        self.assertEqual(self.parsed.registers["3104"].name, "Add heat status")
        self.assertEqual(self.parsed.registers["1A01"].name, "Compressor")
        self.assertNotIn("0W", self.parsed.registers["1A05"].name)

    def test_setting_row_idx_comes_out_of_the_link(self) -> None:
        self.assertEqual(self.parsed.registers["0203"].name, "Room temp setpoint")
        self.assertAlmostEqual(self.parsed.registers["0203"].value, 20.0)

    def test_status_and_alarm(self) -> None:
        status = self.parsed.status
        self.assertEqual(status.version, "360801")
        self.assertEqual(status.controller, "Rego 600")
        self.assertEqual(status.system_time, "11:15:54")
        self.assertEqual(status.uptime, "0d, 0h, 14m")
        self.assertEqual(status.boot_count, 2)
        self.assertEqual(status.set_count, 2)
        self.assertEqual(status.hd_online, "down")
        self.assertTrue(status.alarm_active)
        self.assertEqual(status.alarm_text, "High pressure switch (HP) (15)")
        self.assertEqual(status.alarm_code, 15)

    def test_network_is_parsed_aside_from_status(self) -> None:
        self.assertEqual(self.parsed.network["ip"], "192.0.2.65")
        self.assertEqual(self.parsed.network["mac"], "02:00:00:00:00:01")
        self.assertIn("82%", self.parsed.network["signal"])
        blob = repr(self.parsed.status.as_dict())
        self.assertNotIn("192.0.2.65", blob)
        self.assertNotIn("02:00:00:00:00:01", blob)
        self.assertNotIn("82%", blob)

    def test_summary_of_the_capture(self) -> None:
        sample = Sample(ts=utc_now(), status=self.parsed.status, registers=self.parsed.registers)
        text = summarise(sample)
        self.assertIn("idle", text)
        self.assertIn("hot water", text)
        self.assertIn("high pressure switch", text.lower())
        self.assertIn("code 15", text)
        self.assertIn("No hot water boost", text)

    def test_not_fitted_threshold(self) -> None:
        html = "<table><tr><td>0007</td><td>Outdoor</td><td>-10.0 C</td></tr></table>"
        parsed = parse_html(html)
        self.assertTrue(parsed.registers["0007"].fitted)
        html = "<table><tr><td>0008</td><td>Indoor</td><td>-49.0 C</td></tr></table>"
        parsed = parse_html(html)
        self.assertFalse(parsed.registers["0008"].fitted)

    def test_alarm_from_register_when_the_red_row_is_missing(self) -> None:
        html = (
            "<table><tr><td>1A20</td><td>Alarm</td><td>1</td></tr>"
            "<tr><td>BA91</td><td>Alarm Code</td><td>15</td></tr></table>"
        )
        parsed = parse_html(html)
        self.assertTrue(parsed.status.alarm_active)
        self.assertEqual(parsed.status.alarm_code, 15)

    def test_empty_page(self) -> None:
        parsed = parse_html("<html></html>")
        self.assertEqual(parsed.registers, {})
        self.assertFalse(parsed.status.alarm_active)


class RunningCompressorTests(unittest.TestCase):
    def test_value_is_the_last_cell_not_the_0w_consumption_link(self) -> None:
        html = FIXTURE.read_text(encoding="utf-8")
        row = "<td>&nbsp;1A01</td><td>Compressor"
        start = html.index(row)
        end = html.index("</tr>", start)
        # Same shape as the live page: name cell with a 0W link, a stray </td>, then the value.
        live = (
            "<td>&nbsp;1A01</td><td>Compressor&nbsp;&nbsp;<a href='?id=27'>"
            "<span class = 'setting'>0W</span></a></td></td><td>1&nbsp;</td>"
        )
        parsed = parse_html(html[:start] + live + html[end:])
        self.assertEqual(parsed.registers["1A01"].value, 1.0)
        self.assertEqual(parsed.registers["1A01"].name, "Compressor")


if __name__ == "__main__":
    unittest.main()
