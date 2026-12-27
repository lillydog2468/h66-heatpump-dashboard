"""Write the compact JSON files the static site reads."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from poller.model import Event, Sample, iso, num
from poller.registers import (
    BINARY_FIELDS,
    COUNTER_IDS,
    DISPLAY_ORDER,
    SERIES_FIELDS,
    alarm_description,
    display_value,
    group_for,
    label_for,
)
from poller.runs import build_runs
from poller.sewage import unavailable_doc
from poller.store import Store

PUBLISHED_FILES = (
    "latest.json",
    "series-24h.json",
    "series-7d.json",
    "series-30d.json",
    "events.json",
    "alarms.json",
    "lifetime.json",
    "runs.json",
    "sewage.json",
)

_COUNTER_KEYS = tuple(COUNTER_IDS.keys())


def _dump(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def _reading_entry(idx: str, sample: Sample) -> dict | None:
    reg = sample.registers.get(idx)
    if reg is None or not reg.fitted:
        return None
    if group_for(idx) == "power" and (reg.value is None or float(reg.value) == 0):
        return None
    return {
        "id": idx,
        "label": label_for(idx, reg.name),
        "device_name": reg.name,
        "group": group_for(idx),
        "value": num(reg.value),
        "unit": reg.unit,
        "display": display_value(idx, reg),
    }


def _ordered_readings(sample: Sample) -> list[dict]:
    seen = set()
    entries = []
    for idx in DISPLAY_ORDER:
        entry = _reading_entry(idx, sample)
        if entry:
            entries.append(entry)
            seen.add(idx)
    for idx in sorted(sample.registers):
        if idx in seen:
            continue
        entry = _reading_entry(idx, sample)
        if entry:
            entries.append(entry)
    return entries


def _counters(sample: Sample) -> dict[str, int | float | None]:
    found: dict[str, int | float | None] = {}
    for key, idx in COUNTER_IDS.items():
        value = sample.raw(idx)
        found[key] = num(value) if value is not None else None
    return found


def _delta(sample: Sample):
    forward = sample.value("0004")
    back = sample.value("0003")
    if forward is None or back is None:
        return None
    return num(forward - back)


def build_latest(sample: Sample, *, sample_data: bool) -> dict:
    code = sample.status.alarm_code
    boost = sample.raw("7209")
    compressor = sample.raw("1A01") or 0
    valve = sample.raw("1A07")
    if valve is None:
        mode = None
    elif valve >= 0.5:
        mode = "hot_water"
    else:
        mode = "heating"
    power = sample.raw("CFAA")
    energy = sample.raw("5FAB")
    return {
        "schema": 1,
        "sample": sample_data,
        "updated": iso(sample.ts),
        "status": {
            "version": sample.status.version,
            "controller": sample.status.controller,
            "system_time": sample.status.system_time,
            "uptime": sample.status.uptime,
            "boot_count": sample.status.boot_count,
            "set_count": sample.status.set_count,
            "hd_online": sample.status.hd_online,
            "alarm_active": sample.status.alarm_active,
            "alarm_text": sample.status.alarm_text,
            "alarm_code": code,
            "alarm_description": alarm_description(code) if sample.status.alarm_active else None,
        },
        "compressor": "running" if compressor >= 0.5 else "idle",
        "mode": mode,
        "boost_minutes": num(boost) if boost is not None else 0,
        "heat_carrier_delta": _delta(sample),
        "power_configured": bool(power and power > 0) or bool(energy and energy > 0),
        "readings": _ordered_readings(sample),
        "counters": _counters(sample),
        # Live only: write_docs() leaves this out of the files that get published.
        "grid": sample.grid.as_dict() if sample.grid is not None else None,
    }


def _point(group: list[Sample], *, duty: bool) -> dict:
    last = group[-1]
    point: dict = {"t": iso(last.ts if not duty else group[len(group) // 2].ts)}
    # For duty buckets, stamp the bucket at its last sample so the line
    # reaches the newest reading. The middle sample is a less obvious choice
    # on a time axis. Use the last sample's time either way.
    point["t"] = iso(last.ts)

    def values(idx: str, *, fitted_only: bool) -> list[float]:
        found = []
        for sample in group:
            reg = sample.registers.get(idx)
            if reg is None or reg.value is None:
                continue
            if fitted_only and not reg.fitted:
                continue
            found.append(float(reg.value))
        return found

    for key, idx in SERIES_FIELDS.items():
        fitted_only = key not in BINARY_FIELDS and key not in {"power_w", "boost_min", "alarm"}
        # Alarm and boost and power are numeric even when "not a temperature".
        if key in BINARY_FIELDS or key in {"power_w", "boost_min"}:
            series = values(idx, fitted_only=False)
        else:
            series = values(idx, fitted_only=True)
        if not series:
            point[key] = None
            continue
        if duty and key in BINARY_FIELDS:
            point[key] = num(sum(series) / len(series))
        elif duty and key == "boost_min":
            point[key] = num(max(series))
        elif duty:
            point[key] = num(sum(series) / len(series))
        else:
            point[key] = num(series[-1])

    forward = [sample.value("0004") for sample in group]
    back = [sample.value("0003") for sample in group]
    deltas = [f - b for f, b in zip(forward, back) if f is not None and b is not None]
    point["hc_delta"] = num(sum(deltas) / len(deltas)) if deltas else None
    grid_w = [s.grid.watts for s in group if s.grid is not None]
    grid_a = [s.grid.amps for s in group if s.grid is not None]
    if grid_w and duty:
        point["grid_w"] = num(round(sum(grid_w) / len(grid_w)))
        point["grid_a"] = num(round(sum(grid_a) / len(grid_a), 1))
    elif grid_w:
        point["grid_w"] = num(round(grid_w[-1]))
        point["grid_a"] = num(round(grid_a[-1], 1))
    else:
        point["grid_w"] = None
        point["grid_a"] = None
    return point


LIVE_POINT_SECONDS = 60


def thin_samples(samples: list[Sample], *, min_seconds: int = LIVE_POINT_SECONDS) -> list[Sample]:
    """Keep about one sample a minute, but never lose an on/off change.

    With a 15 second poll the 24 hour graph would otherwise carry four times
    the points for no visible gain.
    """
    if len(samples) < 3:
        return list(samples)
    keys = [SERIES_FIELDS[name] for name in BINARY_FIELDS if name in SERIES_FIELDS]
    kept = [samples[0]]
    last_state = tuple(samples[0].raw(idx) for idx in keys)
    for sample in samples[1:-1]:
        state = tuple(sample.raw(idx) for idx in keys)
        if state != last_state or (sample.ts - kept[-1].ts).total_seconds() >= min_seconds:
            kept.append(sample)
            last_state = state
    kept.append(samples[-1])
    return kept


def _series_document(
    samples: list[Sample],
    *,
    start: datetime,
    end: datetime,
    bucket_seconds: int | None,
    window: str,
    updated: str,
    sample_data: bool,
) -> dict:
    chosen = [sample for sample in samples if start <= sample.ts <= end]
    duty = bucket_seconds is not None
    if bucket_seconds is None:
        groups = [[sample] for sample in thin_samples(chosen)]
    else:
        buckets: dict[int, list[Sample]] = defaultdict(list)
        for sample in chosen:
            buckets[int(sample.ts.timestamp()) // bucket_seconds].append(sample)
        groups = [buckets[key] for key in sorted(buckets)]
    points = [_point(group, duty=duty) for group in groups]
    power_values = [point.get("power_w") or 0 for point in points]
    gap = 15 * 60 if bucket_seconds is None else bucket_seconds * 3
    return {
        "schema": 1,
        "sample": sample_data,
        "updated": updated,
        "window": window,
        "from": iso(start),
        "to": iso(end),
        "binary": "duty" if duty else "sample",
        "break_gap_seconds": gap,
        "power_configured": any(value and float(value) > 0 for value in power_values),
        "points": points,
    }


def _compact_event(event: Event) -> dict:
    payload = event.payload
    keep = {
        "t": iso(event.ts),
        "kind": event.kind,
        "summary": payload.get("summary"),
    }
    for key in (
        "id",
        "label",
        "from",
        "to",
        "unit",
        "mode",
        "minutes",
        "duration_seconds",
        "code",
        "description",
        "start_seen",
    ):
        if key in payload and key != "id":
            keep[key] = payload[key]
    if event.kind == "setpoint_change":
        keep["id"] = payload.get("id")
    return keep


def build_events(events: list[Event], *, updated: str, sample_data: bool, now: datetime) -> dict:
    recent_from = now - timedelta(days=14)
    kept: list[Event] = []
    operational: list[Event] = []
    for event in events:
        if event.kind in {"setpoint_change", "boost_start", "boost_end"}:
            kept.append(event)
        elif event.ts >= recent_from:
            operational.append(event)
    operational = operational[-400:]
    merged = sorted(kept + operational, key=lambda item: (item.ts, item.id or 0))
    # De-duplicate events that were both "kept" and in the operational tail.
    seen = set()
    unique = []
    for event in merged:
        marker = (iso(event.ts), event.kind, json.dumps(event.payload.get("summary"), sort_keys=True), event.payload.get("id"))
        if marker in seen:
            continue
        seen.add(marker)
        unique.append(event)
    return {
        "schema": 1,
        "sample": sample_data,
        "updated": updated,
        "events": [_compact_event(event) for event in unique],
    }


def build_alarms(events: list[Event], *, updated: str, sample_data: bool) -> dict:
    incidents: list[dict] = []
    for event in events:
        if event.kind == "alarm_raised":
            payload = dict(event.payload)
            payload["t"] = iso(event.ts)
            payload["cleared_at"] = None
            payload["active"] = True
            incidents.append(payload)
        elif event.kind == "alarm_cleared":
            for incident in reversed(incidents):
                if incident.get("cleared_at") is None:
                    incident["cleared_at"] = iso(event.ts)
                    incident["active"] = False
                    break
    return {
        "schema": 1,
        "sample": sample_data,
        "updated": updated,
        "alarms": incidents,
    }


def _counter_row(sample: Sample) -> dict[str, float | None]:
    row: dict[str, float | None] = {}
    for key, idx in COUNTER_IDS.items():
        value = sample.raw(idx)
        row[key] = float(value) if value is not None else None
    return row


def _nonneg(current: float | None, previous: float | None) -> float | int | None:
    if current is None or previous is None:
        return None
    return num(max(0.0, current - previous))


def build_lifetime(
    samples: list[Sample],
    *,
    commissioned_year: int,
    timezone_name: str,
    updated: str,
    sample_data: bool,
    now: datetime,
) -> dict:
    zone = ZoneInfo(timezone_name)
    latest = samples[-1] if samples else None
    counters = _counters(latest) if latest else {key: None for key in _COUNTER_KEYS}
    years = max(1, now.astimezone(zone).year - int(commissioned_year))

    def total(keys: tuple[str, ...]) -> float | int | None:
        parts = [counters.get(key) for key in keys]
        if any(part is None for part in parts):
            return None
        return num(sum(float(part) for part in parts))  # type: ignore[arg-type]

    compressor_h = total(("compressor_heating_h", "compressor_hot_water_h"))
    aux_h = total(("aux_heating_h", "aux_hot_water_h"))
    heating_h = total(("compressor_heating_h", "aux_heating_h"))
    hot_water_h = total(("compressor_hot_water_h", "aux_hot_water_h"))

    def per_year(value):
        if value is None:
            return None
        return num(round(float(value) / years, 1))

    def split(part, whole):
        if part is None or not whole:
            return None
        return num(round(100.0 * float(part) / float(whole), 1))

    # Cumulative series, one point per six hours, last value in the bucket.
    buckets: dict[int, Sample] = {}
    for sample in samples:
        buckets[int(sample.ts.timestamp()) // (6 * 3600)] = sample
    series = []
    for key in sorted(buckets):
        sample = buckets[key]
        row = {"t": iso(sample.ts)}
        row.update({name: value for name, value in _counters(sample).items()})
        series.append(row)

    by_day: dict[str, list[Sample]] = defaultdict(list)
    for sample in samples:
        by_day[sample.ts.astimezone(zone).date().isoformat()].append(sample)
    daily = []
    previous_last: dict[str, float | None] | None = None
    for day in sorted(by_day):
        last = _counter_row(by_day[day][-1])
        first = _counter_row(by_day[day][0])
        entry: dict = {"date": day}
        if previous_last is None:
            entry["partial"] = True
            for name in _COUNTER_KEYS:
                entry[name] = _nonneg(last[name], first[name])
        else:
            entry["partial"] = False
            for name in _COUNTER_KEYS:
                entry[name] = _nonneg(last[name], previous_last[name])
        previous_last = last
        daily.append(entry)

    weekly_acc: dict[str, dict] = {}
    for entry in daily:
        day = datetime.fromisoformat(entry["date"])
        year, week, _weekday = day.isocalendar()
        week_key = f"{year}-W{week:02d}"
        bucket = weekly_acc.setdefault(
            week_key,
            {"week": week_key, **{name: 0 for name in _COUNTER_KEYS}},
        )
        for name in _COUNTER_KEYS:
            amount = entry.get(name)
            if amount:
                bucket[name] = num(float(bucket[name]) + float(amount))

    since = {name: None for name in _COUNTER_KEYS}
    since_from = None
    if samples:
        since_from = iso(samples[0].ts)
        first_row = _counter_row(samples[0])
        last_row = _counter_row(samples[-1])
        for name in _COUNTER_KEYS:
            since[name] = _nonneg(last_row[name], first_row[name])

    power = latest.raw("CFAA") if latest else None
    energy = latest.raw("5FAB") if latest else None
    return {
        "schema": 1,
        "sample": sample_data,
        "updated": updated,
        "commissioned_year": commissioned_year,
        "age_years": years,
        "age_label": f"approx., ~{years} years",
        "timezone": timezone_name,
        "counters": counters,
        "totals": {
            "compressor_h": compressor_h,
            "aux_h": aux_h,
            "heating_h": heating_h,
            "hot_water_h": hot_water_h,
        },
        "per_year": {
            "compressor_h": per_year(compressor_h),
            "aux_h": per_year(aux_h),
            "heating_h": per_year(heating_h),
            "hot_water_h": per_year(hot_water_h),
            "compressor_heating_h": per_year(counters.get("compressor_heating_h")),
            "compressor_hot_water_h": per_year(counters.get("compressor_hot_water_h")),
            "aux_heating_h": per_year(counters.get("aux_heating_h")),
            "aux_hot_water_h": per_year(counters.get("aux_hot_water_h")),
        },
        "splits": {
            "compressor_heating_pct": split(counters.get("compressor_heating_h"), compressor_h),
            "compressor_hot_water_pct": split(counters.get("compressor_hot_water_h"), compressor_h),
            "aux_heating_pct": split(counters.get("aux_heating_h"), aux_h),
            "aux_hot_water_pct": split(counters.get("aux_hot_water_h"), aux_h),
        },
        "power_w": num(power) if power else 0,
        "energy_kwh": num(energy) if energy else 0,
        "power_configured": bool(power and power > 0) or bool(energy and energy > 0),
        "since_start": {"from": since_from, "to": updated, **since},
        "series": series,
        "daily": daily[-90:],
        "weekly": [weekly_acc[key] for key in sorted(weekly_acc)[-26:]],
    }


def build_all(
    store: Store,
    *,
    commissioned_year: int,
    timezone_name: str,
    sample_data: bool,
    now: datetime | None = None,
) -> dict[str, dict]:
    """Every published document, built in memory. Empty if nothing is stored."""
    latest = store.latest()
    if latest is None:
        return {}
    end = now or latest.ts
    if end.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    updated = iso(latest.ts)
    # Pull a little extra so bucket edges are not short of samples.
    earliest = end - timedelta(days=32)
    samples = store.samples_between(earliest, end)
    if not samples:
        samples = [latest]

    docs: dict[str, dict] = {"latest.json": build_latest(latest, sample_data=sample_data)}
    windows = (
        ("series-24h.json", timedelta(hours=24), None, "24h"),
        ("series-7d.json", timedelta(days=7), 15 * 60, "7d"),
        ("series-30d.json", timedelta(days=30), 60 * 60, "30d"),
    )
    for name, span, bucket, label in windows:
        docs[name] = _series_document(
            samples,
            start=end - span,
            end=end,
            bucket_seconds=bucket,
            window=label,
            updated=updated,
            sample_data=sample_data,
        )
    events = store.events_between(None, end)
    docs["events.json"] = build_events(events, updated=updated, sample_data=sample_data, now=end)
    docs["alarms.json"] = build_alarms(events, updated=updated, sample_data=sample_data)
    # Lifetime uses the whole database, not only the last 32 days.
    docs["lifetime.json"] = build_lifetime(
        store.all_samples(),
        commissioned_year=commissioned_year,
        timezone_name=timezone_name,
        updated=updated,
        sample_data=sample_data,
        now=end,
    )
    docs["runs.json"] = build_runs_doc(store, latest, sample_data=sample_data, timezone_name=timezone_name)
    docs["sewage.json"] = build_sewage_doc(store, sample_data=sample_data, now=end)
    return docs


def build_sewage_doc(store: Store, *, sample_data: bool, now: datetime) -> dict:
    snapshot = store.get_sewage_snapshot()
    if snapshot:
        payload = dict(snapshot)
        payload["sample"] = sample_data
        return payload
    return unavailable_doc(now=now, sample_data=sample_data)


def build_runs_doc(store: Store, latest: Sample, *, sample_data: bool, timezone_name: str) -> dict:
    return build_runs(
        store.runs_since(latest.ts - timedelta(days=8)),
        latest,
        sample_data=sample_data,
        timezone_name=timezone_name,
        counters=_counters(latest),
    )


def export_all(
    store: Store,
    dest: Path,
    *,
    commissioned_year: int,
    timezone_name: str,
    sample_data: bool,
    now: datetime | None = None,
) -> None:
    docs = build_all(
        store,
        commissioned_year=commissioned_year,
        timezone_name=timezone_name,
        sample_data=sample_data,
        now=now,
    )
    write_docs(docs, dest)


_LIVE_ONLY_POINT_KEYS = ("grid_w", "grid_a")


def public_doc(payload: dict) -> dict:
    """Copy of a document without the grid draw, which is for the local dashboard only.

    The files in docs/data are committed and pushed, so the household's
    electricity use stays out of them.
    """
    clean = {key: value for key, value in payload.items() if key != "grid"}
    if isinstance(clean.get("points"), list):
        clean["points"] = [
            {k: v for k, v in point.items() if k not in _LIVE_ONLY_POINT_KEYS} for point in clean["points"]
        ]
    return clean


def write_docs(docs: dict[str, dict], dest: Path) -> None:
    for name, payload in docs.items():
        # Household electricity for the dedicated tab is published as its own
        # file. Heat pump documents still go through public_doc(), which strips
        # the live Smappee grid draw.
        if name == "electricity.json":
            _dump(dest / name, payload)
        else:
            _dump(dest / name, public_doc(payload))
