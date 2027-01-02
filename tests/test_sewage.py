"""Read-only sewage plant polling, valve inference, and JSON export."""

from __future__ import annotations

import ast
import json
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.config import load_config
from poller.export import PUBLISHED_FILES, export_all
from poller.model import Sample
from poller.parse import parse_html
from poller.sewage import (
    EVENTS_JSON_MAX_BYTES,
    FULL_JSON_MAX_BYTES,
    DeviceSnapshot,
    SewageConfig,
    SewageReading,
    SwitchEvent,
    fetch_device,
    fetch_reading,
    infer_valve_position,
    last_pump_down,
    parse_config,
    parse_events_json,
    parse_full_json,
    parse_hubitat_date,
    read_limit_for,
    sample_doc,
    snapshot_from_reading,
    unavailable_doc,
)
from poller.sewage_rules import (
    build_rule_activity,
    parse_produced_by,
    parse_rule_events,
    parse_triggered,
    visual_activity,
)
from poller.store import Store

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "h66_home.html"
NOW = datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)
CFG = SewageConfig(enabled=True, hubitat_url="http://hubitat.example", timezone="UTC")


def _event(device_id: int, minutes_ago: float, value: str) -> SwitchEvent:
    return SwitchEvent(ts=NOW - timedelta(minutes=minutes_ago), device_id=device_id, value=value)


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self) -> None:
        self.assertFalse(parse_config(None).enabled)
        self.assertFalse(parse_config({}).enabled)
        self.assertFalse(parse_config({"enabled": False, "hubitat_url": "http://hub"}).enabled)

    def test_example_config_is_disabled_with_default_device_ids(self) -> None:
        example = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertFalse(example["sewage"]["enabled"])
        self.assertEqual(example["sewage"]["float_device_id"], 375)
        self.assertEqual(example["sewage"]["compressor_device_id"], 488)
        self.assertEqual(example["sewage"]["agitation_device_id"], 463)
        self.assertEqual(example["sewage"]["aeration_valve_device_id"], 421)
        self.assertEqual(example["sewage"]["pumping_valve_device_id"], 461)
        self.assertFalse(parse_config(example["sewage"]).enabled)

    def test_enabled_without_url_stays_off(self) -> None:
        self.assertFalse(parse_config({"enabled": True}).enabled)

    def test_enabled_reads_url_and_defaults(self) -> None:
        cfg = parse_config({"enabled": True, "hubitat_url": "http://hubitat.local/"}, timezone_name="Europe/Prague")
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.hubitat_url, "http://hubitat.local")
        self.assertEqual(cfg.float_device_id, 375)
        self.assertEqual(cfg.timezone, "Europe/Prague")

    def test_maker_base_url_can_supply_the_hub_origin(self) -> None:
        cfg = parse_config({"enabled": True}, maker_base_url="http://hubitat.local/apps/api/12")
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.hubitat_url, "http://hubitat.local")

    def test_load_config_leaves_sewage_off_when_omitted(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text('{"h66_url": "http://192.0.2.65/"}', encoding="utf-8")
            cfg = load_config(str(path))
            self.assertFalse(cfg.sewage.enabled)


class ParseTests(unittest.TestCase):
    def test_full_json_current_states_list(self) -> None:
        payload = {
            "device": {"id": 375, "label": "Sewage float switch"},
            "currentStates": [{"key": "switch", "value": "on", "date": "2026-12-27T08:40:00+0000"}],
        }
        switch, since = parse_full_json(payload, timezone_name="UTC")
        self.assertEqual(switch, "on")
        self.assertEqual(since, datetime(2026, 12, 27, 8, 40, tzinfo=timezone.utc))

    def test_full_json_maker_attributes(self) -> None:
        payload = {"id": "488", "attributes": [{"name": "switch", "currentValue": "off"}]}
        switch, since = parse_full_json(payload)
        self.assertEqual(switch, "off")
        self.assertIsNone(since)

    def test_events_json_keeps_switch_changes_only(self) -> None:
        payload = [
            {"name": "switch", "value": "on", "date": "2026-12-27 08:10:00"},
            {"name": "command-on", "value": "on", "date": "2026-12-27 08:10:00"},
            {"name": "switch", "value": "off", "date": "2026-12-27T08:10:15+0000"},
            {"name": "power", "value": "12", "date": "2026-12-27T08:11:00Z"},
        ]
        events = parse_events_json(payload, 421, timezone_name="UTC")
        self.assertEqual([(event.value, event.device_id) for event in events], [("on", 421), ("off", 421)])

    def test_events_json_drops_noisy_electrical_telemetry(self) -> None:
        payload = [
            {"name": "power", "value": "812", "date": "2026-12-27T08:11:00Z"},
            {"name": "voltage", "value": "231", "date": "2026-12-27T08:11:01Z"},
            {"name": "amperage", "value": "3.5", "date": "2026-12-27T08:11:02Z"},
            {"name": "energy", "value": "12.4", "date": "2026-12-27T08:11:03Z"},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:12:00Z"},
        ]
        events = parse_events_json(payload, 488, timezone_name="UTC")
        self.assertEqual([(event.value, event.device_id) for event in events], [("on", 488)])

    def test_hubitat_dates(self) -> None:
        self.assertEqual(
            parse_hubitat_date("2026-12-27T08:00:00+0000"),
            datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc),
        )
        prague = parse_hubitat_date("2026-12-27 09:00:00", timezone_name="Europe/Prague")
        self.assertEqual(prague, datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc))


