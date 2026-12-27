"""Whole-house electricity from the Smappee logger CSVs.

The logger on the Mac writes CSV files. This module only reads them. It never
opens a CSV for writing, and it never talks to the Smappee or to Hubitat.

    smappee.csv        timestamp,L1,L2,L3,total          (watts)
    washing_plug.csv   timestamp,switch,power_w,energy_kwh
    heatpump.csv       timestamp,L1,L2,L3,total,...      (provisional)

Energy is the reading held until the next one. A house gap longer than 6 hours,
or a washing-machine gap longer than 5 minutes, is left out of the totals and
shown as a break in the series. The last reading is not stretched to now once
it is stale.
"""

from __future__ import annotations

import csv
import logging
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

from poller.model import iso, num, utc_now

log = logging.getLogger("h66poller.electricity")

PRAGUE = ZoneInfo("Europe/Prague")
DEFAULT_LOG_DIR = "/Users/keithdudman/smappee_log"
HOUSE_GAP_SECONDS = 6 * 3600
WASH_GAP_SECONDS = 5 * 60
STALE_SECONDS = 10 * 60
HEATPUMP_STALE_SECONDS = 15 * 60
NT_KC = 3.37
VT_KC = 4.14
SUPPLY_VOLTS = 232
DEFAULT_SUPPLY_AMPS = 25
DEFAULT_CHARGER_KW = 11
TESLA_WH_PER_KM = 160
TESLA_BATTERY_KWH = 75

# High tariff (VT) windows, minutes from local midnight. Everything else is NT.
VT_WINDOWS = (
    (7 * 60 + 15, 8 * 60 + 15),
    (12 * 60 + 35, 13 * 60 + 35),
    (19 * 60 + 15, 20 * 60 + 15),
    (22 * 60 + 35, 24 * 60),
)

SMAPPEE_NAME = "smappee.csv"
WASHING_NAME = "washing_plug.csv"
HEATPUMP_NAME = "heatpump.csv"


@dataclass
class ElectricityConfig:
    enabled: bool = False
    smappee_log_dir: str = DEFAULT_LOG_DIR
    publish_public: bool = True


@dataclass
class PowerSample:
    ts: datetime
    l1: Optional[float] = None
    l2: Optional[float] = None
    l3: Optional[float] = None
    total: Optional[float] = None


@dataclass
class WashSample:
    ts: datetime
    switch: Optional[str] = None
    power_w: Optional[float] = None
    energy_kwh: Optional[float] = None


@dataclass
class HouseLog:
    house: list[PowerSample] = field(default_factory=list)
    washing: list[WashSample] = field(default_factory=list)
    heatpump: list[PowerSample] = field(default_factory=list)
    house_ok: bool = False
    washing_ok: bool = False
    heatpump_ok: bool = False


def parse_config(data: Optional[dict]) -> ElectricityConfig:
    """Read the ``electricity`` block. Missing or disabled means off."""
    data = data or {}
    enabled = bool(data.get("enabled"))
    log_dir = str(data.get("smappee_log_dir") or DEFAULT_LOG_DIR).strip() or DEFAULT_LOG_DIR
    publish = data.get("publish_public")
    if publish is None:
        publish_public = True
    else:
        publish_public = bool(publish)
    return ElectricityConfig(enabled=enabled, smappee_log_dir=log_dir, publish_public=publish_public)


def parse_timestamp(text: str) -> Optional[datetime]:
    raw = (text or "").strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=PRAGUE)
    return stamp.astimezone(timezone.utc)


def _float(value) -> Optional[float]:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return number


def _read_rows(path: Path) -> list[dict[str, str]]:
    """Read a CSV without ever opening it for writing. Missing or empty is fine."""
    try:
        if not path.is_file():
            return []
        with path.open("r", encoding="utf-8", newline="") as handle:
            sample = handle.read(4096)
            handle.seek(0)
            if not sample.strip():
                return []
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return []
            rows = []
            for row in reader:
                if row is None:
                    continue
                cleaned = {(key or "").strip(): (value or "").strip() for key, value in row.items() if key}
                if any(cleaned.values()):
                    rows.append(cleaned)
            return rows
    except OSError as exc:
        log.warning("could not read %s: %s", path.name, exc)
        return []


