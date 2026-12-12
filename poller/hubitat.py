"""Optional, change-only push of H66 readings to Hubitat virtual devices.

Off unless ``hubitat_push.enabled`` is true in config.json. When it is on,
a value is sent only when it has changed (a number must move by at least its
``min_change``), no faster than ``min_interval_seconds`` per device, and from
a background thread with a short timeout, so a slow or absent Hubitat can
never hold up the 15 second poll. Failed sends are retried after a back-off.

It uses the Hubitat Maker API shape, a GET such as
``<base_url>/devices/<id>/<command>[/<value>]?access_token=<token>``. The
access token is read in memory from ``token_file`` (a path to a file kept
outside the repository), the H66_HUBITAT_TOKEN environment variable, or
``access_token`` in config.json (not committed). It is never logged or printed. It never talks to the heat pump.

Example mapping entry:
    {"source": "compressor", "device_id": 123, "kind": "switch"}
    {"source": "flow_temp", "device_id": 124, "kind": "number",
     "command": "setTemperature", "min_change": 0.5, "decimals": 1}
"""

from __future__ import annotations

import json
import logging
import os
import re
import queue
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from poller.model import Sample
from poller.runs import unit_state

log = logging.getLogger("h66poller.hubitat")

KINDS = ("switch", "contact", "number", "variable")
SOURCES = (
    "compressor",
    "immersion",
    "add_step1",
    "add_step2",
    "valve_hot_water",
    "alarm",
    "alarm_code",
    "flow_temp",
    "return_temp",
    "outdoor_temp",
    "hot_water_top_temp",
    "brine_in",
    "brine_out",
    "rad_return",
)
_TEMP_REGISTERS = {
    "rad_return": "0001",
    "flow_temp": "0004",
    "return_temp": "0003",
    "outdoor_temp": "0007",
    "hot_water_top_temp": "0009",
    "brine_in": "0005",
    "brine_out": "0006",
}


class HubitatConfigError(ValueError):
    pass


@dataclass
class Mapping:
    source: str
    device_id: int
    kind: str = "switch"
    command: str = "setTemperature"
    min_change: float = 0.5
    decimals: int = 1

    @property
    def key(self) -> str:
        return f"{self.source}:{self.device_id}"


@dataclass
class HubitatConfig:
    enabled: bool = False
    base_url: str = ""
    token: str = field(default="", repr=False)
    mappings: list[Mapping] = field(default_factory=list)
    min_interval_seconds: float = 15.0
    timeout_seconds: float = 2.0
    retry_seconds: float = 60.0


def _load_token(data: dict) -> str:
    """Read the token without ever echoing it, even in an error message."""
    env = os.environ.get("H66_HUBITAT_TOKEN")
    if env:
        return env.strip()
    token_file = data.get("token_file")
    if token_file:
        try:
            text = Path(str(token_file)).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise HubitatConfigError(f"hubitat_push.token_file could not be read ({type(exc).__name__})") from None
        found = re.search(r"access_token=([^\s&\"']+)", text)
        return (found.group(1) if found else text.strip().split()[0] if text.strip() else "")
    return str(data.get("access_token") or "")


def parse_config(data: dict | None) -> HubitatConfig:
    """Read the ``hubitat_push`` block. Missing or disabled means off."""
    if not data or not data.get("enabled"):
        return HubitatConfig(enabled=False)
    base = str(data.get("base_url") or "").strip().rstrip("/")
    token = _load_token(data)
    parts = urllib.parse.urlsplit(base)
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.query:
        raise HubitatConfigError("hubitat_push.base_url must be like http://hub/apps/api/<app id>")
    if not token:
        raise HubitatConfigError("hubitat_push needs token_file, access_token or H66_HUBITAT_TOKEN")
    mappings = []
    for item in data.get("devices") or []:
        source = str(item.get("source"))
        kind = str(item.get("kind") or "switch")
        if source not in SOURCES:
            raise HubitatConfigError(f"unknown hubitat_push source {source!r}")
        if kind not in KINDS:
            raise HubitatConfigError(f"unknown hubitat_push kind {kind!r}")
        numeric = source in _TEMP_REGISTERS or source == "alarm_code"
        if kind in {"number", "variable"} and not numeric:
            raise HubitatConfigError(f"{source!r} is on/off, so use kind switch or contact")
        if kind in {"switch", "contact"} and source == "alarm_code":
            raise HubitatConfigError("alarm_code is a number, so use kind variable or number")
        mappings.append(
            Mapping(
                source=source,
                device_id=int(item["device_id"]),
                kind=kind,
                command=str(item.get("command") or "setTemperature"),
                min_change=float(item.get("min_change", 0.5)),
                decimals=int(item.get("decimals", 1)),
            )
        )
    if not mappings:
        raise HubitatConfigError("hubitat_push is enabled but has no devices")
    return HubitatConfig(
        enabled=True,
        base_url=base,
        token=token,
        mappings=mappings,
        min_interval_seconds=max(1.0, float(data.get("min_interval_seconds", 15))),
        timeout_seconds=min(10.0, max(0.5, float(data.get("timeout_seconds", 2)))),
        retry_seconds=max(5.0, float(data.get("retry_seconds", 60))),
    )