class InferTests(unittest.TestCase):
    def test_most_recent_on_pulse_wins(self) -> None:
        events = [
            _event(421, 40, "on"),
            _event(421, 39.75, "off"),
            _event(461, 10, "on"),
            _event(461, 9.75, "off"),
        ]
        position, switched = infer_valve_position(
            events, aeration_id=421, pumping_id=461, aeration_switch="off", pumping_switch="off"
        )
        self.assertEqual(position, "pumping")
        self.assertEqual(switched, NOW - timedelta(minutes=10))

        events.append(_event(421, 2, "on"))
        position, switched = infer_valve_position(
            events, aeration_id=421, pumping_id=461, aeration_switch="on", pumping_switch="off"
        )
        self.assertEqual(position, "aeration")

    def test_unknown_without_pulses(self) -> None:
        position, switched = infer_valve_position(
            [], aeration_id=421, pumping_id=461, aeration_switch="off", pumping_switch="off"
        )
        self.assertEqual(position, "unknown")
        self.assertIsNone(switched)

    def test_snapshot_flags_conflict_moving_and_long_run(self) -> None:
        events = [
            _event(375, 20, "on"),
            _event(488, 13 * 60, "on"),
            _event(421, 1, "on"),
            _event(461, 1, "on"),
        ]
        reading = SewageReading(
            ts=NOW,
            devices={
                375: DeviceSnapshot(375, "on", NOW - timedelta(minutes=20), ok=True),
                488: DeviceSnapshot(488, "on", NOW - timedelta(hours=13), ok=True),
                463: DeviceSnapshot(463, "off", NOW - timedelta(minutes=20), ok=True),
                421: DeviceSnapshot(421, "on", NOW - timedelta(minutes=1), ok=True),
                461: DeviceSnapshot(461, "on", NOW - timedelta(minutes=1), ok=True),
            },
        )
        doc = snapshot_from_reading(reading, events, CFG, now=NOW)
        self.assertEqual(doc["water"]["level"], "high")
        self.assertTrue(doc["valve"]["moving"])
        self.assertTrue(doc["warnings"]["valve_conflict"])
        self.assertTrue(doc["compressor"]["long_run"])
        self.assertGreaterEqual(doc["compressor"]["run_seconds"], 12 * 3600)
        kinds = {item["kind"] for item in doc["warnings"]["items"]}
        self.assertEqual(kinds, {"valve_conflict", "compressor_long_run"})

    def test_low_water_and_aeration(self) -> None:
        events = [
            _event(375, 90, "on"),
            _event(375, 50, "off"),
            _event(461, 80, "on"),
            _event(461, 79.7, "off"),
            _event(421, 48, "on"),
            _event(421, 47.7, "off"),
            _event(488, 48, "on"),
            _event(463, 47, "on"),
        ]
        reading = SewageReading(
            ts=NOW,
            devices={
                375: DeviceSnapshot(375, "off", NOW - timedelta(minutes=50), ok=True),
                488: DeviceSnapshot(488, "on", NOW - timedelta(minutes=48), ok=True),
                463: DeviceSnapshot(463, "on", NOW - timedelta(minutes=47), ok=True),
                421: DeviceSnapshot(421, "off", None, ok=True),
                461: DeviceSnapshot(461, "off", None, ok=True),
            },
        )
        doc = snapshot_from_reading(reading, events, CFG, now=NOW)
        self.assertEqual(doc["water"]["level"], "low")
        self.assertEqual(doc["valve"]["position"], "aeration")
        self.assertFalse(doc["valve"]["moving"])
        self.assertTrue(doc["agitation"]["active"])
        self.assertFalse(doc["warnings"]["valve_conflict"])
        self.assertEqual(doc["last_pump_down"]["duration_seconds"], 40 * 60)
        kinds = [item["kind"] for item in doc["timeline"]]
        self.assertIn("water_high", kinds)
        self.assertIn("water_low", kinds)
        self.assertIn("valve_pumping", kinds)
        self.assertIn("valve_aeration", kinds)
        self.assertIn("compressor_run", kinds)

    def test_last_pump_down_uses_high_then_low(self) -> None:
        events = [_event(375, 30, "on"), _event(375, 12, "off")]
        found = last_pump_down(events, 375)
        self.assertEqual(found["duration_seconds"], 18 * 60)
        self.assertTrue(found["completed"])