def parse_smappee_rows(rows: Iterable[dict[str, str]]) -> list[PowerSample]:
    found: list[PowerSample] = []
    for row in rows:
        stamp = parse_timestamp(row.get("timestamp") or row.get("time") or "")
        if stamp is None:
            continue
        total = _float(row.get("total"))
        l1 = _float(row.get("L1") or row.get("l1"))
        l2 = _float(row.get("L2") or row.get("l2"))
        l3 = _float(row.get("L3") or row.get("l3"))
        if total is None and None not in (l1, l2, l3):
            total = (l1 or 0) + (l2 or 0) + (l3 or 0)
        if total is None and l1 is None and l2 is None and l3 is None:
            continue
        found.append(PowerSample(ts=stamp, l1=l1, l2=l2, l3=l3, total=total))
    found.sort(key=lambda item: item.ts)
    return _dedupe_power(found)


def parse_heatpump_rows(rows: Iterable[dict[str, str]]) -> list[PowerSample]:
    return parse_smappee_rows(rows)


def parse_washing_rows(rows: Iterable[dict[str, str]]) -> list[WashSample]:
    found: list[WashSample] = []
    for row in rows:
        stamp = parse_timestamp(row.get("timestamp") or row.get("time") or "")
        if stamp is None:
            continue
        switch = (row.get("switch") or "").strip().lower() or None
        if switch in {"1", "true", "on"}:
            switch = "on"
        elif switch in {"0", "false", "off"}:
            switch = "off"
        found.append(
            WashSample(
                ts=stamp,
                switch=switch,
                power_w=_float(row.get("power_w") or row.get("power")),
                energy_kwh=_float(row.get("energy_kwh") or row.get("energy")),
            )
        )
    found.sort(key=lambda item: item.ts)
    return _dedupe_wash(found)


def _dedupe_power(samples: list[PowerSample]) -> list[PowerSample]:
    if not samples:
        return []
    kept = [samples[0]]
    for sample in samples[1:]:
        if sample.ts == kept[-1].ts:
            kept[-1] = sample
        else:
            kept.append(sample)
    return kept


def _dedupe_wash(samples: list[WashSample]) -> list[WashSample]:
    if not samples:
        return []
    kept = [samples[0]]
    for sample in samples[1:]:
        if sample.ts == kept[-1].ts:
            kept[-1] = sample
        else:
            kept.append(sample)
    return kept


def load_logs(log_dir: str | Path) -> HouseLog:
    root = Path(log_dir).expanduser()
    house = parse_smappee_rows(_read_rows(root / SMAPPEE_NAME))
    washing = parse_washing_rows(_read_rows(root / WASHING_NAME))
    heatpump = parse_heatpump_rows(_read_rows(root / HEATPUMP_NAME))
    return HouseLog(
        house=house,
        washing=washing,
        heatpump=heatpump,
        house_ok=bool(house),
        washing_ok=bool(washing),
        heatpump_ok=bool(heatpump),
    )


def local_minutes(moment: datetime) -> float:
    local = moment.astimezone(PRAGUE)
    return local.hour * 60 + local.minute + local.second / 60 + local.microsecond / 60_000_000


def is_high_tariff(moment: datetime) -> bool:
    minutes = local_minutes(moment)
    return any(start <= minutes < end for start, end in VT_WINDOWS)


def tariff_code(moment: datetime) -> str:
    return "VT" if is_high_tariff(moment) else "NT"


def tariff_rate(moment: datetime) -> float:
    return VT_KC if is_high_tariff(moment) else NT_KC


def tariff_label(code: str) -> str:
    return "Expensive VT" if code == "VT" else "Cheap NT"


def _next_tariff_change(moment: datetime) -> datetime:
    local = moment.astimezone(PRAGUE)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    minutes = local_minutes(moment)
    edges = [0, 24 * 60]
    for start, end in VT_WINDOWS:
        edges.extend((start, end))
    later = [edge for edge in sorted(set(edges)) if edge > minutes + 1e-9]
    if not later:
        nxt = midnight + timedelta(days=1)
    else:
        nxt = midnight + timedelta(minutes=later[0])
    return nxt.astimezone(timezone.utc)


