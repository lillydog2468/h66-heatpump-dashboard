"""Read-only view of the garden sewage plant from Hubitat.

The poller only GETs device state and recent events. It never sends a
command to a sewage device: no on, no off, no valve pulse.

Local Hubitat endpoints (no Maker API token required on the LAN):

    GET {hubitat_url}/device/fullJson/<id>
    GET {hubitat_url}/device/eventsJson/<id>

Devices, with the defaults used when config.json omits them:

    375  Sewage float switch     on = High water, off = Low water
    488  Sewage compressor plug  on = Running, off = Off
    463  Sewage agitation        on while an aeration/agitation cycle is active
    421  Sewage bubbles 1        pulse for Position 1 (Aeration)
    461  Sewage bubbles 2        pulse for Position 2 (Pumping)

Valve position is inferred from the most recent ``switch: on`` between 461
(pumping) and 421 (aeration). Either relay currently on means the valve is
still moving. Both relays on at once is a fault.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from poller.model import as_utc, iso, utc_now

log = logging.getLogger("h66poller.sewage")

DEFAULT_FLOAT_ID = 375
DEFAULT_COMPRESSOR_ID = 488
DEFAULT_AGITATION_ID = 463
DEFAULT_AERATION_VALVE_ID = 421
DEFAULT_PUMPING_VALVE_ID = 461
DEFAULT_LONG_RUN_HOURS = 12
DEFAULT_HISTORY_HOURS = 48
LONG_RUN_SECONDS = DEFAULT_LONG_RUN_HOURS * 3600

FULL_JSON_PATH = "/device/fullJson/"
EVENTS_JSON_PATH = "/device/eventsJson/"
# fullJson is current state only. eventsJson for a Matter plug can be several
# megabytes because Hubitat stores every power/voltage/amperage/energy sample.
# /device/eventsJson/<id> has no query parameter to shrink that log.
FULL_JSON_MAX_BYTES = 256 * 1024
EVENTS_JSON_MAX_BYTES = 8 * 1024 * 1024
_NOISY_EVENT_NAMES = frozenset({"power", "voltage", "amperage", "energy", "current"})

_ON = frozenset({"on", "open", "true", "1"})
_OFF = frozenset({"off", "closed", "false", "0"})

Getter = Callable[[str, float], tuple[int, str]]


class SewageConfigError(ValueError):
    pass


@dataclass
class SewageConfig:
    enabled: bool = False
    hubitat_url: str = ""
    timeout_seconds: float = 3.0
    timezone: str = "Europe/London"
    float_device_id: int = DEFAULT_FLOAT_ID
    compressor_device_id: int = DEFAULT_COMPRESSOR_ID
    agitation_device_id: int = DEFAULT_AGITATION_ID
    aeration_valve_device_id: int = DEFAULT_AERATION_VALVE_ID
    pumping_valve_device_id: int = DEFAULT_PUMPING_VALVE_ID
    long_run_hours: float = DEFAULT_LONG_RUN_HOURS
    history_hours: int = DEFAULT_HISTORY_HOURS

    @property
    def device_ids(self) -> tuple[int, ...]:
        return (
            self.float_device_id,
            self.compressor_device_id,
            self.agitation_device_id,
            self.aeration_valve_device_id,
            self.pumping_valve_device_id,
        )


@dataclass
class SwitchEvent:
    ts: datetime
    device_id: int
    value: str  # "on" or "off"

    def as_row(self) -> tuple[str, int, str]:
        return (iso(self.ts), int(self.device_id), self.value)


@dataclass
class DeviceSnapshot:
    device_id: int
    switch: Optional[str] = None  # "on", "off", or None if unread
    since: Optional[datetime] = None
    events: list[SwitchEvent] = field(default_factory=list)
    rule_events: list = field(default_factory=list)
    ok: bool = False


@dataclass
class SewageReading:
    ts: datetime
    devices: dict[int, DeviceSnapshot]
    partial: bool = False

    def switch(self, device_id: int) -> Optional[str]:
        snap = self.devices.get(device_id)
        return None if snap is None else snap.switch


def _hub_origin(url: str) -> str:
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise SewageConfigError("sewage.hubitat_url must be like http://hubitat")
    if parts.query or parts.username or parts.password:
        raise SewageConfigError("sewage.hubitat_url must not include a query, user, or password")
    return f"{parts.scheme}://{parts.netloc}"


def _origin_from_maker(base_url: str) -> str:
    parts = urllib.parse.urlsplit(str(base_url or "").strip())
    if parts.scheme in {"http", "https"} and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return ""


def parse_config(data: Optional[dict], *, maker_base_url: str = "", timezone_name: str = "Europe/London") -> SewageConfig:
    """Read the ``sewage`` block. Missing, disabled, or no Hubitat URL means off."""
    data = data or {}
    if not data.get("enabled"):
        return SewageConfig(enabled=False, timezone=timezone_name)
    raw_url = str(data.get("hubitat_url") or "").strip()
    if not raw_url:
        raw_url = _origin_from_maker(maker_base_url)
    if not raw_url:
        log.warning("sewage is enabled but no hubitat_url is set, so sewage polling stays off")
        return SewageConfig(enabled=False, timezone=timezone_name)
    origin = _hub_origin(raw_url if "://" in raw_url else "http://" + raw_url)
    timeout = min(10.0, max(0.5, float(data.get("timeout_seconds", 3))))
    long_run = float(data.get("long_run_hours", DEFAULT_LONG_RUN_HOURS))
    if long_run <= 0:
        long_run = DEFAULT_LONG_RUN_HOURS
    history = int(data.get("history_hours", DEFAULT_HISTORY_HOURS))
    history = min(168, max(6, history))
    return SewageConfig(
        enabled=True,
        hubitat_url=origin,
        timeout_seconds=timeout,
        timezone=timezone_name,
        float_device_id=int(data.get("float_device_id", DEFAULT_FLOAT_ID)),
        compressor_device_id=int(data.get("compressor_device_id", DEFAULT_COMPRESSOR_ID)),
        agitation_device_id=int(data.get("agitation_device_id", DEFAULT_AGITATION_ID)),
        aeration_valve_device_id=int(data.get("aeration_valve_device_id", DEFAULT_AERATION_VALVE_ID)),
        pumping_valve_device_id=int(data.get("pumping_valve_device_id", DEFAULT_PUMPING_VALVE_ID)),
        long_run_hours=long_run,
        history_hours=history,
    )


def parse_switch_value(value) -> Optional[str]:
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in _ON:
        return "on"
    if text in _OFF:
        return "off"
    return None


_DATE_FORMATS = (
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%dT%H:%M:%S.%f%z",
    "%Y-%m-%d %H:%M:%S%z",
    "%Y-%m-%d %H:%M:%S.%f%z",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
)


def parse_hubitat_date(text, *, timezone_name: str = "UTC") -> Optional[datetime]:
    """Parse a Hubitat event or state timestamp into UTC."""
    if text is None:
        return None
    raw = str(text).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    # Hubitat often writes +0000 rather than +00:00.
    raw = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", raw)
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
        return as_utc(parsed).replace(microsecond=0)
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(str(text).strip().replace("Z", "+0000"), fmt)
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ZoneInfo(timezone_name))
        return as_utc(parsed).replace(microsecond=0)
    return None


def _switch_from_states(states) -> tuple[Optional[str], Optional[str]]:
    """Return (switch value, date text) from a currentStates payload."""
    if isinstance(states, dict):
        item = states.get("switch")
        if isinstance(item, dict):
            return parse_switch_value(item.get("value") or item.get("currentValue")), item.get("date")
        return parse_switch_value(item), None
    if isinstance(states, list):
        for item in states:
            if not isinstance(item, dict):
                continue
            key = item.get("key") or item.get("name") or item.get("attribute")
            if key == "switch":
                return parse_switch_value(item.get("value") or item.get("currentValue")), item.get("date")
    return None, None


def parse_full_json(payload, *, timezone_name: str = "UTC") -> tuple[Optional[str], Optional[datetime]]:
    """Read the switch attribute and its timestamp from /device/fullJson."""
    if not isinstance(payload, dict):
        return None, None
    candidates = [payload]
    device = payload.get("device")
    if isinstance(device, dict):
        candidates.append(device)
    switch = None
    date_text = None
    for body in candidates:
        found, found_date = _switch_from_states(body.get("currentStates"))
        if found:
            switch, date_text = found, found_date or date_text
            break
        attributes = body.get("attributes")
        if isinstance(attributes, list):
            for item in attributes:
                if isinstance(item, dict) and item.get("name") == "switch":
                    switch = parse_switch_value(item.get("currentValue") or item.get("value"))
                    date_text = item.get("date") or date_text
                    break
        elif isinstance(attributes, dict) and "switch" in attributes:
            switch = parse_switch_value(attributes.get("switch"))
        if switch:
            break
        if body.get("switch") is not None:
            switch = parse_switch_value(body.get("switch"))
            break
    since = parse_hubitat_date(date_text, timezone_name=timezone_name) if date_text else None
    return switch, since


def parse_events_json(payload, device_id: int, *, timezone_name: str = "UTC") -> list[SwitchEvent]:
    """Keep switch on/off events from /device/eventsJson. Newest last."""
    rows = payload
    if isinstance(payload, dict):
        rows = payload.get("events") or payload.get("eventList") or []
    if not isinstance(rows, list):
        return []
    found: list[SwitchEvent] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("attribute") or "").strip().lower()
        if name in _NOISY_EVENT_NAMES:
            continue
        value = parse_switch_value(item.get("value"))
        if value is None:
            continue
        # Local eventsJson uses name=switch. Ignore command-on / command-off
        # and any other attribute.
        if name and name != "switch":
            continue
        ts = parse_hubitat_date(item.get("date") or item.get("timestamp"), timezone_name=timezone_name)
        if ts is None:
            continue
        found.append(SwitchEvent(ts=ts, device_id=int(device_id), value=value))
    found.sort(key=lambda event: (event.ts, event.value))
    return found


def read_limit_for(path: str) -> int:
    """Byte cap for one Hubitat GET. eventsJson is large; fullJson stays small."""
    if path.startswith(EVENTS_JSON_PATH):
        return EVENTS_JSON_MAX_BYTES
    return FULL_JSON_MAX_BYTES


def make_getter(cfg: SewageConfig) -> Getter:
    """GET a Hubitat path. Never logs a token; these local endpoints use none."""

    def get(path: str, timeout: float) -> tuple[int, str]:
        request = urllib.request.Request(
            f"{cfg.hubitat_url}{path}",
            data=None,
            method="GET",
            headers={"User-Agent": "h66-poller-sewage/1.0", "Accept": "application/json"},
        )
        limit = read_limit_for(path)
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            raw = response.read(limit + 1)
            if len(raw) > limit:
                log.warning("sewage read %s exceeded the %s byte cap", path, limit)
                return response.status, ""
            return response.status, raw.decode("utf-8", errors="replace")

    return get


def _read_path(getter: Getter, path: str, timeout: float) -> Optional[object]:
    try:
        status, body = getter(path, timeout)
        if status != 200 or not body:
            return None
        return json.loads(body)
    except Exception as exc:  # noqa: BLE001 — Hubitat must never stop the H66 poll
        log.warning("sewage read %s failed: %s", path, type(exc).__name__)
        return None


def fetch_device(cfg: SewageConfig, device_id: int, getter: Getter | None = None) -> DeviceSnapshot:
    getter = getter or make_getter(cfg)
    snap = DeviceSnapshot(device_id=int(device_id))
    full = _read_path(getter, f"{FULL_JSON_PATH}{int(device_id)}", cfg.timeout_seconds)
    if full is not None:
        switch, since = parse_full_json(full, timezone_name=cfg.timezone)
        snap.switch = switch
        snap.since = since
        snap.ok = switch is not None
    events_payload = _read_path(getter, f"{EVENTS_JSON_PATH}{int(device_id)}", cfg.timeout_seconds)
    if events_payload is not None:
        snap.events = parse_events_json(events_payload, device_id, timezone_name=cfg.timezone)
        from poller.sewage_rules import parse_rule_events

        snap.rule_events = parse_rule_events(events_payload, device_id, timezone_name=cfg.timezone)
        # Drop the raw Hubitat log immediately. Matter plugs fill it with
        # power/voltage/amperage/energy rows that the snapshot never keeps.
        events_payload = None
        if snap.switch is None and snap.events:
            snap.switch = snap.events[-1].value
            snap.since = snap.events[-1].ts
            snap.ok = True
        elif snap.since is None and snap.events and snap.switch:
            for event in reversed(snap.events):
                if event.value == snap.switch:
                    snap.since = event.ts
                    break
    return snap


def fetch_reading(cfg: SewageConfig, getter: Getter | None = None, *, now: datetime | None = None) -> Optional[SewageReading]:
    """Read every sewage device. Returns None only when polling is off."""
    if not cfg.enabled:
        return None
    getter = getter or make_getter(cfg)
    devices: dict[int, DeviceSnapshot] = {}
    workers = min(5, max(1, len(cfg.device_ids)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="h66-sewage") as pool:
        futures = {pool.submit(fetch_device, cfg, device_id, getter): device_id for device_id in cfg.device_ids}
        for future in as_completed(futures):
            device_id = futures[future]
            try:
                devices[device_id] = future.result()
            except Exception as exc:  # noqa: BLE001
                log.warning("sewage device %s failed: %s", device_id, type(exc).__name__)
                devices[device_id] = DeviceSnapshot(device_id=device_id)
    partial = any(not snap.ok for snap in devices.values())
    if all(not snap.ok and not snap.events for snap in devices.values()):
        log.warning("sewage Hubitat read returned nothing")
        return SewageReading(ts=now or utc_now(), devices=devices, partial=True)
    return SewageReading(ts=now or utc_now(), devices=devices, partial=partial)


def _last_on(events: list[SwitchEvent], device_id: int) -> Optional[datetime]:
    latest = None
    for event in events:
        if event.device_id == device_id and event.value == "on":
            if latest is None or event.ts >= latest:
                latest = event.ts
    return latest


def _state_since(events: list[SwitchEvent], device_id: int, value: Optional[str], fallback: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return fallback
    latest = None
    for event in events:
        if event.device_id == device_id and event.value == value:
            if latest is None or event.ts >= latest:
                latest = event.ts
    return latest or fallback


def infer_valve_position(
    events: list[SwitchEvent],
    *,
    aeration_id: int,
    pumping_id: int,
    aeration_switch: Optional[str],
    pumping_switch: Optional[str],
) -> tuple[str, Optional[datetime]]:
    """Most recent switch-on between the two actuator pulses wins."""
    aeration_on = _last_on(events, aeration_id)
    pumping_on = _last_on(events, pumping_id)
    if aeration_switch == "on" and pumping_switch != "on":
        return "aeration", aeration_on
    if pumping_switch == "on" and aeration_switch != "on":
        return "pumping", pumping_on
    if pumping_on and aeration_on:
        if pumping_on > aeration_on:
            return "pumping", pumping_on
        if aeration_on > pumping_on:
            return "aeration", aeration_on
        return "unknown", pumping_on
    if pumping_on:
        return "pumping", pumping_on
    if aeration_on:
        return "aeration", aeration_on
    return "unknown", None


def _duration_seconds(since: Optional[datetime], now: datetime) -> Optional[int]:
    if since is None:
        return None
    return max(0, int((now - since).total_seconds()))


def _water_level(switch: Optional[str]) -> Optional[str]:
    if switch == "on":
        return "high"
    if switch == "off":
        return "low"
    return None


def _on_off(switch: Optional[str]) -> Optional[str]:
    if switch == "on":
        return "on"
    if switch == "off":
        return "off"
    return None


def compressor_runs(events: list[SwitchEvent], device_id: int, *, now: datetime, window_start: datetime) -> list[dict]:
    """Pair compressor on/off events into runs that overlap the window."""
    relevant = [event for event in events if event.device_id == device_id]
    relevant.sort(key=lambda event: event.ts)
    runs: list[dict] = []
    open_start: Optional[datetime] = None
    open_seen = True
    # If the first event in range is off, a run was already under way.
    prior = [event for event in relevant if event.ts < window_start]
    in_window = [event for event in relevant if event.ts >= window_start]
    if prior:
        if prior[-1].value == "on":
            open_start = prior[-1].ts
            open_seen = True
    elif in_window and in_window[0].value == "off":
        open_start = window_start
        open_seen = False
    for event in in_window:
        if event.value == "on":
            if open_start is None:
                open_start = event.ts
                open_seen = True
        elif event.value == "off" and open_start is not None:
            stop = event.ts
            runs.append(
                {
                    "kind": "compressor_run",
                    "t": iso(open_start),
                    "start": iso(open_start),
                    "stop": iso(stop),
                    "duration_seconds": max(0, int((stop - open_start).total_seconds())),
                    "running": False,
                    "start_seen": open_seen,
                    "summary": "Compressor ran for " + _human(int((stop - open_start).total_seconds())),
                }
            )
            open_start = None
            open_seen = True
    if open_start is not None:
        runs.append(
            {
                "kind": "compressor_run",
                "t": iso(open_start),
                "start": iso(open_start),
                "stop": None,
                "duration_seconds": max(0, int((now - open_start).total_seconds())),
                "running": True,
                "start_seen": open_seen,
                "summary": "Compressor running for " + _human(int((now - open_start).total_seconds())),
            }
        )
    return runs


def _human(seconds: int) -> str:
    seconds = max(0, int(seconds))
    minutes = seconds // 60
    if minutes < 1:
        return "under a minute"
    if minutes == 1:
        return "1 min"
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    rem = minutes % 60
    if rem == 0:
        return "1 hour" if hours == 1 else f"{hours} hours"
    return f"{hours} h {rem} min"


def last_pump_down(events: list[SwitchEvent], float_id: int) -> Optional[dict]:
    """Most recent completed High → Low on the float switch."""
    relevant = [event for event in events if event.device_id == float_id]
    relevant.sort(key=lambda event: event.ts)
    last_high: Optional[datetime] = None
    completed: Optional[dict] = None
    for event in relevant:
        if event.value == "on":
            last_high = event.ts
        elif event.value == "off" and last_high is not None:
            completed = {
                "start": iso(last_high),
                "end": iso(event.ts),
                "duration_seconds": max(0, int((event.ts - last_high).total_seconds())),
                "completed": True,
            }
            last_high = None
    return completed


def build_timeline(
    events: list[SwitchEvent],
    *,
    cfg: SewageConfig,
    now: datetime,
) -> list[dict]:
    window_start = now - timedelta(hours=cfg.history_hours)
    items: list[dict] = []
    for event in events:
        if event.ts < window_start:
            continue
        if event.device_id == cfg.float_device_id:
            if event.value == "on":
                items.append({"t": iso(event.ts), "kind": "water_high", "summary": "Water level in container 1 went high"})
            else:
                items.append({"t": iso(event.ts), "kind": "water_low", "summary": "Water level in container 1 went low"})
        elif event.device_id == cfg.pumping_valve_device_id and event.value == "on":
            items.append(
                {
                    "t": iso(event.ts),
                    "kind": "valve_pumping",
                    "summary": "Valve switched to pumping: air into the container 1 airlift, lifting water across into container 2",
                }
            )
        elif event.device_id == cfg.aeration_valve_device_id and event.value == "on":
            items.append(
                {
                    "t": iso(event.ts),
                    "kind": "valve_aeration",
                    "summary": "Valve switched to aeration: air bubbling into container 1 only, with no transfer to container 2",
                }
            )
        elif event.device_id == cfg.agitation_device_id:
            if event.value == "on":
                items.append({"t": iso(event.ts), "kind": "agitation_start", "summary": "Agitation cycle started in container 1"})
            else:
                items.append({"t": iso(event.ts), "kind": "agitation_stop", "summary": "Agitation cycle ended in container 1"})
    items.extend(compressor_runs(events, cfg.compressor_device_id, now=now, window_start=window_start))
    items.sort(key=lambda item: item.get("t") or item.get("start") or "")
    return items


def snapshot_from_reading(
    reading: SewageReading,
    events: list[SwitchEvent],
    cfg: SewageConfig,
    *,
    now: datetime | None = None,
    sample_data: bool = False,
    rule_events: list | None = None,
) -> dict:
    now = now or reading.ts
    float_sw = reading.switch(cfg.float_device_id)
    compressor_sw = reading.switch(cfg.compressor_device_id)
    agitation_sw = reading.switch(cfg.agitation_device_id)
    aeration_sw = reading.switch(cfg.aeration_valve_device_id)
    pumping_sw = reading.switch(cfg.pumping_valve_device_id)

    float_snap = reading.devices.get(cfg.float_device_id)
    compressor_snap = reading.devices.get(cfg.compressor_device_id)
    agitation_snap = reading.devices.get(cfg.agitation_device_id)

    water_since = _state_since(events, cfg.float_device_id, float_sw, float_snap.since if float_snap else None)
    compressor_since = _state_since(
        events, cfg.compressor_device_id, compressor_sw, compressor_snap.since if compressor_snap else None
    )
    agitation_since = _state_since(
        events, cfg.agitation_device_id, agitation_sw, agitation_snap.since if agitation_snap else None
    )
    position, switched = infer_valve_position(
        events,
        aeration_id=cfg.aeration_valve_device_id,
        pumping_id=cfg.pumping_valve_device_id,
        aeration_switch=aeration_sw,
        pumping_switch=pumping_sw,
    )
    moving = aeration_sw == "on" or pumping_sw == "on"
    conflict = aeration_sw == "on" and pumping_sw == "on"
    compressor_running = compressor_sw == "on"
    run_seconds = _duration_seconds(compressor_since, now) if compressor_running else 0
    long_run = bool(compressor_running and run_seconds is not None and run_seconds >= cfg.long_run_hours * 3600)
    water = _water_level(float_sw)
    pump_down = last_pump_down(events, cfg.float_device_id)
    available = any(snap.ok for snap in reading.devices.values()) or bool(events)

    warnings = []
    if conflict:
        warnings.append(
            {
                "kind": "valve_conflict",
                "level": "fault",
                "text": "Fault: both valve actuators (421 and 461) are on at the same time. They must never be on together.",
            }
        )
    if long_run:
        warnings.append(
            {
                "kind": "compressor_long_run",
                "level": "warning",
                "text": "The sewage compressor has been running for more than "
                + str(int(cfg.long_run_hours))
                + " hours, which is unusual.",
            }
        )

    from poller.sewage_rules import RULES_GUIDE, build_rule_activity, current_rule_narrative

    activity = build_rule_activity(
        rule_events or [],
        now=now,
        history_hours=cfg.history_hours,
        float_id=cfg.float_device_id,
        compressor_id=cfg.compressor_device_id,
        agitation_id=cfg.agitation_device_id,
        aeration_id=cfg.aeration_valve_device_id,
        pumping_id=cfg.pumping_valve_device_id,
    )
    payload = {
        "schema": 1,
        "sample": sample_data,
        "available": available,
        "updated": iso(now),
        "partial": reading.partial,
        "water": {
            "level": water,
            "switch": _on_off(float_sw),
            "since": iso(water_since) if water_since else None,
            "duration_seconds": _duration_seconds(water_since, now) if water_since else None,
        },
        "valve": {
            "position": position,
            "since": iso(switched) if switched else None,
            "moving": moving,
            "aeration_relay": _on_off(aeration_sw),
            "pumping_relay": _on_off(pumping_sw),
            "aeration_device_id": cfg.aeration_valve_device_id,
            "pumping_device_id": cfg.pumping_valve_device_id,
        },
        "compressor": {
            "state": "running" if compressor_running else ("off" if compressor_sw == "off" else None),
            "running": compressor_running,
            "switch": _on_off(compressor_sw),
            "since": iso(compressor_since) if compressor_since else None,
            "run_seconds": run_seconds if compressor_running else 0,
            "long_run": long_run,
            "long_run_hours": cfg.long_run_hours,
        },
        "agitation": {
            "active": agitation_sw == "on",
            "switch": _on_off(agitation_sw),
            "since": iso(agitation_since) if agitation_since else None,
        },
        "warnings": {
            "valve_conflict": conflict,
            "compressor_long_run": long_run,
            "items": warnings,
        },
        "last_pump_down": pump_down,
        "timeline": build_timeline(events, cfg=cfg, now=now),
        "history_hours": cfg.history_hours,
        "rule_activity": activity,
        "rules_guide": [dict(item) for item in RULES_GUIDE],
        "rule_now": current_rule_narrative(
            {
                "water": {"level": water},
                "valve": {"position": position, "moving": moving},
                "compressor": {"running": compressor_running},
            },
            activity,
        ),
    }
    return payload


def events_from_reading(reading: SewageReading) -> list[SwitchEvent]:
    found: list[SwitchEvent] = []
    for snap in reading.devices.values():
        found.extend(snap.events)
        if snap.switch in {"on", "off"}:
            stamp = snap.since or reading.ts
            found.append(SwitchEvent(ts=stamp, device_id=snap.device_id, value=snap.switch))
    # Deduplicate identical rows.
    unique: dict[tuple, SwitchEvent] = {}
    for event in found:
        unique[(iso(event.ts), event.device_id, event.value)] = event
    return sorted(unique.values(), key=lambda event: (event.ts, event.device_id, event.value))


def merge_events(*groups: list[SwitchEvent]) -> list[SwitchEvent]:
    unique: dict[tuple, SwitchEvent] = {}
    for group in groups:
        for event in group:
            unique[(iso(event.ts), event.device_id, event.value)] = event
    return sorted(unique.values(), key=lambda event: (event.ts, event.device_id, event.value))


def unavailable_doc(*, now: datetime | None = None, sample_data: bool = False) -> dict:
    stamp = iso(now or utc_now())
    return {
        "schema": 1,
        "sample": sample_data,
        "available": False,
        "updated": stamp,
        "partial": False,
        "water": {"level": None, "switch": None, "since": None, "duration_seconds": None},
        "valve": {
            "position": "unknown",
            "since": None,
            "moving": False,
            "aeration_relay": None,
            "pumping_relay": None,
            "aeration_device_id": DEFAULT_AERATION_VALVE_ID,
            "pumping_device_id": DEFAULT_PUMPING_VALVE_ID,
        },
        "compressor": {
            "state": None,
            "running": False,
            "switch": None,
            "since": None,
            "run_seconds": 0,
            "long_run": False,
            "long_run_hours": DEFAULT_LONG_RUN_HOURS,
        },
        "agitation": {"active": False, "switch": None, "since": None},
        "warnings": {"valve_conflict": False, "compressor_long_run": False, "items": []},
        "last_pump_down": None,
        "timeline": [],
        "history_hours": DEFAULT_HISTORY_HOURS,
        "rule_activity": [],
        "rules_guide": [],
        "rule_now": None,
    }


def sample_doc(*, now: datetime | None = None, position: str = "pumping") -> dict:
    """Realistic preview JSON so the Sewage tab renders before the Mac has polled."""
    now = now or datetime(2026, 12, 27, 9, 0, tzinfo=timezone.utc)
    pumping = position != "aeration"
    cfg = SewageConfig(enabled=True, timezone="Europe/Prague")
    events: list[SwitchEvent] = []

    def add(device_id: int, hours_ago: float, value: str) -> None:
        events.append(SwitchEvent(ts=now - timedelta(hours=hours_ago), device_id=device_id, value=value))

    # Two days of fill / pump-down / aeration cycles.
    cycles = [
        (45.5, 44.9, 44.7, 43.8),
        (37.2, 36.6, 36.4, 35.5),
        (28.8, 28.1, 27.9, 27.0),
        (20.4, 19.8, 19.6, 18.7),
        (12.1, 11.5, 11.3, 10.4),
        (5.6, 5.0, 4.8, 3.9),
    ]
    add(cfg.float_device_id, 47.0, "off")
    add(cfg.compressor_device_id, 46.8, "on")
    add(cfg.aeration_valve_device_id, 46.9, "on")
    add(cfg.aeration_valve_device_id, 46.9 - 15 / 3600, "off")
    add(cfg.agitation_device_id, 46.8, "on")
    for high, pump_on, low, aer_on in cycles:
        add(cfg.float_device_id, high, "on")
        add(cfg.agitation_device_id, high - 0.05, "off")
        add(cfg.pumping_valve_device_id, pump_on, "on")
        add(cfg.pumping_valve_device_id, pump_on - 15 / 3600, "off")
        add(cfg.float_device_id, low, "off")
        add(cfg.compressor_device_id, low - 0.05, "off")
        add(cfg.aeration_valve_device_id, aer_on, "on")
        add(cfg.aeration_valve_device_id, aer_on - 15 / 3600, "off")
        add(cfg.agitation_device_id, aer_on - 0.05, "on")
        add(cfg.compressor_device_id, aer_on - 0.08, "on")
    # Current state.
    if pumping:
        add(cfg.float_device_id, 22 / 3600, "on")
        add(cfg.agitation_device_id, 12 / 3600, "off")
        add(cfg.pumping_valve_device_id, 11 / 3600, "on")
        add(cfg.pumping_valve_device_id, 11 / 3600 - 15 / 3600, "off")
        water_switch, aeration_relay, pumping_relay = "on", "off", "off"
        agitation = "off"
        water_since = now - timedelta(seconds=22)
        valve_since = now - timedelta(seconds=11)
        agitation_since = now - timedelta(seconds=12)
    else:
        add(cfg.float_device_id, 28 / 3600, "off")
        add(cfg.aeration_valve_device_id, 18 / 3600, "on")
        add(cfg.aeration_valve_device_id, 18 / 3600 - 15 / 3600, "off")
        add(cfg.agitation_device_id, 16 / 3600, "on")
        water_switch, aeration_relay, pumping_relay = "off", "off", "off"
        agitation = "on"
        water_since = now - timedelta(seconds=28)
        valve_since = now - timedelta(seconds=18)
        agitation_since = now - timedelta(seconds=16)

    # Last aeration cycle left the compressor running; keep that start time.
    compressor_since = now - timedelta(hours=3.9 - 0.08)
    reading = SewageReading(
        ts=now,
        devices={
            cfg.float_device_id: DeviceSnapshot(cfg.float_device_id, water_switch, water_since, ok=True),
            cfg.compressor_device_id: DeviceSnapshot(cfg.compressor_device_id, "on", compressor_since, ok=True),
            cfg.agitation_device_id: DeviceSnapshot(cfg.agitation_device_id, agitation, agitation_since, ok=True),
            cfg.aeration_valve_device_id: DeviceSnapshot(cfg.aeration_valve_device_id, aeration_relay, None, ok=True),
            cfg.pumping_valve_device_id: DeviceSnapshot(cfg.pumping_valve_device_id, pumping_relay, None, ok=True),
        },
    )
    merged = merge_events(events)
    from poller.sewage_rules import sample_rule_events

    doc = snapshot_from_reading(
        reading,
        merged,
        cfg,
        now=now,
        sample_data=True,
        rule_events=sample_rule_events(now=now, pumping=pumping),
    )
    return doc


class SewageSource:
    """Reads Hubitat on a worker thread beside the H66 poll. Failures stay empty."""

    def __init__(self, cfg: SewageConfig, getter: Getter | None = None) -> None:
        self.cfg = cfg
        self._getter = getter
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="h66-sewage-poll") if cfg.enabled else None
        self._future = None

    def begin(self) -> None:
        if self._pool is None:
            return
        if self._future is not None and not self._future.done():
            return
        getter = self._getter or make_getter(self.cfg)
        self._future = self._pool.submit(fetch_reading, self.cfg, getter)

    def collect(self) -> Optional[SewageReading]:
        future, self._future = self._future, None
        if future is None:
            if self.cfg.enabled:
                return fetch_reading(self.cfg, self._getter)
            return None
        try:
            wait = self.cfg.timeout_seconds * 2 + 2
            return future.result(timeout=wait)
        except Exception:  # noqa: BLE001
            return None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False)