class FetchTests(unittest.TestCase):
    def test_reads_full_json_and_events_json_only(self) -> None:
        seen = []

        def getter(path, timeout):
            seen.append(path)
            if path.startswith("/device/fullJson/"):
                device_id = path.rsplit("/", 1)[-1]
                value = "on" if device_id in {"375", "488"} else "off"
                body = {"currentStates": [{"key": "switch", "value": value, "date": "2026-12-27T08:50:00Z"}]}
                return 200, json.dumps(body)
            if path.startswith("/device/eventsJson/"):
                device_id = int(path.rsplit("/", 1)[-1])
                body = [{"name": "switch", "value": "on", "date": "2026-12-27T08:00:00Z"}]
                if device_id == 421:
                    body = [
                        {"name": "switch", "value": "on", "date": "2026-12-27T07:00:00Z"},
                        {"name": "switch", "value": "off", "date": "2026-12-27T07:00:15Z"},
                    ]
                if device_id == 461:
                    body = [
                        {"name": "switch", "value": "on", "date": "2026-12-27T08:40:00Z"},
                        {"name": "switch", "value": "off", "date": "2026-12-27T08:40:15Z"},
                    ]
                return 200, json.dumps(body)
            raise AssertionError(path)

        reading = fetch_reading(CFG, getter, now=NOW)
        self.assertIsNotNone(reading)
        self.assertEqual(reading.switch(375), "on")
        self.assertEqual(reading.switch(488), "on")
        self.assertTrue(all(path.startswith("/device/fullJson/") or path.startswith("/device/eventsJson/") for path in seen))
        self.assertEqual(len(seen), 10)
        events = []
        for snap in reading.devices.values():
            events.extend(snap.events)
        doc = snapshot_from_reading(reading, events, CFG, now=NOW)
        self.assertEqual(doc["valve"]["position"], "pumping")
        self.assertEqual(doc["water"]["level"], "high")

    def test_hubitat_failure_is_partial_not_an_exception(self) -> None:
        def getter(path, timeout):
            raise OSError("down")

        reading = fetch_reading(CFG, getter, now=NOW)
        self.assertTrue(reading.partial)
        self.assertIsNone(reading.switch(375))

    def test_read_caps_keep_full_json_small_and_events_json_large(self) -> None:
        self.assertEqual(read_limit_for("/device/fullJson/488"), FULL_JSON_MAX_BYTES)
        self.assertEqual(FULL_JSON_MAX_BYTES, 256 * 1024)
        self.assertEqual(read_limit_for("/device/eventsJson/488"), EVENTS_JSON_MAX_BYTES)
        self.assertEqual(EVENTS_JSON_MAX_BYTES, 8 * 1024 * 1024)
        self.assertGreater(EVENTS_JSON_MAX_BYTES, 512 * 1024)

    def test_large_compressor_events_json_parses_switch_history(self) -> None:
        """Matter plug 488 logs enough telemetry to overflow the old 256 KB cap."""
        switch_on = datetime(2026, 12, 27, 8, 0, tzinfo=timezone.utc)
        switch_off = datetime(2026, 12, 27, 8, 40, tzinfo=timezone.utc)
        rows = [
            {
                "name": "switch",
                "value": "on",
                "date": "2026-12-27T08:00:00Z",
                "deviceId": 488,
            }
        ]
        noisy = ("power", "voltage", "amperage", "energy")
        index = 0
        while True:
            name = noisy[index % len(noisy)]
            rows.append(
                {
                    "name": name,
                    "value": str(100 + (index % 50)),
                    "unit": "W" if name == "power" else "",
                    "date": f"2026-12-27T08:{(index // 60) % 60:02d}:{index % 60:02d}Z",
                    "descriptionText": f"Sewage compressor plug {name} is {100 + (index % 50)}",
                    "deviceId": 488,
                    "isStateChange": True,
                }
            )
            index += 1
            if index > 20_000:
                self.fail("could not build a >512 KB compressor eventsJson payload")
            if index % 200 == 0 and len(json.dumps(rows, separators=(",", ":"))) > 600_000:
                break
        rows.append(
            {
                "name": "switch",
                "value": "off",
                "date": "2026-12-27T08:40:00Z",
                "deviceId": 488,
            }
        )
        events_body = json.dumps(rows, separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(events_body), 512 * 1024)
        self.assertGreater(len(events_body), FULL_JSON_MAX_BYTES)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.server.calls.append(("GET", self.path.split("?", 1)[0]))  # type: ignore[attr-defined]
                if self.path.startswith("/device/fullJson/"):
                    body = b'{"currentStates":[{"key":"switch","value":"off","date":"2026-12-27T08:40:00Z"}]}'
                elif self.path.startswith("/device/eventsJson/488"):
                    body = events_body
                elif self.path.startswith("/device/eventsJson/"):
                    body = b"[]"
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                self.server.calls.append(("POST", self.path))  # type: ignore[attr-defined]
                self.send_response(405)
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = SewageConfig(
                enabled=True,
                hubitat_url=f"http://127.0.0.1:{server.server_address[1]}",
                timeout_seconds=5,
                timezone="UTC",
            )
            snap = fetch_device(cfg, 488)
            self.assertTrue(snap.ok)
            self.assertEqual(snap.switch, "off")
            self.assertEqual([(event.value, event.ts) for event in snap.events], [("on", switch_on), ("off", switch_off)])
            self.assertTrue(all(event.device_id == 488 for event in snap.events))
            self.assertEqual(len(snap.events), 2)
            methods = {method for method, _path in server.calls}  # type: ignore[attr-defined]
            self.assertEqual(methods, {"GET"})
            paths = [path for _method, path in server.calls]  # type: ignore[attr-defined]
            self.assertEqual(paths, ["/device/fullJson/488", "/device/eventsJson/488"])
        finally:
            server.shutdown()
            server.server_close()


