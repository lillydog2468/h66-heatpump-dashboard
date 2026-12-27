"""Build preview JSON from a simulated month that ends on the captured page.

The H66 does not keep this history. The files only let the site render
before the poller has run. Live exports replace them and set sample to false.
"""

from __future__ import annotations

import json
import math
import random
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from poller.export import export_all
from poller.model import Register, Sample, Status
from poller.electricity import sample_doc as electricity_sample
from poller.sewage import sample_doc
from poller.store import Store

END = datetime(2026, 12, 9, 11, 15, 54, tzinfo=timezone.utc)
LONDON = ZoneInfo("Europe/London")
STEP = timedelta(minutes=10)

# The captured home page. Not-fitted sensors stay at -48.3.
CAPTURE = {
    "0001": ("Radiator Return", 28.7, "°C"),
    "0002": ("Radiator Forward", -48.3, "°C"),
    "0003": ("Heat carrier Return", 33.1, "°C"),
    "0004": ("Heat carrier Forwrd", 43.0, "°C"),
    "0005": ("Brine in/Evaporator", 9.7, "°C"),
    "0006": ("Brine out/Condenser", 9.1, "°C"),
    "0007": ("Outdoor", 1.7, "°C"),
    "0008": ("Indoor", -48.3, "°C"),
    "0009": ("Warm water 1 / Top", 43.0, "°C"),
    "000A": ("Warm water 2 / Mid", -48.3, "°C"),
    "000B": ("Hot gas", 11.5, "°C"),
    "3104": ("Add heat status", 0.0, "%"),
    "0107": ("Heating setpoint", 26.7, "°C"),
    "0111": ("Warm water setpoint", 43.9, "°C"),
    "0203": ("Room temp setpoint", 20.0, "°C"),
    "2204": ("Room sensor influence", 5.0, ""),
    "2205": ("Heat set 1, CurveL", 1.7, ""),
    "0207": ("Heat set 3, Parallel", 1.1, "°C"),
    "0208": ("Warm Water stop temp", 43.9, "°C"),
    "020B": ("Warm water Difference", 5.0, "°C"),
    "7209": ("Extra Warm Water", 0.0, "min"),
    "1215": ("Elect. heater switch", 0.0, ""),
    "B21B": ("Elect. heater Max powr", 1.0, ""),
    "1233": ("External control", 0.0, ""),
    "020A": ("Summer mode", 18.0, "°C"),
    "2210": ("Holiday mode", 0.0, ""),
    "12F2": ("Alarm reset", 1.0, ""),
    "1A01": ("Compressor", 0.0, ""),
    "1A02": ("Add heat step 1", 0.0, ""),
    "1A03": ("Add heat step 2", 0.0, ""),
    "1A04": ("Pump Cold circuit", 0.0, ""),
    "1A05": ("Pump Heat circuit", 1.0, ""),
    "1A06": ("Pump Radiator", 1.0, ""),
    "1A07": ("Switch valve 1", 1.0, ""),
    "1A20": ("Alarm", 1.0, ""),
    "BA91": ("Alarm Code", 15.0, ""),
    "6C55": ("Compr. cons. heating", 10035.0, "h"),
    "6C56": ("Compr. cons. hotwat", 13033.0, "h"),
    "6C58": ("Aux cons. heating", 1018.0, "h"),
    "6C59": ("Aux cons. hot water", 1432.0, "h"),
    "CFAA": ("Power consumption", 0.0, "W"),
    "5FAB": ("Accumulated consumption", 0.0, "kWh"),
}

FINAL_RUN = END - timedelta(minutes=90)
FINAL_TRIP = END - timedelta(minutes=30)
PRE_FINAL = FINAL_RUN - timedelta(minutes=20)
OLD_RUN_START = END - timedelta(days=8, hours=2)
OLD_ALARM_START = OLD_RUN_START + timedelta(minutes=50)
OLD_ALARM_END = OLD_ALARM_START + timedelta(minutes=40)
PRE_OLD = OLD_RUN_START - timedelta(minutes=20)
BOOST_AT = END - timedelta(hours=26)
BOOST_UNTIL = BOOST_AT + timedelta(minutes=50)
CURVE_AT = END - timedelta(days=4, hours=3)
STOP_AT = END - timedelta(days=9)
AUX_HEAT = (
    (END - timedelta(days=12, hours=4), END - timedelta(days=12, hours=1)),
    (END - timedelta(days=3, hours=6), END - timedelta(days=3, hours=3)),
)
AUX_HW = ((END - timedelta(days=6, hours=8), END - timedelta(days=6, hours=5)),)


