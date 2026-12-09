"""Compare two samples and describe what changed.

Alarm events carry the full register snapshot and the few samples before
the trip. Other events carry a short summary. Nothing here writes to the pump.
"""

from __future__ import annotations

from poller.model import Event, Sample, iso, num
from poller.registers import (
    SETPOINT_IDS,
    alarm_description,
    human_duration,
    label_for,
)

# A compressor run that ended longer ago than this is not blamed on a new alarm.
_RUN_GRACE_SECONDS = 15 * 60


def _on(sample: Sample, idx: str) -> bool:
    value = sample.raw(idx)
    return value is not None and value >= 0.5


def _changed(previous: float | None, current: float | None) -> bool:
    if previous is None and current is None:
        return False
    if previous is None or current is None:
        return True
    return abs(float(previous) - float(current)) > 0.049


def _context(sample: Sample) -> dict:
    def reading(idx: str):
        return num(sample.value(idx))

    forward = sample.value("0004")
    back = sample.value("0003")
    delta = None if forward is None or back is None else num(forward - back)
    return {
        "outdoor": reading("0007"),
        "hot_gas": reading("000B"),
        "brine_in": reading("0005"),
        "brine_out": reading("0006"),
        "hc_forward": reading("0004"),
        "hc_return": reading("0003"),
        "hc_delta": delta,
        "ww_top": reading("0009"),
        "rad_return": reading("0001"),
        "compressor": num(sample.raw("1A01")),
        "valve": num(sample.raw("1A07")),
    }


def snapshot(sample: Sample) -> dict:
    readings = []
    for idx in sorted(sample.registers):
        reg = sample.registers[idx]
        if not reg.fitted:
            continue
        readings.append(
            {
                "id": idx,
                "label": label_for(idx, reg.name),
                "device_name": reg.name,
                "value": num(reg.value),
                "unit": reg.unit,
            }
        )
    return {
        "t": iso(sample.ts),
        "alarm_active": sample.status.alarm_active,
        "alarm_text": sample.status.alarm_text,
        "alarm_code": sample.status.alarm_code,
        "readings": readings,
        "context": _context(sample),
    }


def compressor_run(history: list[Sample], current: Sample) -> dict:
    """How long the compressor had been on at, or just before, this sample."""
    series = list(history) + [current]
    end_i = None
    for index in range(len(series) - 1, -1, -1):
        if _on(series[index], "1A01"):
            end_i = index
            break
    if end_i is None:
        return {
            "compressor_run_seconds": None,
            "compressor_run_known": False,
            "compressor_note": "The compressor was off.",
        }
    gap = (current.ts - series[end_i].ts).total_seconds()
    if not _on(current, "1A01") and gap > _RUN_GRACE_SECONDS:
        return {
            "compressor_run_seconds": None,
            "compressor_run_known": False,
            "compressor_note": "The compressor was already off.",
        }
    start_i = end_i
    while start_i > 0 and _on(series[start_i - 1], "1A01"):
        start_i -= 1
    known = start_i > 0 and not _on(series[start_i - 1], "1A01")
    if end_i < len(series) - 1:
        stop_at = series[end_i + 1].ts
    else:
        stop_at = series[end_i].ts
    seconds = int(round((stop_at - series[start_i].ts).total_seconds()))
    return {
        "compressor_run_seconds": max(0, seconds),
        "compressor_run_known": known,
        "compressor_note": None if known else "The poller did not see the start of this run.",
    }


def _alarm_on(sample: Sample) -> bool:
    if sample.status.alarm_active:
        return True
    return _on(sample, "1A20")


def _alarm_code(sample: Sample) -> int | None:
    if sample.status.alarm_code is not None:
        return int(sample.status.alarm_code)
    code = sample.raw("BA91")
    if code is None:
        return None
    return int(round(code))


def _setpoint_event(idx: str, previous: float | None, current: float | None, ts_sample: Sample) -> Event:
    label = label_for(idx, ts_sample.registers[idx].name if idx in ts_sample.registers else None)
    unit = ts_sample.registers[idx].unit if idx in ts_sample.registers else ""
    summary = f"{label} changed from {num(previous)} to {num(current)}"
    if unit:
        summary = f"{summary} {unit}"
    return Event(
        ts=ts_sample.ts,
        kind="setpoint_change",
        payload={
            "id": idx,
            "label": label,
            "from": num(previous),
            "to": num(current),
            "unit": unit,
            "summary": summary,
        },
    )


