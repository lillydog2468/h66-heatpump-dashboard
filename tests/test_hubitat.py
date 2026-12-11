"""The opt-in Hubitat push: off by default, change-only, and never blocks."""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.config import load_config
from poller.hubitat import (
    ChangeTracker,
    HubitatConfigError,
    HubitatPusher,
    Mapping,
    parse_config,
    request_path,
)

ROOT = Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self) -> None:
        self.assertFalse(parse_config(None).enabled)
        self.assertFalse(parse_config({}).enabled)
        self.assertFalse(parse_config({"enabled": False, "base_url": "http://x/apps/api/1"}).enabled)

    def test_example_config_is_disabled(self) -> None:
        import json

        example = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertFalse(example["hubitat_push"]["enabled"])
        self.assertFalse(parse_config(example["hubitat_push"]).enabled)

    def test_enabled_needs_url_token_and_devices(self) -> None:
        with self.assertRaises(HubitatConfigError):
            parse_config({"enabled": True, "base_url": "nonsense", "access_token": "t", "devices": []})
        with self.assertRaises(HubitatConfigError):
            parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "devices": [{"source": "compressor", "device_id": 1}]})
        with self.assertRaises(HubitatConfigError):
            parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "access_token": "t", "devices": []})
        with self.assertRaises(HubitatConfigError):
            parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "access_token": "t",
                          "devices": [{"source": "nope", "device_id": 1}]})
        ok = parse_config({"enabled": True, "base_url": "http://hub/apps/api/1/", "access_token": "t",
                           "devices": [{"source": "compressor", "device_id": 7}]})
        self.assertTrue(ok.enabled)
        self.assertEqual(ok.base_url, "http://hub/apps/api/1")
        self.assertNotIn("t'", repr(ok).replace("token", ""))  # token is not in repr


class ChangeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.switch = Mapping("compressor", 10, "switch")
        self.temp = Mapping("flow_temp", 11, "number", min_change=0.5, decimals=1)
        self.tracker = ChangeTracker([self.switch, self.temp], min_interval_seconds=15, retry_seconds=60)

    def test_first_values_are_sent_then_only_changes(self) -> None:
        values = {"compressor": 0.0, "flow_temp": 30.0}
        due = self.tracker.due(values, 0)
        self.assertEqual(len(due), 2)
        for mapping, value in due:
            self.tracker.sent(mapping, value, 0)
        self.assertEqual(self.tracker.due(values, 100), [])  # unchanged

    def test_numbers_need_to_move_by_min_change(self) -> None:
        for mapping, value in self.tracker.due({"compressor": 0.0, "flow_temp": 30.0}, 0):
            self.tracker.sent(mapping, value, 0)
        self.assertEqual(self.tracker.due({"compressor": 0.0, "flow_temp": 30.3}, 100), [])
        due = self.tracker.due({"compressor": 0.0, "flow_temp": 30.6}, 100)
        self.assertEqual([m.source for m, _ in due], ["flow_temp"])

    def test_min_interval_throttles_and_flip_is_sent_after(self) -> None:
        for mapping, value in self.tracker.due({"compressor": 0.0, "flow_temp": 30.0}, 0):
            self.tracker.sent(mapping, value, 0)
        self.assertEqual(self.tracker.due({"compressor": 1.0, "flow_temp": 30.0}, 5), [])
        due = self.tracker.due({"compressor": 1.0, "flow_temp": 30.0}, 16)
        self.assertEqual([(m.source, v) for m, v in due], [("compressor", 1.0)])

    def test_unknown_values_are_skipped_and_failures_back_off(self) -> None:
        self.assertEqual(self.tracker.due({"compressor": None, "flow_temp": None}, 0), [])
        due = self.tracker.due({"compressor": 1.0}, 0)
        self.tracker.failed(due[0][0], 0)
        self.assertEqual(self.tracker.due({"compressor": 1.0}, 30), [])
        self.assertEqual(len(self.tracker.due({"compressor": 1.0}, 61)), 1)

    def test_request_paths(self) -> None:
        self.assertEqual(request_path(self.switch, 1.0), "/devices/10/on")
        self.assertEqual(request_path(self.switch, 0.0), "/devices/10/off")
        self.assertEqual(request_path(Mapping("alarm", 3, "contact"), 1.0), "/devices/3/open")
        self.assertEqual(request_path(self.temp, 31.234), "/devices/11/setTemperature/31.2")


