"""Compressor and immersion (add-heat) run intervals, from the stored samples.

A run starts at the first sample that shows the unit on, and ends at the first
sample that shows it off. With a 15 second poll the times are good to about 15
seconds. If the poller goes quiet for longer than ``max_gap_seconds`` while a
run is open, the run is closed at the last sample that showed it on and marked
as estimated. Nothing here touches the pump, and nothing here estimates energy.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from poller.model import Sample, iso, num

COMPRESSOR = "compressor"
IMMERSION = "immersion"
UNITS = (COMPRESSOR, IMMERSION)
DEFAULT_MAX_GAP_SECONDS = 300


def _on(sample: Sample, idx: str) -> bool:
    value = sample.raw(idx)
    return value is not None and value >= 0.5


def unit_state(sample: Sample) -> dict:
    """What each unit is doing in one sample."""
    step1 = _on(sample, "1A02")
    step2 = _on(sample, "1A03")
    add_pct = sample.raw("3104")
    add_on = step1 or step2 or bool(add_pct is not None and add_pct > 0)
    valve = sample.raw("1A07")
    return {
        COMPRESSOR: _on(sample, "1A01"),
        IMMERSION: add_on,
        "step1": step1,
        "step2": step2,
        "hot_water": bool(valve is not None and valve >= 0.5),
        "valve_known": valve is not None,
    }


@dataclass
class Run:
    unit: str
    start: datetime
    stop: datetime | None = None
    last_on: datetime | None = None
    start_seen: bool = True
    stop_estimated: bool = False
    heating_s: float = 0.0
    hot_water_s: float = 0.0
    step1_s: float = 0.0
    step2_s: float = 0.0
    other_s: float = 0.0
    id: int | None = None

    @property
    def running(self) -> bool:
        return self.stop is None

    def detail(self) -> str:
        if self.unit == COMPRESSOR:
            heat = self.heating_s > 0
            water = self.hot_water_s > 0
            if heat and water:
                return "mixed"
            if water:
                return "hot water"
            if heat:
                return "heating"
            return "unknown"
        one = self.step1_s > 0
        two = self.step2_s > 0
        if one and two:
            return "steps 1 + 2"
        if two:
            return "step 2"
        if one:
            return "step 1"
        return "add heat (step not reported)"

    def as_dict(self) -> dict:
        return {
            "start": iso(self.start),
            "stop": iso(self.stop) if self.stop else None,
            "last_on": iso(self.last_on) if self.last_on else None,
            "start_seen": self.start_seen,
            "stop_estimated": self.stop_estimated,
            "heating_s": round(self.heating_s),
            "hot_water_s": round(self.hot_water_s),
            "step1_s": round(self.step1_s),
            "step2_s": round(self.step2_s),
            "other_s": round(self.other_s),
        }

    @classmethod
    def from_row(cls, row_id: int, unit: str, start: datetime, stop: datetime | None, body: dict):
        from poller.model import parse_iso

        last_on = body.get("last_on")
        return cls(
            id=row_id,
            unit=unit,
            start=start,
            stop=stop,
            last_on=parse_iso(last_on) if last_on else None,
            start_seen=bool(body.get("start_seen", True)),
            stop_estimated=bool(body.get("stop_estimated", False)),
            heating_s=float(body.get("heating_s", 0)),
            hot_water_s=float(body.get("hot_water_s", 0)),
            step1_s=float(body.get("step1_s", 0)),
            step2_s=float(body.get("step2_s", 0)),
            other_s=float(body.get("other_s", 0)),
        )


class RunTracker:
    """Folds samples, in time order, into runs. Pure, so it is easy to test."""

    def __init__(self, max_gap_seconds: int = DEFAULT_MAX_GAP_SECONDS) -> None:
        self.max_gap = timedelta(seconds=max_gap_seconds)
        self.open: dict[str, Run] = {}
        self.last_ts: datetime | None = None
        self.last_state: dict | None = None

    def restore(self, open_runs: list[Run], last_ts: datetime | None) -> None:
        self.open = {run.unit: run for run in open_runs}
        self.last_ts = last_ts

    def observe(self, sample: Sample) -> list[Run]:
        """Fold in one sample. Returns every run that changed (opened, grew, or closed)."""
        ts = sample.ts
        state = unit_state(sample)
        changed: list[Run] = []
        gap = self.last_ts is None or (ts - self.last_ts) > self.max_gap
        previous_ts = self.last_ts
        before = self.last_state or state
        for unit in UNITS:
            run = self.open.get(unit)
            on = state[unit]
            if run is not None and gap and previous_ts is not None:
                # Contact was lost with the run still open.
                run.stop = run.last_on or previous_ts
                run.stop_estimated = True
                changed.append(run)
                del self.open[unit]
                run = None
            if on:
                if run is None:
                    run = Run(unit=unit, start=ts, last_on=ts, start_seen=not gap)
                    self.open[unit] = run
                else:
                    dt = (ts - (previous_ts or ts)).total_seconds()
                    self._dwell(run, before, dt)
                run.last_on = ts
                changed.append(run)
            elif run is not None:
                dt = (ts - (previous_ts or ts)).total_seconds()
                self._dwell(run, before, dt)
                run.stop = ts
                changed.append(run)
                del self.open[unit]
        self.last_ts = ts
        self.last_state = state
        seen = set()
        unique = []
        for run in changed:
            if id(run) in seen:
                continue
            seen.add(id(run))
            unique.append(run)
        return unique

    @staticmethod
    def _dwell(run: Run, state: dict, dt: float) -> None:
        """Credit the time since the previous sample to the mode that sample showed."""
        if dt <= 0:
            return
        if run.unit == COMPRESSOR:
            if not state["valve_known"]:
                run.other_s += dt
            elif state["hot_water"]:
                run.hot_water_s += dt
            else:
                run.heating_s += dt
        else:
            if state["step1"]:
                run.step1_s += dt
            if state["step2"]:
                run.step2_s += dt
            if not state["step1"] and not state["step2"]:
                run.other_s += dt


def runs_from_samples(samples: list[Sample], max_gap_seconds: int = DEFAULT_MAX_GAP_SECONDS) -> list[Run]:
    """Rebuild every run from a list of samples in time order."""
    tracker = RunTracker(max_gap_seconds)
    done: dict[int, Run] = {}
    for sample in samples:
        for run in tracker.observe(sample):
            done[id(run)] = run
    return sorted(done.values(), key=lambda run: (run.start, run.unit))


# ---- JSON document -------------------------------------------------------

def _overlap_seconds(run: Run, start: datetime, end: datetime, as_of: datetime) -> float:
    stop = run.stop or as_of
    lo = max(run.start, start)
    hi = min(stop, end)
    return max(0.0, (hi - lo).total_seconds())


def _duration(run: Run, as_of: datetime) -> float:
    stop = run.stop or as_of
    return max(0.0, (stop - run.start).total_seconds())


def _hours(seconds: float) -> float | int:
    return num(round(seconds / 3600.0, 2))


def summarise_window(runs: list[Run], start: datetime, end: datetime) -> dict:
    comp = heat = water = imm = 0.0
    for run in runs:
        seconds = _overlap_seconds(run, start, end, end)
        if seconds <= 0:
            continue
        if run.unit == COMPRESSOR:
            comp += seconds
            whole = _duration(run, end)
            if whole > 0:
                share = min(1.0, seconds / whole)
                heat += run.heating_s * share
                water += run.hot_water_s * share
        else:
            imm += seconds
    return {
        "compressor_h": _hours(comp),
        "compressor_heating_h": _hours(heat),
        "compressor_hot_water_h": _hours(water),
        "immersion_h": _hours(imm),
        "combined_h": _hours(comp + imm),
    }


def _entry(run: Run, as_of: datetime) -> dict:
    seconds = _duration(run, as_of)
    return {
        "unit": run.unit,
        "detail": run.detail(),
        "start": iso(run.start),
        "stop": iso(run.stop) if run.stop else None,
        "running": run.running,
        "duration_seconds": int(round(seconds)),
        "start_seen": run.start_seen,
        "stop_estimated": run.stop_estimated,
    }


def build_runs(
    runs: list[Run],
    latest: Sample,
    *,
    sample_data: bool,
    timezone_name: str,
    counters: dict,
    limit: int = 50,
) -> dict:
    as_of = latest.ts
    state = unit_state(latest)
    open_runs = {run.unit: run for run in runs if run.running}

    def status(unit: str) -> dict:
        run = open_runs.get(unit)
        body = {
            "running": run is not None,
            "since": iso(run.start) if run else None,
            "detail": run.detail() if run else None,
            "since_seen": run.start_seen if run else None,
        }
        if unit == COMPRESSOR:
            body["valve"] = "hot water" if state["hot_water"] else ("heating" if state["valve_known"] else None)
        else:
            body["step1"] = state["step1"]
            body["step2"] = state["step2"]
        return body

    ordered = sorted(runs, key=lambda run: (run.start, run.unit), reverse=True)

    def lifetime_total(*keys: str):
        parts = [counters.get(key) for key in keys]
        if any(part is None for part in parts):
            return None
        return num(sum(float(part) for part in parts))

    return {
        "schema": 1,
        "sample": sample_data,
        "updated": iso(latest.ts),
        "timezone": timezone_name,
        "status": {COMPRESSOR: status(COMPRESSOR), IMMERSION: status(IMMERSION)},
        "summary": {
            "last_24h": summarise_window(runs, as_of - timedelta(hours=24), as_of),
            "last_7d": summarise_window(runs, as_of - timedelta(days=7), as_of),
        },
        "lifetime_h": {
            "compressor": lifetime_total("compressor_heating_h", "compressor_hot_water_h"),
            "immersion": lifetime_total("aux_heating_h", "aux_hot_water_h"),
            "source": "Rego run-hour counters",
        },
        "runs": [_entry(run, as_of) for run in ordered[:limit]],
        "notes": [
            "Start and stop times come from the poller, so they are good to about one poll interval.",
            "Run hours only. The pump's power and energy counters are not configured, so no energy is shown or estimated.",
        ],
    }