def diff_events(
    previous: Sample | None,
    current: Sample,
    history: list[Sample],
    *,
    preceding: int,
    boost_started_at,
) -> tuple[list[Event], object]:
    """Return new events and the timestamp a boost started, if one is open.

    `history` is chronological and does not include `current`.
    The first sample establishes a baseline. The only event it can create is
    an alarm that is already active, because that trip has no earlier edge.
    """
    if previous is None:
        events: list[Event] = []
        # An alarm already showing on the first poll has no observed edge,
        # but the log should still record the readings from that moment.
        if _alarm_on(current):
            code = _alarm_code(current)
            description = alarm_description(code) or current.status.alarm_text or "Alarm"
            shot = snapshot(current)
            events.append(
                Event(
                    ts=current.ts,
                    kind="alarm_raised",
                    payload={
                        "code": code,
                        "description": description,
                        "text": current.status.alarm_text,
                        "summary": f"{description} already active when polling started",
                        "compressor_run_seconds": None,
                        "compressor_run_known": False,
                        "compressor_note": "Already alarming when polling started.",
                        "observed_on_start": True,
                        "readings": shot["readings"],
                        "context": shot["context"],
                        "preceding": [],
                    },
                )
            )
        return events, boost_started_at

    events = []

    was_running = _on(previous, "1A01")
    now_running = _on(current, "1A01")
    if not was_running and now_running:
        events.append(
            Event(
                ts=current.ts,
                kind="compressor_start",
                payload={"summary": "Compressor started", **_context(current)},
            )
        )
    elif was_running and not now_running:
        events.append(
            Event(
                ts=current.ts,
                kind="compressor_stop",
                payload={"summary": "Compressor stopped", **_context(current)},
            )
        )

    old_valve = previous.raw("1A07")
    new_valve = current.raw("1A07")
    if _changed(old_valve, new_valve) and new_valve is not None:
        hot_water = new_valve >= 0.5
        events.append(
            Event(
                ts=current.ts,
                kind="valve_change",
                payload={
                    "from": num(old_valve),
                    "to": num(new_valve),
                    "mode": "hot_water" if hot_water else "heating",
                    "summary": "Diverter valve moved to hot water"
                    if hot_water
                    else "Diverter valve moved to heating",
                    **_context(current),
                },
            )
        )

    if not _alarm_on(previous) and _alarm_on(current):
        code = _alarm_code(current)
        description = alarm_description(code) or current.status.alarm_text or "Alarm"
        run = compressor_run(history, current)
        shot = snapshot(current)
        events.append(
            Event(
                ts=current.ts,
                kind="alarm_raised",
                payload={
                    "code": code,
                    "description": description,
                    "text": current.status.alarm_text,
                    "summary": f"{description} tripped (code {code})"
                    if code is not None
                    else f"{description} tripped",
                    **run,
                    "readings": shot["readings"],
                    "context": shot["context"],
                    "preceding": [snapshot(item) for item in history[-preceding:]],
                },
            )
        )
    elif _alarm_on(previous) and not _alarm_on(current):
        code = _alarm_code(previous)
        description = alarm_description(code) or "Alarm"
        events.append(
            Event(
                ts=current.ts,
                kind="alarm_cleared",
                payload={
                    "code": code,
                    "description": description,
                    "summary": f"{description} cleared" if code is not None else "Alarm cleared",
                },
            )
        )

    old_boost = previous.raw("7209") or 0
    new_boost = current.raw("7209") or 0
    open_at = boost_started_at
    if old_boost <= 0 and new_boost > 0:
        open_at = current.ts
        minutes = int(round(new_boost))
        events.append(
            Event(
                ts=current.ts,
                kind="boost_start",
                payload={
                    "minutes": minutes,
                    "summary": f"Hot water boost started ({minutes} min)",
                },
            )
        )
        events.append(_setpoint_event("7209", old_boost, new_boost, current))
    elif old_boost > 0 and new_boost <= 0:
        duration = None
        if open_at is not None:
            duration = int(round((current.ts - open_at).total_seconds()))
        phrase = human_duration(duration) if duration is not None else None
        events.append(
            Event(
                ts=current.ts,
                kind="boost_end",
                payload={
                    "minutes": int(round(old_boost)) if old_boost else 0,
                    "requested_minutes": None,
                    "duration_seconds": duration,
                    "start_seen": open_at is not None,
                    "summary": f"Hot water boost ended after {phrase}"
                    if phrase
                    else "Hot water boost ended",
                },
            )
        )
        events.append(_setpoint_event("7209", old_boost, new_boost, current))
        open_at = None
    elif old_boost > 0 and new_boost > old_boost + 0.049:
        events.append(_setpoint_event("7209", old_boost, new_boost, current))

    for idx in SETPOINT_IDS:
        if idx == "7209":
            continue
        old = previous.raw(idx)
        new = current.raw(idx)
        if _changed(old, new):
            events.append(_setpoint_event(idx, old, new, current))

    return events, open_at