class StoreAndExportTests(unittest.TestCase):
    def test_store_round_trip_and_export_includes_sewage(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / "h66.db")
            parsed = parse_html(FIXTURE.read_text(encoding="utf-8"))
            store.add_sample(Sample(ts=NOW, status=parsed.status, registers=parsed.registers), preceding=5)
            events = [_event(375, 15, "on"), _event(461, 10, "on"), _event(461, 9.7, "off")]
            self.assertGreaterEqual(store.merge_sewage_events(events), 3)
            self.assertEqual(store.merge_sewage_events(events), 0)
            loaded = store.sewage_events_since(NOW - timedelta(hours=1))
            self.assertEqual(len(loaded), 3)
            reading = SewageReading(
                ts=NOW,
                devices={
                    375: DeviceSnapshot(375, "on", NOW - timedelta(minutes=15), ok=True),
                    488: DeviceSnapshot(488, "off", NOW - timedelta(minutes=15), ok=True),
                    463: DeviceSnapshot(463, "off", None, ok=True),
                    421: DeviceSnapshot(421, "off", None, ok=True),
                    461: DeviceSnapshot(461, "off", None, ok=True),
                },
            )
            doc = snapshot_from_reading(reading, loaded, CFG, now=NOW)
            store.set_sewage_snapshot(doc)
            export_all(
                store,
                root / "docs" / "data",
                commissioned_year=2004,
                timezone_name="Europe/London",
                sample_data=False,
                now=NOW,
            )
            store.close()
            self.assertIn("sewage.json", PUBLISHED_FILES)
            sewage = json.loads((root / "docs" / "data" / "sewage.json").read_text(encoding="utf-8"))
            self.assertEqual(sewage["water"]["level"], "high")
            self.assertEqual(sewage["valve"]["position"], "pumping")
            blob = json.dumps(sewage)
            self.assertNotIn("hubitat", blob.lower())
            self.assertNotIn("192.0.2", blob)

    def test_sample_docs_cover_pumping_and_aeration(self) -> None:
        pumping = sample_doc(now=NOW, position="pumping")
        aeration = sample_doc(now=NOW, position="aeration")
        self.assertTrue(pumping["sample"])
        self.assertEqual(pumping["valve"]["position"], "pumping")
        self.assertEqual(pumping["water"]["level"], "high")
        self.assertEqual(aeration["valve"]["position"], "aeration")
        self.assertEqual(aeration["water"]["level"], "low")
        self.assertTrue(aeration["agitation"]["active"])
        self.assertTrue(pumping["timeline"])
        self.assertFalse(pumping["compressor"]["long_run"])
        self.assertIsNotNone(pumping["last_pump_down"])
        self.assertTrue(pumping["rule_activity"])
        self.assertEqual(len(pumping["rules_guide"]), 8)
        self.assertTrue(any(item["rule_id"] == 790 for item in pumping["rule_activity"]))
        self.assertTrue(all(item.get("kind") and item.get("label") and item.get("kinds") for item in pumping["rule_activity"]))
        self.assertFalse(any(str(item.get("summary") or "").startswith("Valve pulse finished") for item in pumping["rule_activity"]))
        self.assertIn("pumping", pumping["rule_now"]["summary"])
        self.assertIn("container 1", pumping["rule_now"]["summary"])
        self.assertIn("container 2", pumping["rule_now"]["summary"])
        self.assertIn("container 1 only", aeration["rule_now"]["summary"])
        pumping_summaries = " ".join(item["summary"] for item in pumping["timeline"] + pumping["rule_activity"] + pumping["rules_guide"])
        aeration_summaries = " ".join(item["summary"] for item in aeration["timeline"] + aeration["rule_activity"] + aeration["rules_guide"])
        self.assertIn("container 1 airlift", pumping_summaries)
        self.assertIn("container 2", pumping_summaries)
        self.assertIn("container 1 only", aeration_summaries)
        self.assertNotIn("into container 2", aeration["rules_guide"][1]["summary"].replace("no transfer to container 2", ""))

    def test_unavailable_doc_is_safe_for_the_site(self) -> None:
        doc = unavailable_doc(now=NOW, sample_data=True)
        self.assertFalse(doc["available"])
        self.assertEqual(doc["timeline"], [])