def hold_until(
    start: datetime,
    next_ts: Optional[datetime],
    *,
    now: datetime,
    max_gap: float,
    stale_seconds: float,
) -> Optional[datetime]:
    """End of the hold for a reading. None means the interval is a gap."""
    if next_ts is not None:
        gap = (next_ts - start).total_seconds()
        if gap <= 0:
            return None
        if gap > max_gap:
            return None
        return next_ts
    age = (now - start).total_seconds()
    if age <= 0:
        return None
    if age > stale_seconds:
        return None
    return now


def _split_interval(start: datetime, end: datetime) -> list[tuple[datetime, datetime, str]]:
    pieces = []
    cursor = start
    while cursor < end:
        change = _next_tariff_change(cursor)
        stop = min(end, change)
        if stop <= cursor:
            stop = min(end, cursor + timedelta(seconds=1))
        pieces.append((cursor, stop, tariff_code(cursor)))
        cursor = stop
    return pieces


def integrate_power(
    samples: list[PowerSample],
    *,
    now: datetime,
    max_gap: float = HOUSE_GAP_SECONDS,
    stale_seconds: float = STALE_SECONDS,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
) -> dict:
    """Hold each house reading until the next. Skip gaps longer than max_gap."""
    window_end = end or now
    totals = {
        "kwh": 0.0,
        "nt_kwh": 0.0,
        "vt_kwh": 0.0,
        "l1_kwh": 0.0,
        "l2_kwh": 0.0,
        "l3_kwh": 0.0,
        "cost_kc": 0.0,
        "nt_cost_kc": 0.0,
        "vt_cost_kc": 0.0,
        "seconds": 0.0,
    }
    if not samples:
        return totals
    for index, sample in enumerate(samples):
        nxt = samples[index + 1].ts if index + 1 < len(samples) else None
        hold_end = hold_until(sample.ts, nxt, now=now, max_gap=max_gap, stale_seconds=stale_seconds)
        if hold_end is None:
            continue
        piece_start = sample.ts if start is None else max(sample.ts, start)
        piece_end = hold_end if window_end is None else min(hold_end, window_end)
        if piece_end <= piece_start:
            continue
        for left, right, code in _split_interval(piece_start, piece_end):
            hours = (right - left).total_seconds() / 3600
            if hours <= 0:
                continue
            rate = VT_KC if code == "VT" else NT_KC
            total_w = sample.total if sample.total is not None else 0.0
            kwh = total_w * hours / 1000
            totals["kwh"] += kwh
            totals["seconds"] += hours * 3600
            totals["cost_kc"] += kwh * rate
            if code == "VT":
                totals["vt_kwh"] += kwh
                totals["vt_cost_kc"] += kwh * rate
            else:
                totals["nt_kwh"] += kwh
                totals["nt_cost_kc"] += kwh * rate
            if sample.l1 is not None:
                totals["l1_kwh"] += sample.l1 * hours / 1000
            if sample.l2 is not None:
                totals["l2_kwh"] += sample.l2 * hours / 1000
            if sample.l3 is not None:
                totals["l3_kwh"] += sample.l3 * hours / 1000
    return totals


def integrate_wash(
    samples: list[WashSample],
    *,
    now: datetime,
    max_gap: float = WASH_GAP_SECONDS,
    stale_seconds: float = WASH_GAP_SECONDS,
    start: Optional[datetime] = None,
    end: Optional[datetime] = None,
) -> dict:
    totals = {"kwh": 0.0, "nt_kwh": 0.0, "vt_kwh": 0.0, "cost_kc": 0.0, "nt_cost_kc": 0.0, "vt_cost_kc": 0.0}
    if not samples:
        return totals
    for index, sample in enumerate(samples):
        nxt = samples[index + 1].ts if index + 1 < len(samples) else None
        hold_end = hold_until(sample.ts, nxt, now=now, max_gap=max_gap, stale_seconds=stale_seconds)
        if hold_end is None or sample.power_w is None:
            continue
        piece_start = sample.ts if start is None else max(sample.ts, start)
        piece_end = hold_end if end is None else min(hold_end, end)
        if piece_end <= piece_start:
            continue
        for left, right, code in _split_interval(piece_start, piece_end):
            hours = (right - left).total_seconds() / 3600
            kwh = sample.power_w * hours / 1000
            rate = VT_KC if code == "VT" else NT_KC
            totals["kwh"] += kwh
            totals["cost_kc"] += kwh * rate
            if code == "VT":
                totals["vt_kwh"] += kwh
                totals["vt_cost_kc"] += kwh * rate
            else:
                totals["nt_kwh"] += kwh
                totals["nt_cost_kc"] += kwh * rate
    return totals