def _in(windows, moment) -> bool:
    return any(start <= moment < end for start, end in windows)


def _ease(current: float, target: float, rate: float) -> float:
    return current + (target - current) * rate


def _reg(idx: str, value: float) -> Register:
    name, _capture, unit = CAPTURE[idx]
    fitted = not (unit == "°C" and value <= -45)
    return Register(idx, name, value, unit, fitted)


def _times() -> list[datetime]:
    found = []
    moment = END - timedelta(days=30)
    while moment < END:
        found.append(moment)
        moment += STEP
    found.append(END)
    return found


def simulate() -> list[Sample]:
    rng = random.Random(600)
    hot_gas = 22.0
    hc_f = 34.0
    hc_r = 31.0
    brine_in = 9.2
    brine_out = 8.6
    ww = 44.0
    rad = 29.0
    compressor = 0
    valve = 0
    run_left = 0
    off_left = 30
    last_code = 0.0
    samples: list[Sample] = []

    for moment in _times():
        local = moment.astimezone(LONDON)
        hour = local.hour + local.minute / 60
        outdoor = 3.2 + 2.4 * math.sin((hour - 15) / 24 * 2 * math.pi)
        outdoor += rng.uniform(-0.3, 0.3)
        outdoor = max(-1.5, min(8.5, outdoor))
        alarm = 0
        boost = 0.0
        add1 = 1.0 if _in(AUX_HEAT, moment) or _in(AUX_HW, moment) else 0.0
        scripted = False

        if moment >= FINAL_TRIP:
            scripted = True
            compressor = 0
            valve = 1
            alarm = 1
            last_code = 15
            frac = (moment - FINAL_TRIP) / (END - FINAL_TRIP)
            frac = min(1.0, max(0.0, frac))
            hot_gas = 112 + (11.5 - 112) * frac
            hc_f = 58 + (43.0 - 58) * frac
            hc_r = 36 + (33.1 - 36) * frac
            brine_in = 8.2 + (9.7 - 8.2) * frac
            brine_out = 3.6 + (9.1 - 3.6) * frac
            ww = 46.5 + (43.0 - 46.5) * frac
            rad = 29.4 + (28.7 - 29.4) * frac
            outdoor = 1.7
        elif moment >= FINAL_RUN:
            scripted = True
            compressor = 1
            valve = 1
            alarm = 0
            hot_gas = _ease(hot_gas, 112, 0.55)
            hc_f = _ease(hc_f, 58, 0.45)
            hc_r = _ease(hc_r, 36, 0.45)
            brine_in = _ease(brine_in, 8.2, 0.4)
            brine_out = _ease(brine_out, 3.6, 0.45)
            ww = _ease(ww, 46.5, 0.35)
            rad = _ease(rad, 29.2, 0.2)
            outdoor = _ease(outdoor, 1.7, 0.5)
        elif PRE_FINAL <= moment < FINAL_RUN:
            scripted = True
            compressor = 0
            valve = 1
            alarm = 0
        elif BOOST_AT <= moment < BOOST_UNTIL:
            scripted = True
            compressor = 1
            valve = 1
            alarm = 0
            elapsed = (moment - BOOST_AT).total_seconds() / 60
            boost = max(0.0, 50 - elapsed)
        elif OLD_ALARM_START <= moment < OLD_ALARM_END:
            scripted = True
            compressor = 0
            valve = 0
            alarm = 1
            last_code = 15
            hot_gas = _ease(hot_gas, 40, 0.35)
            hc_f = _ease(hc_f, 48, 0.2)
        elif OLD_RUN_START <= moment < OLD_ALARM_START:
            scripted = True
            compressor = 1
            valve = 0
            alarm = 0
            hot_gas = _ease(hot_gas, 118, 0.5)
            hc_f = _ease(hc_f, 62, 0.45)
            hc_r = _ease(hc_r, 35, 0.4)
            brine_out = _ease(brine_out, 3.2, 0.4)
        elif PRE_OLD <= moment < OLD_RUN_START:
            scripted = True
            compressor = 0
            valve = 0
            alarm = 0

        if alarm:
            last_code = 15
        elif moment >= OLD_ALARM_START:
            last_code = 15

        if not scripted:
            if ww < 38.9:
                valve = 1
            elif valve == 1 and ww >= 45.0:
                valve = 0
                compressor = 0
                off_left = 40
            if valve == 1 and ww < 45.0 and not alarm:
                compressor = 1
            elif valve == 0 and not alarm:
                if compressor:
                    run_left -= 10
                    if run_left <= 0:
                        compressor = 0
                        off_left = int(max(20, min(70, 25 + outdoor * 4)))
                else:
                    off_left -= 10
                    if off_left <= 0:
                        compressor = 1
                        run_left = int(max(30, min(100, 40 + (8 - outdoor) * 5)))

        if not (moment >= FINAL_TRIP or OLD_RUN_START <= moment < OLD_ALARM_END):
            if compressor and valve == 0:
                hot_gas = _ease(hot_gas, 82 + rng.uniform(-1, 1), 0.3)
                hc_f = _ease(hc_f, 37 + max(0, 7 - outdoor) * 0.7, 0.22)
                brine_in = _ease(brine_in, 8.1, 0.25)
                brine_out = _ease(brine_out, brine_in - 4.3, 0.3)
                rad = _ease(rad, 28.2 + max(0, 5 - outdoor) * 0.2, 0.15)
                ww -= 0.12
            elif compressor and valve == 1:
                hot_gas = _ease(hot_gas, 96, 0.35)
                hc_f = _ease(hc_f, 51, 0.28)
                brine_in = _ease(brine_in, 7.8, 0.25)
                brine_out = _ease(brine_out, brine_in - 4.6, 0.3)
                ww += 0.75
            else:
                hot_gas = _ease(hot_gas, 15 + outdoor * 0.3, 0.35)
                hc_f = _ease(hc_f, 32.5, 0.12)
                brine_in = _ease(brine_in, 9.5, 0.18)
                brine_out = _ease(brine_out, brine_in - 0.5, 0.2)
                rad = _ease(rad, 27.6, 0.06)
                ww -= 0.1
            if compressor:
                gap = 8.0 if valve == 0 else 9.5
                hc_r = _ease(hc_r, hc_f - gap, 0.3)
            else:
                hc_r = _ease(hc_r, hc_f - 2.0, 0.18)

        ww = max(30.0, min(52.0, ww))
        values = {
            "0001": round(rad + rng.uniform(-0.05, 0.05), 2),
            "0002": -48.3,
            "0003": round(hc_r, 2),
            "0004": round(hc_f, 2),
            "0005": round(brine_in, 2),
            "0006": round(brine_out, 2),
            "0007": round(outdoor, 2),
            "0008": -48.3,
            "0009": round(ww, 2),
            "000A": -48.3,
            "000B": round(hot_gas, 2),
            "3104": 100.0 if add1 else 0.0,
            "0107": round(26 + max(0, 8 - outdoor) * 0.35, 2),
            "0111": 43.9,
            "0203": 20.0,
            "2204": 5.0,
            "2205": 1.6 if moment < CURVE_AT else 1.7,
            "0207": 1.1,
            "0208": 45.0 if moment < STOP_AT else 43.9,
            "020B": 5.0,
            "7209": boost,
            "1215": 0.0,
            "B21B": 1.0,
            "1233": 0.0,
            "020A": 18.0,
            "2210": 0.0,
            "12F2": 1.0,
            "1A01": float(compressor),
            "1A02": add1,
            "1A03": 0.0,
            "1A04": float(compressor),
            "1A05": 1.0,
            "1A06": 1.0,
            "1A07": float(valve),
            "1A20": float(alarm),
            "BA91": last_code,
            "6C55": 0.0,
            "6C56": 0.0,
            "6C58": 0.0,
            "6C59": 0.0,
            "CFAA": 0.0,
            "5FAB": 0.0,
        }
        registers = {idx: _reg(idx, value) for idx, value in values.items()}
        status = Status(
            version="360801",
            controller="Rego 600",
            system_time=local.strftime("%H:%M:%S"),
            uptime="3d, 4h, 0m",
            boot_count=2,
            set_count=2,
            hd_online="down",
            alarm_active=bool(alarm),
            alarm_text="High pressure switch (HP) (15)" if alarm else None,
            alarm_code=15 if alarm else None,
        )
        samples.append(Sample(ts=moment, status=status, registers=registers))

    _apply_counters(samples)
    _force_capture(samples[-1])
    return samples