PRODUCED_RULE = "<a href='/installedapp/configure/790' target='_blank' class='text-base'>Sewage - float high/low (10s debounce)</a>"
PRODUCED_DEVICE = "<a href='/device/edit/461' target='_blank'>Sewage bubbles 2</a>"
TRIGGERED = (
    "<ul class='triggered'><li><a href='/installedapp/configure/789' target='_blank'>Sewage - agitation run</a> (allHandler)</li>"
    "<li><a href='/installedapp/configure/823' target='_blank'>Sewage agitation manual run 3h cap</a> (allHandlerX)</li></ul>"
)


class RuleParseTests(unittest.TestCase):
    def test_produced_by_rule_and_device_links(self) -> None:
        rule = parse_produced_by(PRODUCED_RULE)
        self.assertEqual(rule.kind, "rule")
        self.assertEqual(rule.id, 790)
        self.assertIn("float high/low", rule.name)
        device = parse_produced_by(PRODUCED_DEVICE)
        self.assertEqual(device.kind, "device")
        self.assertEqual(device.id, 461)
        self.assertEqual(device.name, "Sewage bubbles 2")

    def test_triggered_extracts_each_rule(self) -> None:
        found = parse_triggered(TRIGGERED)
        self.assertEqual([item.id for item in found], [789, 823])
        self.assertEqual(found[0].name, "Sewage - agitation run")

    def test_rule_events_ignore_compressor_telemetry_and_keep_commands(self) -> None:
        payload = [
            {"name": "power", "value": "12", "date": "2026-12-27T08:11:00Z", "producedBy": PRODUCED_DEVICE},
            {"name": "voltage", "value": "230", "date": "2026-12-27T08:11:01Z"},
            {
                "name": "command-on",
                "value": "on",
                "date": "2026-12-27T08:58:50.100+0100",
                "deviceId": 461,
                "producedBy": PRODUCED_RULE,
            },
            {
                "name": "switch",
                "value": "on",
                "date": "2026-12-27T08:58:50.400+0100",
                "deviceId": 461,
                "producedBy": PRODUCED_DEVICE,
                "triggered": "<ul><li><a href='/installedapp/configure/784'>Sewage - valve interlock</a></li></ul>",
            },
        ]
        events = parse_rule_events(payload, 461, timezone_name="UTC")
        self.assertEqual([event.name for event in events], ["command-on", "switch"])
        self.assertEqual(events[0].produced_by.id, 790)
        self.assertEqual(events[1].triggered[0].id, 784)

    def test_feed_collapses_command_and_switch_and_explains_rule_790(self) -> None:
        payload_float = [
            {
                "name": "switch",
                "value": "on",
                "date": "2026-12-27T08:58:40+0000",
                "producedBy": "<a href='/device/edit/375'>Sewage float switch</a>",
                "triggered": "<ul><li><a href='/installedapp/configure/790'>Sewage - float high/low (10s debounce)</a></li></ul>",
            }
        ]
        payload_actions = [
            {"name": "command-off", "value": "off", "date": "2026-12-27T08:58:50+0000", "producedBy": PRODUCED_RULE},
            {"name": "switch", "value": "off", "date": "2026-12-27T08:58:50.2+0000", "producedBy": "<a href='/device/edit/463'>Sewage agitation</a>"},
        ]
        payload_valve = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T08:58:51+0000", "producedBy": PRODUCED_RULE},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:58:51.3+0000", "producedBy": PRODUCED_DEVICE},
        ]
        payload_comp = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T08:58:52+0000", "producedBy": PRODUCED_RULE},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:58:52.2+0000", "producedBy": "<a href='/device/edit/488'>Sewage compressor plug</a>"},
        ]
        events = (
            parse_rule_events(payload_float, 375)
            + parse_rule_events(payload_actions, 463)
            + parse_rule_events(payload_valve, 461)
            + parse_rule_events(payload_comp, 488)
        )
        feed = build_rule_activity(events, now=NOW + timedelta(hours=1))
        pumping = next(item for item in feed if item["rule_id"] == 790 and "Pumping" in item["summary"])
        self.assertIn("held for 10 s", pumping["summary"])
        self.assertIn("cancelled agitation", pumping["summary"])
        self.assertIn("compressor", pumping["summary"])
        self.assertEqual(pumping["badge"], "Rule 790 · Float high/low")
        # command-on and switch-on for the valve are one cluster, not two rows.
        valve_rows = [item for item in feed if 461 in item["devices"] and item["rule_id"] == 790]
        self.assertEqual(len(valve_rows), 1)

    def test_manual_device_action_is_labelled(self) -> None:
        payload = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T07:00:00Z", "producedBy": PRODUCED_DEVICE},
            {"name": "switch", "value": "on", "date": "2026-12-27T07:00:00.4Z", "producedBy": PRODUCED_DEVICE},
        ]
        feed = build_rule_activity(parse_rule_events(payload, 461), now=NOW)
        self.assertEqual(len(feed), 1)
        self.assertIn("Manual or external action turned the valve to Pumping", feed[0]["summary"])
        self.assertIn("container 1 airlift", feed[0]["summary"])
        self.assertIn("container 2", feed[0]["summary"])
        self.assertEqual(feed[0]["badge"], "Manual / device")
        self.assertEqual(feed[0]["kind"], "valve_pumping")
        self.assertEqual(feed[0]["label"], "Valve → Pumping")
        self.assertIn("valve_pumping", feed[0]["kinds"])

    def test_visual_fields_and_pulse_finish_are_collapsed(self) -> None:
        payload_float = [
            {
                "name": "switch",
                "value": "on",
                "date": "2026-12-27T08:58:40+0000",
                "producedBy": "<a href='/device/edit/375'>Sewage float switch</a>",
                "triggered": "<ul><li><a href='/installedapp/configure/790'>Sewage - float high/low (10s debounce)</a></li></ul>",
            }
        ]
        payload_valve_on = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T08:58:51+0000", "producedBy": PRODUCED_RULE},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:58:51.3+0000", "producedBy": PRODUCED_DEVICE},
        ]
        payload_valve_off = [
            {"name": "command-off", "value": "off", "date": "2026-12-27T08:59:06+0000", "producedBy": PRODUCED_RULE},
            {"name": "switch", "value": "off", "date": "2026-12-27T08:59:06.2+0000", "producedBy": PRODUCED_DEVICE},
        ]
        events = (
            parse_rule_events(payload_float, 375)
            + parse_rule_events(payload_valve_on, 461)
            + parse_rule_events(payload_valve_off, 461)
        )
        feed = build_rule_activity(events, now=NOW + timedelta(hours=1))
        self.assertFalse(any(str(item.get("summary") or "").startswith("Valve pulse finished") for item in feed))
        self.assertFalse(any("water level in container 1 settled" in str(item.get("summary") or "") for item in feed))
        pumping = next(item for item in feed if item["rule_id"] == 790 and "Pumping" in item["summary"])
        self.assertEqual(pumping["kind"], "valve_pumping")
        self.assertEqual(pumping["label"], "Valve → Pumping")
        self.assertIn("pumping_start", pumping["kinds"])
        visual = visual_activity(
            "Aeration run started — pulsed the valve to Aeration and ran the compressor so air bubbles into container 1 only.",
            {421: "on", 488: "on"},
            rule_id=789,
            manual=False,
        )
        self.assertEqual(visual["kind"], "valve_aeration")
        self.assertEqual(visual["label"], "Valve → Aeration")
        self.assertIn("aeration_start", visual["kinds"])
        self.assertIn("compressor_on", visual["kinds"])

    def test_duplicate_aeration_starts_collapse(self) -> None:
        produced = "<a href='/installedapp/configure/789'>Sewage - agitation run</a>"
        first = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T08:25:34+0000", "deviceId": 421, "producedBy": produced},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:25:34.2+0000", "deviceId": 421, "producedBy": produced},
        ]
        second = [
            {"name": "command-on", "value": "on", "date": "2026-12-27T08:25:36+0000", "deviceId": 488, "producedBy": produced},
            {"name": "switch", "value": "on", "date": "2026-12-27T08:25:36.2+0000", "deviceId": 488, "producedBy": produced},
        ]
        feed = build_rule_activity(
            parse_rule_events(first, 421) + parse_rule_events(second, 488),
            now=NOW,
        )
        aeration = [item for item in feed if item["rule_id"] == 789]
        self.assertEqual(len(aeration), 1)
        self.assertEqual(sorted(aeration[0]["devices"]), [421, 488])
        self.assertIn(aeration[0]["kind"], {"valve_aeration", "aeration_start"})