def _round_energy(value: float) -> float | int | None:
    return num(round(value, 3))


def _round_cost(value: float) -> float | int | None:
    return num(round(value, 2))


def _round_watts(value: Optional[float]) -> float | int | None:
    if value is None:
        return None
    return num(round(value, 1))


def prague_date(moment: datetime) -> date:
    return moment.astimezone(PRAGUE).date()


def day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime(day.year, day.month, day.day, tzinfo=PRAGUE)
    end = start + timedelta(days=1)
    return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def samples_on_day(samples: list[PowerSample], day: date) -> list[PowerSample]:
    start, end = day_bounds(day)
    # Include the last sample before midnight so the hold into the day is counted.
    before = [sample for sample in samples if sample.ts < start]
    during = [sample for sample in samples if start <= sample.ts < end]
    if before:
        return [before[-1], *during]
    return during


def wash_on_day(samples: list[WashSample], day: date) -> list[WashSample]:
    start, end = day_bounds(day)
    before = [sample for sample in samples if sample.ts < start]
    during = [sample for sample in samples if start <= sample.ts < end]
    if before:
        return [before[-1], *during]
    return during


def daily_peaks(samples: list[PowerSample], day: date) -> dict:
    start, end = day_bounds(day)
    peaks = {"peak_l1_w": None, "peak_l2_w": None, "peak_l3_w": None, "peak_total_w": None}
    for sample in samples:
        if not (start <= sample.ts < end):
            continue
        for key, value in (
            ("peak_l1_w", sample.l1),
            ("peak_l2_w", sample.l2),
            ("peak_l3_w", sample.l3),
            ("peak_total_w", sample.total),
        ):
            if value is None:
                continue
            current = peaks[key]
            if current is None or value > current:
                peaks[key] = value
    return {key: _round_watts(value) for key, value in peaks.items()}


def _asof_power(samples: list[PowerSample], moment: datetime, max_gap: float) -> Optional[PowerSample]:
    chosen = None
    for sample in samples:
        if sample.ts > moment:
            break
        chosen = sample
    if chosen is None:
        return None
    if (moment - chosen.ts).total_seconds() > max_gap:
        return None
    return chosen


def _asof_wash(samples: list[WashSample], moment: datetime, max_gap: float) -> Optional[WashSample]:
    chosen = None
    for sample in samples:
        if sample.ts > moment:
            break
        chosen = sample
    if chosen is None:
        return None
    if (moment - chosen.ts).total_seconds() > max_gap:
        return None
    return chosen