def _apply_counters(samples: list[Sample]) -> None:
    """Hour counters finish on the captured totals and rise while each output is on."""
    specs = (
        ("6C55", 10035, lambda s: s.raw("1A01") >= 0.5 and s.raw("1A07") < 0.5 and s.raw("1A20") < 0.5),
        ("6C56", 13033, lambda s: s.raw("1A01") >= 0.5 and s.raw("1A07") >= 0.5 and s.raw("1A20") < 0.5),
        ("6C58", 1018, lambda s: s.raw("1A02") >= 0.5 and s.raw("1A07") < 0.5),
        ("6C59", 1432, lambda s: s.raw("1A02") >= 0.5 and s.raw("1A07") >= 0.5),
    )
    for idx, target, active in specs:
        total = sum(STEP.total_seconds() / 3600 for sample in samples if active(sample))
        acc = 0.0
        for sample in samples:
            if active(sample):
                acc += STEP.total_seconds() / 3600
            shown = int(round(target - total + acc))
            sample.registers[idx] = _reg(idx, float(shown))
        samples[-1].registers[idx] = _reg(idx, float(target))


def _force_capture(sample: Sample) -> None:
    for idx, (name, value, unit) in CAPTURE.items():
        if idx in {"6C55", "6C56", "6C58", "6C59"}:
            continue
        fitted = not (unit == "°C" and value <= -45)
        sample.registers[idx] = Register(idx, name, value, unit, fitted)
    sample.status.version = "360801"
    sample.status.controller = "Rego 600"
    sample.status.system_time = "11:15:54"
    sample.status.uptime = "0d, 0h, 14m"
    sample.status.boot_count = 2
    sample.status.set_count = 2
    sample.status.hd_online = "down"
    sample.status.alarm_active = True
    sample.status.alarm_text = "High pressure switch (HP) (15)"
    sample.status.alarm_code = 15