def values_from_sample(sample: Sample) -> dict[str, float | None]:
    """The few readings that can be pushed. None means unknown."""
    state = unit_state(sample)
    values: dict[str, float | None] = {
        "compressor": 1.0 if state["compressor"] else 0.0,
        "immersion": 1.0 if state["immersion"] else 0.0,
        "add_step1": 1.0 if state["step1"] else 0.0,
        "add_step2": 1.0 if state["step2"] else 0.0,
        "valve_hot_water": 1.0 if state["hot_water"] else 0.0,
        "alarm": 1.0 if (sample.status.alarm_active or (sample.raw("1A20") or 0) >= 0.5) else 0.0,
        "alarm_code": sample.raw("BA91"),
    }
    for source, idx in _TEMP_REGISTERS.items():
        values[source] = sample.value(idx)
    return values


def request_path(mapping: Mapping, value: float) -> str:
    """The Maker API path (no host, no token) for one update."""
    base = f"/devices/{int(mapping.device_id)}"
    if mapping.kind == "switch":
        return f"{base}/{'on' if value >= 0.5 else 'off'}"
    if mapping.kind == "contact":
        return f"{base}/{'open' if value >= 0.5 else 'close'}"
    if mapping.kind == "variable":
        return f"{base}/{urllib.parse.quote(mapping.command)}/{int(round(float(value)))}"
    shown = round(float(value), mapping.decimals)
    return f"{base}/{urllib.parse.quote(mapping.command)}/{shown}"


class ChangeTracker:
    """Decides what to send. Holds no network code, so it is easy to test."""

    def __init__(self, mappings: list[Mapping], *, min_interval_seconds: float, retry_seconds: float = 60.0) -> None:
        self.mappings = mappings
        self.min_interval = min_interval_seconds
        self.retry = retry_seconds
        self._sent: dict[str, float] = {}
        self._sent_at: dict[str, float] = {}
        self._failed_at: dict[str, float] = {}

    def due(self, values: dict[str, float | None], now: float) -> list[tuple[Mapping, float]]:
        out = []
        for mapping in self.mappings:
            value = values.get(mapping.source)
            if value is None:
                continue
            key = mapping.key
            if key in self._failed_at and now - self._failed_at[key] < self.retry:
                continue
            if key in self._sent_at and now - self._sent_at[key] < self.min_interval:
                continue
            if self._differs(mapping, self._sent.get(key), value):
                out.append((mapping, value))
        return out

    @staticmethod
    def _differs(mapping: Mapping, previous: float | None, value: float) -> bool:
        if previous is None:
            return True
        if mapping.kind == "variable":
            return int(round(value)) != int(round(previous))
        if mapping.kind == "number":
            return abs(float(value) - float(previous)) >= max(mapping.min_change, 10 ** (-mapping.decimals) / 2)
        return (value >= 0.5) != (previous >= 0.5)

    def sent(self, mapping: Mapping, value: float, now: float) -> None:
        self._sent[mapping.key] = value
        self._sent_at[mapping.key] = now
        self._failed_at.pop(mapping.key, None)

    def failed(self, mapping: Mapping, now: float) -> None:
        self._failed_at[mapping.key] = now


Sender = Callable[[str, float], Optional[int]]