def downsample(
    house: list[PowerSample],
    heatpump: list[PowerSample],
    washing: list[WashSample],
    *,
    start: datetime,
    end: datetime,
    bucket_seconds: int,
    now: datetime,
) -> list[dict]:
    """Average each bucket. Empty buckets stay null so a logging gap is a break."""
    if bucket_seconds <= 0:
        raise ValueError("bucket_seconds must be positive")
    points = []
    cursor = start
    # Align to the bucket grid in UTC.
    epoch = int(cursor.timestamp())
    aligned = epoch - (epoch % bucket_seconds)
    cursor = datetime.fromtimestamp(aligned, tz=timezone.utc)
    house_gap_for_bucket = max(HOUSE_GAP_SECONDS, bucket_seconds * 2)
    wash_gap_for_bucket = max(WASH_GAP_SECONDS, bucket_seconds)
    hp_gap = HOUSE_GAP_SECONDS
    while cursor < end:
        bucket_end = cursor + timedelta(seconds=bucket_seconds)
        stamp = min(bucket_end, end)
        house_vals = [sample for sample in house if cursor <= sample.ts < bucket_end]
        wash_vals = [sample for sample in washing if cursor <= sample.ts < bucket_end]
        hp_vals = [sample for sample in heatpump if cursor <= sample.ts < bucket_end]
        point: dict = {"t": iso(stamp if stamp <= now else now)}
        if house_vals:
            point["l1"] = _avg([sample.l1 for sample in house_vals])
            point["l2"] = _avg([sample.l2 for sample in house_vals])
            point["l3"] = _avg([sample.l3 for sample in house_vals])
            point["total"] = _avg([sample.total for sample in house_vals])
        else:
            held = _asof_power(house, stamp, house_gap_for_bucket)
            # A hold is only used inside a live bucket that still has a recent
            # reading. A genuine gap stays empty.
            if held is not None and (stamp - held.ts).total_seconds() <= STALE_SECONDS and stamp >= now - timedelta(seconds=bucket_seconds):
                point["l1"] = _round_watts(held.l1)
                point["l2"] = _round_watts(held.l2)
                point["l3"] = _round_watts(held.l3)
                point["total"] = _round_watts(held.total)
            else:
                point["l1"] = point["l2"] = point["l3"] = point["total"] = None
        if hp_vals:
            point["hp"] = _avg([sample.total for sample in hp_vals])
        else:
            held_hp = _asof_power(heatpump, stamp, hp_gap)
            if (
                held_hp is not None
                and (stamp - held_hp.ts).total_seconds() <= HEATPUMP_STALE_SECONDS
                and stamp >= now - timedelta(seconds=bucket_seconds)
            ):
                point["hp"] = _round_watts(held_hp.total)
            else:
                point["hp"] = None
        if wash_vals:
            point["wash"] = _avg([sample.power_w for sample in wash_vals])
        else:
            held_wash = _asof_wash(washing, stamp, wash_gap_for_bucket)
            if (
                held_wash is not None
                and (stamp - held_wash.ts).total_seconds() <= WASH_GAP_SECONDS
                and stamp >= now - timedelta(seconds=bucket_seconds)
            ):
                point["wash"] = _round_watts(held_wash.power_w)
            else:
                point["wash"] = None
        if point["total"] is not None and point["hp"] is not None:
            point["rest"] = _round_watts(max(0.0, float(point["total"]) - float(point["hp"])))
        else:
            point["rest"] = None
        points.append(point)
        cursor = bucket_end
    return points


def _avg(values: list[Optional[float]]) -> float | int | None:
    found = [float(value) for value in values if value is not None]
    if not found:
        return None
    return _round_watts(sum(found) / len(found))


def _energy_payload(totals: dict) -> dict:
    return {
        "kwh": _round_energy(totals["kwh"]),
        "nt_kwh": _round_energy(totals["nt_kwh"]),
        "vt_kwh": _round_energy(totals["vt_kwh"]),
        "l1_kwh": _round_energy(totals.get("l1_kwh", 0.0)),
        "l2_kwh": _round_energy(totals.get("l2_kwh", 0.0)),
        "l3_kwh": _round_energy(totals.get("l3_kwh", 0.0)),
        "cost_kc": _round_cost(totals["cost_kc"]),
        "nt_cost_kc": _round_cost(totals["nt_cost_kc"]),
        "vt_cost_kc": _round_cost(totals["vt_cost_kc"]),
    }


def _latest_house(samples: list[PowerSample]) -> Optional[PowerSample]:
    return samples[-1] if samples else None


def _heatpump_now(samples: list[PowerSample], now: datetime) -> dict:
    latest = samples[-1] if samples else None
    if latest is None:
        return {"available": False, "stale": True, "total_w": None, "updated": None}
    age = (now - latest.ts).total_seconds()
    stale = age > HEATPUMP_STALE_SECONDS
    return {
        "available": not stale,
        "stale": stale,
        "total_w": None if stale else _round_watts(latest.total),
        "l1_w": None if stale else _round_watts(latest.l1),
        "l2_w": None if stale else _round_watts(latest.l2),
        "l3_w": None if stale else _round_watts(latest.l3),
        "updated": iso(latest.ts),
        "age_seconds": int(max(0, age)),
    }


def projected_daily_cost(today: dict, latest: Optional[PowerSample], now: datetime) -> float | int | None:
    local = now.astimezone(PRAGUE)
    midnight = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    remaining_h = max(0.0, (midnight - local).total_seconds() / 3600)
    so_far = float(today.get("cost_kc") or 0)
    if latest is None or latest.total is None:
        return _round_cost(so_far)
    extra = (latest.total / 1000) * remaining_h * tariff_rate(now)
    return _round_cost(so_far + extra)