def main() -> None:
    samples = simulate()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "h66.db")
        store.import_history(samples, preceding=5)
        dest = ROOT / "docs" / "data"
        export_all(
            store,
            dest,
            commissioned_year=2004,
            timezone_name="Europe/London",
            sample_data=True,
            now=END,
        )
        store.close()
    sewage = sample_doc(now=END, position="pumping")
    (dest / "sewage.json").write_text(json.dumps(sewage, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    electricity = electricity_sample(now=END)
    (dest / "electricity.json").write_text(json.dumps(electricity, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    latest = json.loads((dest / "latest.json").read_text(encoding="utf-8"))
    by_id = {row["id"]: row["value"] for row in latest["readings"]}
    assert by_id["0001"] == 28.7, by_id["0001"]
    assert by_id["0004"] == 43.0
    assert by_id["000B"] == 11.5
    assert "0002" not in by_id
    assert latest["status"]["alarm_code"] == 15
    assert latest["counters"]["compressor_heating_h"] == 10035
    alarms = json.loads((dest / "alarms.json").read_text(encoding="utf-8"))
    assert any(item["code"] == 15 and item["active"] for item in alarms["alarms"])
    assert any(item["code"] == 15 and not item["active"] for item in alarms["alarms"])
    events = json.loads((dest / "events.json").read_text(encoding="utf-8"))
    kinds = {item["kind"] for item in events["events"]}
    assert "boost_start" in kinds and "boost_end" in kinds
    assert "setpoint_change" in kinds
    for name in (
        "latest.json",
        "series-24h.json",
        "series-7d.json",
        "series-30d.json",
        "events.json",
        "alarms.json",
        "lifetime.json",
        "sewage.json",
        "electricity.json",
    ):
        path = dest / name
        text = path.read_text(encoding="utf-8")
        assert "192.0.2" not in text
        assert "10.23" not in text
        print(f"{name:16} {path.stat().st_size:8d} bytes")
    print(f"samples {len(samples)}  alarms {len(alarms['alarms'])}  events {len(events['events'])}")


if __name__ == "__main__":
    main()
