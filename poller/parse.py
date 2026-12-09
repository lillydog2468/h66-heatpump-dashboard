"""Parse the Husdata H66 home page.

The gateway's /api/alldata endpoint is off, so the home page HTML is the
data source. This module only reads a string. It does not fetch anything.

Network identity (IP, MAC, signal strength) is returned on a side object so
callers can prove it was seen, and is then discarded. It is not part of
Status and is not stored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser

from poller.model import Register, Status

_IDX = re.compile(r"\b([0-9A-Fa-f]{4})\b")
_NUMBER = re.compile(r"^(-?\d+(?:\.\d+)?)(?:\s+(.*))?$")
_UPTIME = re.compile(r"^(.*?)\s*/\s*(\d+)\s*/\s*(\d+)\s*$")
_ALARM_CODE = re.compile(r"\((\d+)\)")
_POWER_LINK = re.compile(r"\s+\d+W$", re.IGNORECASE)

# A reading at or below this, in °C, means the sensor is not fitted.
# The captured page uses -48.3; Husdata's list says about -49.
NOT_FITTED_AT_OR_BELOW = -45.0

_STATUS_KEYS = {
    "version": "version",
    "ip address": "ip",
    "mac address": "mac",
    "network signal": "signal",
    "controller": "controller",
    "system time": "system_time",
    "uptime / boot- / set-count": "uptime",
    "hd online link": "hd_online",
}

_UNIT_CANON = {
    "C": "°C",
    "°C": "°C",
    "Watt": "W",
    "W": "W",
}


def _norm(text: str) -> str:
    return " ".join(text.replace("\xa0", " ").replace("&nbsp;", " ").split())


def _clean_name(text: str) -> str:
    """Drop the '0W' consumption link Husdata appends to some names."""
    return _POWER_LINK.sub("", _norm(text)).strip()


@dataclass
class ParseResult:
    status: Status
    registers: dict[str, Register] = field(default_factory=dict)
    # Discard after parse. Never store or publish these.
    network: dict[str, str] = field(default_factory=dict)


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "td" and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if any(_norm(cell) for cell in self._row):
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


def _parse_value(text: str) -> tuple[float | None, str]:
    cleaned = _norm(text)
    match = _NUMBER.match(cleaned)
    if not match:
        return None, cleaned
    unit = _UNIT_CANON.get((match.group(2) or "").strip(), (match.group(2) or "").strip())
    return float(match.group(1)), unit


def _fitted(value: float | None, unit: str) -> bool:
    if value is None:
        return False
    if unit in {"°C", "C"} and value <= NOT_FITTED_AT_OR_BELOW:
        return False
    return True


def _alarm_code(text: str | None) -> int | None:
    if not text:
        return None
    found = _ALARM_CODE.findall(text)
    if not found:
        return None
    return int(found[-1])


def _apply_status(status: Status, network: dict[str, str], key: str, value: str) -> None:
    if key == "ip":
        network["ip"] = value
        return
    if key == "mac":
        network["mac"] = value
        return
    if key == "signal":
        network["signal"] = value
        return
    if key == "uptime":
        match = _UPTIME.match(value)
        if match:
            status.uptime = match.group(1).strip()
            status.boot_count = int(match.group(2))
            status.set_count = int(match.group(3))
        else:
            status.uptime = value
        return
    if key == "version":
        status.version = value
    elif key == "controller":
        status.controller = value.strip()
    elif key == "system_time":
        status.system_time = value
    elif key == "hd_online":
        status.hd_online = value


def _reconcile_alarm(status: Status, registers: dict[str, Register]) -> None:
    reg_alarm = registers.get("1A20")
    reg_code = registers.get("BA91")
    if reg_alarm is not None and reg_alarm.value is not None and reg_alarm.value > 0:
        status.alarm_active = True
    if status.alarm_active and status.alarm_code is None and reg_code and reg_code.value is not None:
        status.alarm_code = int(round(reg_code.value))
    if status.alarm_text and status.alarm_code is None:
        status.alarm_code = _alarm_code(status.alarm_text)


def parse_html(html: str) -> ParseResult:
    parser = _TableParser()
    parser.feed(html)
    parser.close()

    status = Status()
    network: dict[str, str] = {}
    registers: dict[str, Register] = {}

    for cells in parser.rows:
        texts = [_norm(cell) for cell in cells]
        if len(texts) >= 3:
            idx_match = _IDX.search(texts[0])
            if idx_match and texts[0].lower() != "idx":
                idx = idx_match.group(1).upper()
                name = _clean_name(texts[1])
                value_text = next((item for item in texts[2:] if item), "")
                value, unit = _parse_value(value_text)
                registers[idx] = Register(
                    idx=idx,
                    name=name,
                    value=value,
                    unit=unit,
                    fitted=_fitted(value, unit),
                )
                continue
        if len(texts) >= 2:
            label = texts[0].lower()
            if "alarm" in label and "heat pump" in label:
                status.alarm_active = True
                status.alarm_text = texts[1]
                status.alarm_code = _alarm_code(texts[1])
                continue
            key = _STATUS_KEYS.get(label)
            if key:
                _apply_status(status, network, key, texts[1])

    _reconcile_alarm(status, registers)
    return ParseResult(status=status, registers=registers, network=network)