def build_daily_rows(logs: HouseLog, *, now: datetime, days: int = 31) -> list[dict]:
    today = prague_date(now)
    rows = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        start, end = day_bounds(day)
        window_end = min(end, now)
        house_slice = samples_on_day(logs.house, day)
        totals = integrate_power(house_slice, now=now, start=start, end=window_end)
        peaks = daily_peaks(logs.house, day)
        if totals["seconds"] <= 0 and all(value is None for value in peaks.values()):
            continue
        row = {"date": day.isoformat(), **_energy_payload(totals), **peaks}
        if day == today:
            row["partial"] = True
        rows.append(row)
    return rows


def build_washing_days(logs: HouseLog, *, now: datetime, days: int = 7) -> list[dict]:
    today = prague_date(now)
    rows = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        start, end = day_bounds(day)
        totals = integrate_wash(wash_on_day(logs.washing, day), now=now, start=start, end=min(end, now))
        rows.append(
            {
                "date": day.isoformat(),
                "kwh": _round_energy(totals["kwh"]),
                "nt_kwh": _round_energy(totals["nt_kwh"]),
                "vt_kwh": _round_energy(totals["vt_kwh"]),
                "cost_kc": _round_cost(totals["cost_kc"]),
                "nt_cost_kc": _round_cost(totals["nt_cost_kc"]),
                "vt_cost_kc": _round_cost(totals["vt_cost_kc"]),
            }
        )
    return rows


def tariff_windows_payload() -> dict:
    nt = [
        {"start": "00:00", "end": "07:15"},
        {"start": "08:15", "end": "12:35"},
        {"start": "13:35", "end": "19:15"},
        {"start": "20:15", "end": "22:35"},
    ]
    vt = [
        {"start": "07:15", "end": "08:15"},
        {"start": "12:35", "end": "13:35"},
        {"start": "19:15", "end": "20:15"},
        {"start": "22:35", "end": "24:00"},
    ]
    return {
        "name": "ČEZ D56d",
        "timezone": "Europe/Prague",
        "nt_kc_per_kwh": NT_KC,
        "vt_kc_per_kwh": VT_KC,
        "nt_windows": nt,
        "vt_windows": vt,
    }


def unavailable_doc(*, now: datetime | None = None, sample_data: bool = False) -> dict:
    stamp = now or utc_now()
    code = tariff_code(stamp)
    return {
        "schema": 1,
        "sample": sample_data,
        "available": False,
        "updated": iso(stamp),
        "timezone": "Europe/Prague",
        "tariff": {**tariff_windows_payload(), "current": code, "current_label": tariff_label(code)},
        "now": None,
        "today": None,
        "series_48h": {"bucket_seconds": 300, "break_gap_seconds": HOUSE_GAP_SECONDS, "points": []},
        "series_7d": {"bucket_seconds": 900, "break_gap_seconds": HOUSE_GAP_SECONDS, "points": []},
        "series_30d": {"bucket_seconds": 3600, "break_gap_seconds": HOUSE_GAP_SECONDS, "points": []},
        "daily": [],
        "washing_7d": [],
        "supply": {
            "volts": SUPPLY_VOLTS,
            "default_amps": DEFAULT_SUPPLY_AMPS,
            "default_charger_kw": DEFAULT_CHARGER_KW,
            "tesla_wh_per_km": TESLA_WH_PER_KM,
            "tesla_battery_kwh": TESLA_BATTERY_KWH,
        },
    }