class PusherTests(unittest.TestCase):
    def _cfg(self):
        return parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "access_token": "secret",
                             "devices": [{"source": "compressor", "device_id": 10}], "min_interval_seconds": 1})

    def test_only_changes_are_sent_and_errors_do_not_raise(self) -> None:
        sent = []
        now = [0.0]
        pusher = HubitatPusher(self._cfg(), sender=lambda path, timeout: sent.append((path, timeout)), clock=lambda: now[0])
        self.assertEqual(pusher.process({"compressor": 0.0}), 1)
        now[0] = 50
        self.assertEqual(pusher.process({"compressor": 0.0}), 0)
        now[0] = 100
        self.assertEqual(pusher.process({"compressor": 1.0}), 1)
        self.assertEqual([path for path, _ in sent], ["/devices/10/off", "/devices/10/on"])
        self.assertTrue(all(timeout <= 10 for _, timeout in sent))

        def boom(path, timeout):
            raise OSError("down")

        failing = HubitatPusher(self._cfg(), sender=boom, clock=lambda: now[0])
        self.assertEqual(failing.process({"compressor": 1.0}), 0)  # swallowed

    def test_submit_never_blocks_when_queue_is_full(self) -> None:
        pusher = HubitatPusher(self._cfg(), sender=lambda path, timeout: None)
        for value in range(5):
            pusher.submit({"compressor": float(value % 2)})  # worker not started


class SafetyTests(unittest.TestCase):
    def test_hubitat_module_is_get_only_and_never_imports_the_h66_fetcher(self) -> None:
        source = (ROOT / "poller" / "hubitat.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "poller.fetch")
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotIn("POST", node.value.upper().split())

    def test_default_config_does_not_start_hubitat_or_server(self) -> None:
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"h66_url": "http://192.0.2.65/"}', encoding="utf-8")
            cfg = load_config(str(path))
            self.assertFalse(cfg.hubitat.enabled)
            self.assertEqual(cfg.local_server_port, 0)
            self.assertEqual(cfg.local_server_bind, "127.0.0.1")




class TokenAndMappingTests(unittest.TestCase):
    def test_token_file_is_read_in_memory_and_not_in_errors(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            token = Path(tmp) / "t.txt"
            token.write_text("abc-123-secret\n", encoding="utf-8")
            cfg = parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "token_file": str(token),
                                "devices": [{"source": "compressor", "device_id": 5}]})
            self.assertEqual(cfg.token, "abc-123-secret")
            self.assertNotIn("abc-123-secret", repr(cfg))
            token.write_text("http://hub/apps/api/1/devices?access_token=zzz-999\n", encoding="utf-8")
            cfg = parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "token_file": str(token),
                                "devices": [{"source": "compressor", "device_id": 5}]})
            self.assertEqual(cfg.token, "zzz-999")
            with self.assertRaises(HubitatConfigError) as caught:
                parse_config({"enabled": True, "base_url": "http://hub/apps/api/1",
                              "token_file": str(Path(tmp) / "missing"), "devices": [{"source": "compressor", "device_id": 5}]})
            self.assertNotIn("secret", str(caught.exception))

    def test_all_eleven_virtual_devices_map(self) -> None:
        devices = [
            {"source": "compressor", "device_id": 500, "kind": "switch"},
            {"source": "add_step1", "device_id": 499, "kind": "switch"},
            {"source": "add_step2", "device_id": 501, "kind": "switch"},
            {"source": "valve_hot_water", "device_id": 502, "kind": "switch"},
            {"source": "alarm", "device_id": 503, "kind": "switch"},
            {"source": "alarm_code", "device_id": 504, "kind": "variable", "command": "setVariable"},
            {"source": "flow_temp", "device_id": 505, "kind": "number", "min_change": 0.2},
            {"source": "return_temp", "device_id": 506, "kind": "number", "min_change": 0.2},
            {"source": "outdoor_temp", "device_id": 507, "kind": "number", "min_change": 0.2},
            {"source": "hot_water_top_temp", "device_id": 508, "kind": "number", "min_change": 0.2},
            {"source": "rad_return", "device_id": 509, "kind": "number", "min_change": 0.2},
        ]
        cfg = parse_config({"enabled": True, "base_url": "http://hub/apps/api/1", "access_token": "t", "devices": devices})
        self.assertEqual(len(cfg.mappings), 11)
        by_source = {m.source: m for m in cfg.mappings}
        self.assertEqual(request_path(by_source["alarm_code"], 15.0), "/devices/504/setVariable/15")
        self.assertEqual(request_path(by_source["rad_return"], 29.46), "/devices/509/setTemperature/29.5")
        tracker = ChangeTracker(cfg.mappings, min_interval_seconds=15)
        values = {m.source: 1.0 for m in cfg.mappings}
        self.assertEqual(len(tracker.due(values, 0)), 11)  # all pushed once at start
        for mapping, value in tracker.due(values, 0):
            tracker.sent(mapping, value, 0)
        values["alarm_code"] = 15.0
        values["flow_temp"] = 1.1
        self.assertEqual([m.source for m, _ in tracker.due(values, 100)], ["alarm_code"])


if __name__ == "__main__":
    unittest.main()