class SafetyTests(unittest.TestCase):
    def test_sewage_module_is_get_only_and_never_commands_a_device(self) -> None:
        source = (ROOT / "poller" / "sewage.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                value = node.value
                self.assertFalse(value.endswith("/on") or value.endswith("/off"), value)
                self.assertNotIn("/devices/", value)
                self.assertNotEqual(value.upper(), "POST")
        self.assertIn("/device/fullJson/", source)
        self.assertIn("/device/eventsJson/", source)
        self.assertNotIn("/device/runmethod", source)

    def test_live_hubitat_server_sees_only_gets(self) -> None:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                self.server.calls.append(("GET", self.path.split("?", 1)[0]))  # type: ignore[attr-defined]
                if "/fullJson/" in self.path:
                    body = b'{"currentStates":[{"key":"switch","value":"off"}]}'
                else:
                    body = b"[]"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self) -> None:  # noqa: N802
                self.server.calls.append(("POST", self.path))  # type: ignore[attr-defined]
                self.send_response(405)
                self.end_headers()

            def log_message(self, fmt: str, *args) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.calls = []  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            cfg = SewageConfig(
                enabled=True,
                hubitat_url=f"http://127.0.0.1:{server.server_address[1]}",
                timeout_seconds=2,
                timezone="UTC",
            )
            reading = fetch_reading(cfg, now=NOW)
            self.assertEqual(reading.switch(375), "off")
            methods = {method for method, _path in server.calls}  # type: ignore[attr-defined]
            self.assertEqual(methods, {"GET"})
            paths = [path for _method, path in server.calls]  # type: ignore[attr-defined]
            self.assertTrue(all("/device/fullJson/" in path or "/device/eventsJson/" in path for path in paths))
            self.assertFalse(any(path.endswith("/on") or path.endswith("/off") for path in paths))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