def build_doc(logs: HouseLog, *, now: datetime | None = None, sample_data: bool = False) -> dict:
    now = now or utc_now()
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if not logs.house:
        payload = unavailable_doc(now=now, sample_data=sample_data)
        payload["washing_7d"] = build_washing_days(logs, now=now) if logs.washing else []
        if logs.washing:
            latest_wash = logs.washing[-1]
            payload["available"] = True
            payload["now"] = {
                "t": iso(latest_wash.ts),
                "total_w": None,
                "l1_w": None,
                "l2_w": None,
                "l3_w": None,
                "stale": (now - latest_wash.ts).total_seconds() > STALE_SECONDS,
                "washing": {
                    "t": iso(latest_wash.ts),
                    "switch": latest_wash.switch,
                    "power_w": _round_watts(latest_wash.power_w),
                    "energy_kwh": num(latest_wash.energy_kwh) if latest_wash.energy_kwh is not None else None,
                },
            }
        return payload

    latest = logs.house[-1]
    age = (now - latest.ts).total_seconds()
    stale = age > STALE_SECONDS
    code = tariff_code(now)
    today = prague_date(now)
    today_start, today_end = day_bounds(today)
    today_totals = integrate_power(samples_on_day(logs.house, today), now=now, start=today_start, end=min(today_end, now))
    today_payload = _energy_payload(today_totals)
    today_payload["date"] = today.isoformat()
    today_payload["projected_cost_kc"] = projected_daily_cost(today_payload, latest if not stale else None, now)
    wash_latest = logs.washing[-1] if logs.washing else None
    hp = _heatpump_now(logs.heatpump, now)
    rest = None
    if latest.total is not None and hp.get("total_w") is not None:
        rest = _round_watts(max(0.0, float(latest.total) - float(hp["total_w"])))

    series_48h = downsample(
        logs.house,
        logs.heatpump,
        logs.washing,
        start=now - timedelta(hours=48),
        end=now,
        bucket_seconds=300,
        now=now,
    )
    series_7d = downsample(
        logs.house,
        logs.heatpump,
        logs.washing,
        start=now - timedelta(days=7),
        end=now,
        bucket_seconds=900,
        now=now,
    )
    series_30d = downsample(
        logs.house,
        logs.heatpump,
        logs.washing,
        start=now - timedelta(days=30),
        end=now,
        bucket_seconds=3600,
        now=now,
    )
    return {
        "schema": 1,
        "sample": sample_data,
        "available": True,
        "updated": iso(latest.ts),
        "timezone": "Europe/Prague",
        "tariff": {
            **tariff_windows_payload(),
            "current": code,
            "current_label": tariff_label(code),
            "rate_kc_per_kwh": tariff_rate(now),
        },
        "now": {
            "t": iso(latest.ts),
            "total_w": _round_watts(latest.total),
            "l1_w": _round_watts(latest.l1),
            "l2_w": _round_watts(latest.l2),
            "l3_w": _round_watts(latest.l3),
            "rest_w": rest,
            "stale": stale,
            "age_seconds": int(max(0, age)),
            "heatpump": hp,
            "washing": None
            if wash_latest is None
            else {
                "t": iso(wash_latest.ts),
                "switch": wash_latest.switch,
                "power_w": _round_watts(wash_latest.power_w),
                "energy_kwh": num(wash_latest.energy_kwh) if wash_latest.energy_kwh is not None else None,
                "stale": (now - wash_latest.ts).total_seconds() > STALE_SECONDS,
            },
        },
        "today": today_payload,
        "series_48h": {
            "bucket_seconds": 300,
            "break_gap_seconds": HOUSE_GAP_SECONDS,
            "from": iso(now - timedelta(hours=48)),
            "to": iso(now),
            "points": series_48h,
        },
        "series_7d": {
            "bucket_seconds": 900,
            "break_gap_seconds": HOUSE_GAP_SECONDS,
            "from": iso(now - timedelta(days=7)),
            "to": iso(now),
            "points": series_7d,
        },
        "series_30d": {
            "bucket_seconds": 3600,
            "break_gap_seconds": HOUSE_GAP_SECONDS,
            "from": iso(now - timedelta(days=30)),
            "to": iso(now),
            "points": series_30d,
        },
        "daily": build_daily_rows(logs, now=now, days=31),
        "washing_7d": build_washing_days(logs, now=now, days=7),
        "supply": {
            "volts": SUPPLY_VOLTS,
            "default_amps": DEFAULT_SUPPLY_AMPS,
            "default_charger_kw": DEFAULT_CHARGER_KW,
            "tesla_wh_per_km": TESLA_WH_PER_KM,
            "tesla_battery_kwh": TESLA_BATTERY_KWH,
        },
        "gaps": {
            "house_seconds": HOUSE_GAP_SECONDS,
            "washing_seconds": WASH_GAP_SECONDS,
            "stale_seconds": STALE_SECONDS,
        },
    }


def build_from_dir(log_dir: str | Path, *, now: datetime | None = None, sample_data: bool = False) -> dict:
    return build_doc(load_logs(log_dir), now=now, sample_data=sample_data)


