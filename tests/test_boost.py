"""Extra Hot Water boost: state machine, persistence and the single write path.

No test here ever contacts a real H66 or Hubitat. The hub and the gateway
writer are fakes, and the one real HTTP test talks to a throwaway local server.
"""

from __future__ import annotations

import ast
import logging
import sys
import threading
import unittest
import urllib.error
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller import boost as boost_module
from poller.boost import (
    ACTIVE,
    EVENT_KIND,
    IDLE,
    QUEUED,
    BoostConfig,
    BoostConfigError,
    BoostController,
    H66Writer,
    build_write_request,
    parse_config,
)
from poller.hubitat import MakerClient
from poller.model import Register, Sample, Status
from poller.store import Store

ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)
SWITCH = 510
TARIFF = 495


def make_sample(minutes: int, boost: float | None = 0, alarm: int = 0) -> Sample:
    registers = {"1A20": Register("1A20", "Alarm", float(alarm), "", True)}
    if boost is not None:
        registers["7209"] = Register("7209", "Extra Warm Water", float(boost), "min", True)
    status = Status(alarm_active=bool(alarm), alarm_code=15 if alarm else None, controller="Rego 600")
    return Sample(ts=T0 + timedelta(seconds=15 * minutes), status=status, registers=registers)


class FakeHub:
    """Stands in for the Maker API. switches maps device id -> 'on'/'off'."""

    def __init__(self) -> None:
        self.switches = {SWITCH: "off", TARIFF: "on"}
        self.down = False
        self.commands: list[tuple[int, bool]] = []
        self.fail_commands = False

    def switch_state(self, device_id):
        return None if self.down else self.switches[device_id]

    def set_switch(self, device_id, on):
        if self.down or self.fail_commands:
            return False
        self.commands.append((device_id, on))
        self.switches[device_id] = "on" if on else "off"
        return True


class FakeWriter:
    def __init__(self) -> None:
        self.posts: list[int] = []
        self.ok = True

    def set_minutes(self, minutes: int) -> bool:
        # The controller may only ever ask for 0 (cancel) or the configured 120.
        assert minutes in (0, 120), minutes
        self.posts.append(minutes)
        return self.ok


class BoostTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "h66.db"
        self.store = Store(self.db)
        self.addCleanup(self._close)
        self.hub = FakeHub()
        self.writer = FakeWriter()
        self.cfg = BoostConfig(enabled=True, switch_device_id=SWITCH, tariff_device_id=TARIFF, minutes=120, grace_polls=3)
        self.n = 0
        self.ctl = self._controller()

    def _close(self) -> None:
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass

    def _controller(self) -> BoostController:
        return BoostController(self.cfg, self.store, self.hub, self.writer, clock=lambda: T0 + timedelta(seconds=15 * self.n))

    def poll(self, boost: float | None = 0, alarm: int = 0) -> None:
        self.n += 1
        self.ctl.step(make_sample(self.n, boost, alarm))

    def actions(self) -> list[str]:
        return [e.payload["action"] for e in self.store.events_between(None, None) if e.kind == EVENT_KIND]

    def press(self) -> None:
        self.hub.switches[SWITCH] = "on"


