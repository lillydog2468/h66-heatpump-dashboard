"""Friendly names and alarm text for the Rego 600 registers the H66 publishes.

Meanings follow Husdata's C00 variable list for the Rego 600. Labels are
British English for the dashboard; device_name keeps the gateway's own wording.
"""

from __future__ import annotations

from poller.model import Register, num

# Codes from the Husdata C00 list. 9 and 10 are both worded "cold fluid in"
# in that list; the GT number distinguishes them.
ALARM_CODES: dict[int, str] = {
    1: "Sensor radiator return (GT1)",
    2: "Outdoor sensor (GT2)",
    3: "Sensor hot water (GT3)",
    4: "Mixing valve sensor (GT4)",
    5: "Room sensor (GT5)",
    6: "Sensor compressor (GT6)",
    7: "Sensor heat fluid out (GT8)",
    8: "Sensor heat fluid in (GT9)",
    9: "Sensor cold fluid in (GT10)",
    10: "Sensor cold fluid in (GT11)",
    11: "Compressor circuit switch",
    12: "Electrical cassette",
    13: "Pump circuit switch (MB2)",
    14: "Low pressure switch (LP)",
    15: "High pressure switch (HP)",
    16: "High return (GT9)",
    17: "Heat carrier out max (GT8)",
    18: "Brine in under limit (GT10)",
    19: "Brine out under limit (GT11)",
    20: "Compressor superheat (GT6)",
    21: "3-phase incorrect order",
    22: "Power failure",
    23: "Heat delta exceeded",
}

# id -> (label, group)
# group is temperature, operation, setting, hours, or power.
CATALOG: dict[str, tuple[str, str]] = {
    "0001": ("Radiator return", "temperature"),
    "0002": ("Radiator forward", "temperature"),
    "0003": ("Heat carrier return", "temperature"),
    "0004": ("Heat carrier forward", "temperature"),
    "0005": ("Brine in", "temperature"),
    "0006": ("Brine out", "temperature"),
    "0007": ("Outdoor", "temperature"),
    "0008": ("Indoor", "temperature"),
    "0009": ("Hot water, top", "temperature"),
    "000A": ("Hot water, middle", "temperature"),
    "000B": ("Hot gas", "temperature"),
    "3104": ("Additional heat", "operation"),
    "0107": ("Heating setpoint", "temperature"),
    "0111": ("Hot water setpoint", "temperature"),
    "0203": ("Room temperature setpoint", "setting"),
    "2204": ("Room sensor influence", "setting"),
    "2205": ("Heat curve", "setting"),
    "0207": ("Heat curve offset", "setting"),
    "0208": ("Hot water stop temperature", "setting"),
    "020B": ("Hot water difference", "setting"),
    "7209": ("Extra hot water", "setting"),
    "1215": ("Electric heater", "setting"),
    "B21B": ("Electric heater limit", "setting"),
    "1233": ("External control", "setting"),
    "020A": ("Summer mode", "setting"),
    "2210": ("Holiday mode", "setting"),
    "12F2": ("Alarm reset", "setting"),
    "1A01": ("Compressor", "operation"),
    "1A02": ("Additional heat, step 1", "operation"),
    "1A03": ("Additional heat, step 2", "operation"),
    "1A04": ("Ground-source pump", "operation"),
    "1A05": ("Heat-circuit pump", "operation"),
    "1A06": ("Radiator pump", "operation"),
    "1A07": ("Diverter valve", "operation"),
    "1A20": ("Alarm", "operation"),
    "BA91": ("Last alarm code", "operation"),
    "6C55": ("Compressor hours, heating", "hours"),
    "6C56": ("Compressor hours, hot water", "hours"),
    "6C58": ("Auxiliary hours, heating", "hours"),
    "6C59": ("Auxiliary hours, hot water", "hours"),
    "CFAA": ("Power", "power"),
    "5FAB": ("Accumulated energy", "power"),
}

# Changes to these are written into the setpoint history.
# 7209 counts down by itself while a boost is running; the detector records
# the start, the end, and any increase, and skips the countdown steps.
SETPOINT_IDS: tuple[str, ...] = (
    "0203",
    "2204",
    "2205",
    "0207",
    "0208",
    "020B",
    "7209",
    "1215",
    "B21B",
    "1233",
    "020A",
    "2210",
)