def _house_power_at(moment: datetime) -> tuple[float, float, float, float]:
    local = moment.astimezone(PRAGUE)
    hour = local.hour + local.minute / 60
    base = 420 + 180 * math.sin((hour - 7) / 24 * 2 * math.pi)
    evening = 900 if 17 <= hour <= 21 else 0
    morning = 500 if 6.5 <= hour <= 8 else 0
    heat = 1800 if hour < 6 or hour > 22 else 700
    wash = 0.0
    l1 = base + evening * 0.45 + morning * 0.3 + heat * 0.55
    l2 = base * 0.7 + evening * 0.25 + heat * 0.30
    l3 = base * 0.8 + evening * 0.30 + morning * 0.4 + heat * 0.15 + wash
    # Mild day-to-day change so the daily bars are not identical.
    scale = 0.92 + 0.08 * math.sin(local.timetuple().tm_yday)
    l1, l2, l3 = l1 * scale, l2 * scale, l3 * scale
    return round(l1, 1), round(l2, 1), round(l3, 1), round(l1 + l2 + l3, 1)


def sample_logs(*, now: datetime, hours: int = 24 * 31) -> HouseLog:
    """Synthetic logger CSVs so the page can render before polling is enabled."""
    house: list[PowerSample] = []
    heatpump: list[PowerSample] = []
    washing: list[WashSample] = []
    start = now - timedelta(hours=hours)
    moment = start
    wash_energy = 12.4
    gap_start = now - timedelta(hours=30)
    gap_end = now - timedelta(hours=28)
    while moment <= now:
        if not (gap_start <= moment < gap_end):
            l1, l2, l3, total = _house_power_at(moment)
            house.append(PowerSample(ts=moment, l1=l1, l2=l2, l3=l3, total=total))
            hp_total = 1600 + 400 * math.sin(moment.timestamp() / 3600)
            heatpump.append(
                PowerSample(
                    ts=moment,
                    l1=round(hp_total * 0.5, 1),
                    l2=round(hp_total * 0.3, 1),
                    l3=round(hp_total * 0.2, 1),
                    total=round(hp_total, 1),
                )
            )
        local = moment.astimezone(PRAGUE)
        washing_on = local.hour == 10 and local.minute < 50 and local.weekday() in {1, 3, 5}
        power = 480.0 if washing_on and local.minute < 20 else (180.0 if washing_on else 1.4)
        if washing_on:
            wash_energy += power * (5 / 60) / 1000
        washing.append(
            WashSample(
                ts=moment,
                switch="on" if washing_on else "off",
                power_w=power,
                energy_kwh=round(wash_energy, 3),
            )
        )
        moment += timedelta(minutes=5)
    return HouseLog(
        house=house,
        washing=washing,
        heatpump=heatpump,
        house_ok=True,
        washing_ok=True,
        heatpump_ok=True,
    )


def sample_doc(*, now: datetime | None = None) -> dict:
    now = now or datetime(2026, 12, 27, 10, 45, tzinfo=timezone.utc)
    return build_doc(sample_logs(now=now), now=now, sample_data=True)


def write_sample_csvs(directory: Path, *, now: datetime) -> None:
    """Write fixture CSVs for tests. Never used against the owner's logger."""
    directory.mkdir(parents=True, exist_ok=True)
    logs = sample_logs(now=now, hours=72)
    with (directory / SMAPPEE_NAME).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "L1", "L2", "L3", "total"])
        for sample in logs.house:
            writer.writerow(
                [
                    sample.ts.astimezone(PRAGUE).isoformat(),
                    sample.l1,
                    sample.l2,
                    sample.l3,
                    sample.total,
                ]
            )
    with (directory / WASHING_NAME).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "switch", "power_w", "energy_kwh"])
        for sample in logs.washing:
            writer.writerow(
                [
                    sample.ts.astimezone(PRAGUE).isoformat(),
                    sample.switch,
                    sample.power_w,
                    sample.energy_kwh,
                ]
            )
    with (directory / HEATPUMP_NAME).open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["timestamp", "L1", "L2", "L3", "total"])
        for sample in logs.heatpump:
            writer.writerow(
                [
                    sample.ts.astimezone(PRAGUE).isoformat(),
                    sample.l1,
                    sample.l2,
                    sample.l3,
                    sample.total,
                ]
            )