class TransitionTests(BoostTestCase):
    def test_quiet_when_switch_off(self) -> None:
        for _ in range(5):
            self.poll()
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.ctl.st.state, IDLE)

    def test_cheap_rate_press_starts_boost_then_completes(self) -> None:
        self.press()
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.poll(0)  # grace: read-back not there yet
        self.poll(119.0)
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.assertTrue(self.ctl.st.seen_running)
        self.poll(60.0)
        self.assertEqual(self.hub.switches[SWITCH], "on")
        self.poll(0)  # countdown finished
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.writer.posts, [120])  # nothing posted on completion
        self.assertEqual(self.actions(), ["started", "completed"])

    def test_expensive_rate_press_queues_then_fires_when_cheap_returns(self) -> None:
        self.hub.switches[TARIFF] = "off"
        self.press()
        self.poll(0)
        self.assertEqual(self.ctl.st.state, QUEUED)
        self.assertEqual(self.hub.switches[SWITCH], "on")  # stays lit in HomeKit
        for _ in range(4):
            self.poll(0)
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.ctl.st.state, QUEUED)
        self.hub.switches[TARIFF] = "on"
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.assertEqual(self.actions(), ["queued", "started"])

    def test_early_cancel_while_queued(self) -> None:
        self.hub.switches[TARIFF] = "off"
        self.press()
        self.poll(0)
        self.hub.switches[SWITCH] = "off"
        self.poll(0)
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.writer.posts, [])
        self.hub.switches[TARIFF] = "on"
        self.poll(0)  # cheap rate returns, but nothing is queued any more
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.actions(), ["queued", "cancelled"])

    def test_early_cancel_while_active_posts_zero(self) -> None:
        self.press()
        self.poll(0)
        self.poll(110)
        self.hub.switches[SWITCH] = "off"
        self.poll(105)
        self.assertEqual(self.writer.posts, [120, 0])
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.actions(), ["started", "cancelled"])
        self.assertEqual(self.hub.commands, [])  # the switch was already off

    def test_alarm_refuses_a_press(self) -> None:
        self.press()
        self.poll(0, alarm=1)
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.actions(), ["refused"])

    def test_alarm_cancels_a_queued_boost(self) -> None:
        self.hub.switches[TARIFF] = "off"
        self.press()
        self.poll(0)
        self.poll(0, alarm=1)
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.ctl.st.state, IDLE)
        self.hub.switches[TARIFF] = "on"
        self.poll(0)
        self.assertEqual(self.writer.posts, [])

    def test_alarm_never_lets_a_queued_boost_fire_on_the_same_poll(self) -> None:
        self.hub.switches[TARIFF] = "off"
        self.press()
        self.poll(0)
        self.hub.switches[TARIFF] = "on"
        self.poll(0, alarm=1)
        self.assertEqual(self.writer.posts, [])

    def test_alarm_aborts_an_active_boost(self) -> None:
        self.press()
        self.poll(0)
        self.poll(118)
        self.poll(117, alarm=1)
        self.assertEqual(self.writer.posts, [120, 0])
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.actions(), ["started", "aborted"])

    def test_boost_already_running_is_adopted_without_posting(self) -> None:
        self.press()
        self.poll(77)
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.assertTrue(self.ctl.st.adopted)
        self.poll(0)  # it finished
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.actions(), ["adopted", "completed"])

    def test_readback_failure_after_grace_turns_switch_off(self) -> None:
        self.press()
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])
        self.poll(0)
        self.poll(0)
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.poll(0)  # third read without a boost showing
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.writer.posts, [120])
        self.assertEqual(self.actions(), ["started", "error"])

    def test_gateway_rejecting_the_post_turns_switch_off_and_does_not_retry(self) -> None:
        self.writer.ok = False
        self.press()
        self.poll(0)
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertEqual(self.actions(), ["error"])

    def test_missing_7209_reading_waits(self) -> None:
        self.press()
        self.poll(None)
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.ctl.st.state, IDLE)
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])

    def test_failed_cancel_is_retried_then_given_up(self) -> None:
        self.press()
        self.poll(0)
        self.poll(100)
        self.hub.switches[SWITCH] = "off"
        self.writer.ok = False
        for _ in range(4):
            self.poll(99)
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.writer.ok = True
        self.poll(99)
        self.assertEqual(self.writer.posts[-1], 0)
        self.assertEqual(self.ctl.st.state, IDLE)

    def test_unconfirmed_cancel_is_logged(self) -> None:
        self.press()
        self.poll(0)
        self.poll(100)
        self.hub.switches[SWITCH] = "off"
        self.poll(99)
        for _ in range(3):
            self.poll(98)  # heat pump still shows a boost
        self.assertIn("error", self.actions())


class ResilienceTests(BoostTestCase):
    def test_hubitat_down_never_raises_or_writes(self) -> None:
        self.hub.down = True
        for _ in range(5):
            self.poll(0)
        self.assertEqual(self.writer.posts, [])

    def test_hubitat_outage_while_active_does_not_cancel_or_complete(self) -> None:
        self.press()
        self.poll(0)
        self.poll(100)
        self.hub.down = True
        for _ in range(4):
            self.poll(99)
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.assertEqual(self.writer.posts, [120])

    def test_switch_that_will_not_turn_off_does_not_restart_the_boost(self) -> None:
        self.press()
        self.poll(0)
        self.poll(100)
        self.hub.fail_commands = True
        self.poll(0)  # finished, but Hubitat refuses the off command
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertTrue(self.ctl.st.pending_off)
        for _ in range(3):
            self.poll(0)
        self.assertEqual(self.writer.posts, [120])  # no second boost
        self.hub.fail_commands = False
        self.poll(0)
        self.assertEqual(self.hub.switches[SWITCH], "off")
        self.assertFalse(self.ctl.st.pending_off)

    def test_garbage_tariff_state_waits(self) -> None:
        self.hub.switches[TARIFF] = "unknown"
        self.press()
        self.poll(0)  # not "on", so it is treated as expensive: queue, never write
        self.assertEqual(self.writer.posts, [])
        self.assertEqual(self.ctl.st.state, QUEUED)