def make_sender(cfg: HubitatConfig) -> Sender:
    def send(path: str, timeout: float) -> int | None:
        query = urllib.parse.urlencode({"access_token": cfg.token})
        request = urllib.request.Request(
            f"{cfg.base_url}{path}?{query}",
            data=None,
            method="GET",
            headers={"User-Agent": "h66-poller-hubitat/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            response.read(256)
            return response.status

    return send


def make_getter(cfg: HubitatConfig) -> Callable[[str, float], tuple]:
    """GET a Maker API path and return (status, body text). Never logs the token."""

    def get(path: str, timeout: float) -> tuple:
        query = urllib.parse.urlencode({"access_token": cfg.token})
        request = urllib.request.Request(
            f"{cfg.base_url}{path}?{query}",
            data=None,
            method="GET",
            headers={"User-Agent": "h66-poller-hubitat/1.0"},
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read(65536).decode("utf-8", errors="replace")

    return get


class MakerClient:
    """Read a switch and turn it on or off through the Maker API (GET only).

    Every failure is swallowed into None / False with only the exception type
    logged, so a Hubitat hiccup can never raise into the poll loop.
    """

    def __init__(self, getter: Callable[[str, float], tuple], timeout: float = 3.0) -> None:
        self._get = getter
        self._timeout = timeout

    def switch_state(self, device_id: int) -> Optional[str]:
        try:
            status, body = self._get(f"/devices/{int(device_id)}", self._timeout)
            if status != 200:
                return None
            data = json.loads(body)
        except Exception as exc:  # noqa: BLE001
            log.warning("Hubitat read of device %s failed: %s", device_id, type(exc).__name__)
            return None
        attributes = data.get("attributes") if isinstance(data, dict) else None
        value = None
        if isinstance(attributes, list):
            for item in attributes:
                if isinstance(item, dict) and item.get("name") == "switch":
                    value = item.get("currentValue")
        elif isinstance(attributes, dict):
            value = attributes.get("switch")
        if value is None and isinstance(data, dict):
            value = data.get("switch")
        return value if value in ("on", "off") else None

    def set_switch(self, device_id: int, on: bool) -> bool:
        try:
            status, _body = self._get(f"/devices/{int(device_id)}/{'on' if on else 'off'}", self._timeout)
            return status == 200
        except Exception as exc:  # noqa: BLE001
            log.warning("Hubitat command to device %s failed: %s", device_id, type(exc).__name__)
            return False


class HubitatPusher:
    """Background worker. ``submit`` never blocks the poll loop."""

    def __init__(self, cfg: HubitatConfig, sender: Sender | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self.cfg = cfg
        self._send = sender or make_sender(cfg)
        self._clock = clock
        self.tracker = ChangeTracker(
            cfg.mappings, min_interval_seconds=cfg.min_interval_seconds, retry_seconds=cfg.retry_seconds
        )
        self._queue: queue.Queue = queue.Queue(maxsize=1)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="h66-hubitat-push", daemon=True)
        self._thread.start()
        log.info("Hubitat change-only push is on for %s device(s)", len(self.cfg.mappings))

    def submit(self, values: dict[str, float | None]) -> None:
        try:
            self._queue.put_nowait(values)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(values)
            except queue.Full:
                pass

    def process(self, values: dict[str, float | None]) -> int:
        """Send whatever has changed. Returns how many sends succeeded."""
        now = self._clock()
        done = 0
        for mapping, value in self.tracker.due(values, now):
            try:
                status = self._send(request_path(mapping, value), self.cfg.timeout_seconds)
                self.tracker.sent(mapping, value, self._clock())
                done += 1
                log.info("Hubitat push %s -> device %s: HTTP %s", mapping.source, mapping.device_id, status or "ok")
            except Exception as exc:  # noqa: BLE001 — a Hubitat hiccup must never matter
                self.tracker.failed(mapping, self._clock())
                code = getattr(exc, "code", None)
                log.warning(
                    "Hubitat push for %s failed: %s%s",
                    mapping.source,
                    type(exc).__name__,
                    f" (HTTP {code})" if code else "",
                )
        return done

    def _run(self) -> None:
        while True:
            values = self._queue.get()
            try:
                self.process(values)
            except Exception as exc:  # noqa: BLE001
                log.warning("Hubitat push error: %s", type(exc).__name__)