COUNTER_IDS: dict[str, str] = {
    "compressor_heating_h": "6C55",
    "compressor_hot_water_h": "6C56",
    "aux_heating_h": "6C58",
    "aux_hot_water_h": "6C59",
}

# Chart series key -> register id. Heat-carrier difference is derived.
SERIES_FIELDS: dict[str, str] = {
    "brine_in": "0005",
    "brine_out": "0006",
    "hc_return": "0003",
    "hc_forward": "0004",
    "hot_gas": "000B",
    "ww_top": "0009",
    "ww_mid": "000A",
    "outdoor": "0007",
    "indoor": "0008",
    "rad_return": "0001",
    "rad_forward": "0002",
    "compressor": "1A01",
    "valve": "1A07",
    "pump_cold": "1A04",
    "pump_heat": "1A05",
    "pump_rad": "1A06",
    "add1": "1A02",
    "add2": "1A03",
    "power_w": "CFAA",
    "alarm": "1A20",
    "boost_min": "7209",
}

BINARY_FIELDS = (
    "compressor",
    "valve",
    "pump_cold",
    "pump_heat",
    "pump_rad",
    "add1",
    "add2",
    "alarm",
)

GROUP_ORDER = ("temperature", "operation", "setting", "hours", "power")

DISPLAY_ORDER: tuple[str, ...] = tuple(CATALOG.keys())


def label_for(idx: str, device_name: str | None = None) -> str:
    if idx in CATALOG:
        return CATALOG[idx][0]
    return device_name or idx


def group_for(idx: str) -> str:
    if idx in CATALOG:
        return CATALOG[idx][1]
    return "other"


def alarm_description(code: int | None) -> str | None:
    if code is None:
        return None
    return ALARM_CODES.get(int(code))


def _whole(value: float) -> bool:
    return abs(value - round(value)) < 1e-6


def display_value(idx: str, reg: Register) -> str:
    if not reg.fitted or reg.value is None:
        return "Not fitted"
    value = float(reg.value)
    if idx == "1A01":
        return "Running" if value >= 0.5 else "Idle"
    if idx in {"1A02", "1A03", "1A04", "1A05", "1A06", "1215", "1233"}:
        return "On" if value >= 0.5 else "Off"
    if idx == "1A07":
        if value < 0.5:
            return "Heating"
        if value < 1.5:
            return "Hot water"
        return f"{num(value)}"
    if idx == "1A20":
        return "Alarm" if value >= 0.5 else "Clear"
    if idx == "BA91":
        code = int(round(value))
        if code == 0:
            return "None"
        text = alarm_description(code)
        return f"{code} · {text}" if text else str(code)
    if idx == "B21B" and _whole(value):
        allowed = {1: "3 kW allowed", 2: "6 kW allowed", 4: "9 kW allowed"}
        return allowed.get(int(round(value)), str(int(round(value))))
    if idx == "7209":
        minutes = int(round(value)) if _whole(value) else value
        if value <= 0:
            return "No boost"
        return f"{minutes} min left"
    if idx in {"6C55", "6C56", "6C58", "6C59"}:
        return f"{int(round(value)):,} h"
    if idx == "CFAA":
        shown = int(round(value)) if _whole(value) else num(value)
        return f"{shown} W"
    if idx == "5FAB":
        return f"{num(value)} kWh"
    if idx == "3104":
        return f"{num(value)}%"
    unit = {"°C": "°C", "C": "°C", "W": "W", "Watt": "W"}.get(reg.unit, reg.unit)
    if unit == "°C":
        text = f"{value:.1f}"
    elif _whole(value):
        text = str(int(round(value)))
    else:
        text = f"{num(value)}"
    if unit == "%":
        return f"{text}%"
    if unit:
        return f"{text} {unit}"
    return text


def human_duration(seconds: float | int | None) -> str | None:
    if seconds is None:
        return None
    minutes = int(round(float(seconds) / 60))
    if minutes < 1:
        return "under a minute"
    if minutes == 1:
        return "1 min"
    if minutes < 60:
        return f"{minutes} min"
    hours, rem = divmod(minutes, 60)
    hour_word = "hour" if hours == 1 else "hours"
    if rem == 0:
        return f"{hours} {hour_word}"
    return f"{hours} h {rem} min"