class PersistenceTests(BoostTestCase):
    def _restart(self) -> None:
        self.store.close()
        self.store = Store(self.db)
        self.ctl = self._controller()

    def test_queued_state_survives_a_restart_and_fires(self) -> None:
        self.hub.switches[TARIFF] = "off"
        self.press()
        self.poll(0)
        self._restart()
        self.assertEqual(self.ctl.st.state, QUEUED)
        self.poll(0)
        self.assertEqual(self.writer.posts, [])
        self.hub.switches[TARIFF] = "on"
        self.poll(0)
        self.assertEqual(self.writer.posts, [120])

    def test_active_state_survives_a_restart_without_reposting(self) -> None:
        self.press()
        self.poll(0)
        self.poll(110)
        self._restart()
        self.assertEqual(self.ctl.st.state, ACTIVE)
        self.assertTrue(self.ctl.st.seen_running)
        self.poll(100)
        self.assertEqual(self.writer.posts, [120])
        self.poll(0)
        self.assertEqual(self.ctl.st.state, IDLE)
        self.assertEqual(self.hub.switches[SWITCH], "off")

    def test_corrupt_state_starts_idle(self) -> None:
        self.store.set_meta(boost_module.STATE_KEY, "{not json")
        self.assertEqual(self._controller().st.state, IDLE)

    def test_events_are_stored(self) -> None:
        self.press()
        self.poll(0)
        events = [e for e in self.store.events_between(None, None) if e.kind == EVENT_KIND]
        self.assertEqual(len(events), 1)
        self.assertIn("summary", events[0].payload)


class WriteRequestTests(unittest.TestCase):
    def test_exact_post_format(self) -> None:
        request = build_write_request("http://gateway.invalid/", 120)
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.full_url, "http://gateway.invalid/")
        self.assertEqual(request.data, b"SETHP%3A7209=120.0")
        self.assertEqual(request.get_header("Content-type"), "application/x-www-form-urlencoded")
        self.assertEqual(build_write_request("http://gateway.invalid/?id=20", 0).data, b"SETHP%3A7209=0.0")
        self.assertEqual(build_write_request("http://gateway.invalid/config", 0).full_url, "http://gateway.invalid/")

    def test_rejects_out_of_range_or_odd_values_and_hosts(self) -> None:
        for bad in (-1, 1441, 120.5, "120", True, None):
            with self.assertRaises(ValueError):
                build_write_request("http://gateway.invalid/", bad)  # type: ignore[arg-type]
        for url in ("file:///etc/passwd", "http://user:pw@gateway.invalid/", "ftp://x/"):
            with self.assertRaises(ValueError):
                build_write_request(url, 10)

    def test_writer_uses_the_opener_and_accepts_2xx_and_3xx(self) -> None:
        seen = []

        class Resp:
            def __init__(self, status):
                self.status = status

            def read(self, n=-1):
                return b""

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            def __init__(self, outcome):
                self.outcome = outcome

            def open(self, request, timeout=None):
                seen.append((request.get_method(), request.data))
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return Resp(self.outcome)

        self.assertTrue(H66Writer("http://gateway.invalid/", opener=Opener(200)).set_minutes(120))
        self.assertTrue(H66Writer("http://gateway.invalid/", opener=Opener(302)).set_minutes(0))
        err = urllib.error.HTTPError("http://gateway.invalid/", 302, "Found", {}, None)  # type: ignore[arg-type]
        self.assertTrue(H66Writer("http://gateway.invalid/", opener=Opener(err)).set_minutes(0))
        err500 = urllib.error.HTTPError("http://gateway.invalid/", 500, "Boom", {}, None)  # type: ignore[arg-type]
        self.assertFalse(H66Writer("http://gateway.invalid/", opener=Opener(err500)).set_minutes(0))
        self.assertFalse(H66Writer("http://gateway.invalid/", opener=Opener(OSError("down"))).set_minutes(0))
        self.assertEqual(seen[0], ("POST", b"SETHP%3A7209=120.0"))

    def test_writer_against_a_local_server(self) -> None:
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                calls.append((self.path, self.rfile.read(length)))
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                calls.append(("GET", self.path))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, fmt, *args) -> None:
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            writer = H66Writer(f"http://127.0.0.1:{server.server_address[1]}/", timeout=5)
            self.assertTrue(writer.set_minutes(120))
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(calls, [("/", b"SETHP%3A7209=120.0")])  # one POST, redirect not followed


class MakerClientTests(unittest.TestCase):
    def test_reads_switch_attribute(self) -> None:
        body = '{"id":"510","attributes":[{"name":"switch","currentValue":"on"}]}'
        client = MakerClient(lambda path, timeout: (200, body))
        self.assertEqual(client.switch_state(510), "on")
        self.assertIsNone(MakerClient(lambda p, t: (500, "")).switch_state(510))
        self.assertIsNone(MakerClient(lambda p, t: (200, "not json")).switch_state(510))
        self.assertIsNone(MakerClient(lambda p, t: (200, '{"attributes":[]}')).switch_state(510))

    def test_commands_and_errors_never_log_the_token(self) -> None:
        paths = []

        def getter(path, timeout):
            paths.append(path)
            raise urllib.error.URLError("http://hub/x?access_token=SECRETTOKEN refused")

        client = MakerClient(getter)
        with self.assertLogs("h66poller.hubitat", level=logging.WARNING) as logs:
            self.assertFalse(client.set_switch(510, False))
            self.assertIsNone(client.switch_state(495))
        self.assertNotIn("SECRETTOKEN", "\n".join(logs.output))
        self.assertEqual(paths, ["/devices/510/off", "/devices/495"])
        ok = MakerClient(lambda p, t: (200, "{}"))
        self.assertTrue(ok.set_switch(510, True))


class ConfigTests(unittest.TestCase):
    def test_disabled_by_default(self) -> None:
        self.assertFalse(parse_config(None).enabled)
        self.assertFalse(parse_config({"enabled": False, "switch_device_id": 1}).enabled)

    def test_valid_block(self) -> None:
        cfg = parse_config({"enabled": True, "switch_device_id": 510, "tariff_device_id": 495})
        self.assertEqual((cfg.switch_device_id, cfg.tariff_device_id, cfg.minutes, cfg.grace_polls), (510, 495, 120, 3))

    def test_bad_blocks(self) -> None:
        for data in (
            {"enabled": True},
            {"enabled": True, "switch_device_id": 5, "tariff_device_id": 5},
            {"enabled": True, "switch_device_id": 1, "tariff_device_id": 2, "minutes": 2000},
            {"enabled": True, "switch_device_id": 1, "tariff_device_id": 2, "minutes": 0},
        ):
            with self.assertRaises(BoostConfigError):
                parse_config(data)


class SingleRegisterTests(unittest.TestCase):
    def test_boost_module_can_only_post_register_7209(self) -> None:
        self.assertEqual(boost_module.REGISTER, "7209")
        self.assertEqual(boost_module.FIELD_NAME, "SETHP:7209")
        tree = ast.parse((ROOT / "poller" / "boost.py").read_text(encoding="utf-8"))
        requests = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "Request"
        ]
        self.assertEqual(len(requests), 1)
        method = [kw.value.value for kw in requests[0].keywords if kw.arg == "method"]
        self.assertEqual(method, ["POST"])
        sethp = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.upper().startswith("SETHP")]
        self.assertEqual(sethp, ["SETHP:"])  # only the prefix that FIELD_NAME completes with the register

    def test_no_other_module_can_post(self) -> None:
        for path in (ROOT / "poller").glob("*.py"):
            if path.name == "boost.py":
                continue
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("SETHP", text.upper(), path.name)
            self.assertNotIn("build_write_request", text, path.name)

    def test_controller_only_posts_zero_or_the_configured_minutes(self) -> None:
        # FakeWriter asserts this on every call; this guards the config limit too.
        with self.assertRaises(ValueError):
            build_write_request("http://gateway.invalid/", 1441)


if __name__ == "__main__":
    unittest.main()
