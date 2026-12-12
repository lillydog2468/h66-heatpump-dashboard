"""Shared values for samples and events."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    from poller.grid import GridReading


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return as_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text: str) -> datetime:
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def num(value: float | int | None) -> float | int | None:
    """Round for JSON, keeping whole numbers as integers."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    number = float(value)
    rounded = round(number, 3)
    if abs(rounded - round(rounded)) < 1e-9:
        return int(round(rounded))
    return rounded


@dataclass
class Register:
    idx: str
    name: str
    value: float | None
    unit: str
    fitted: bool = True

    def as_dict(self) -> dict:
        return {
            "name": self.name,
            "value": num(self.value),
            "unit": self.unit,
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, idx: str, payload: dict) -> "Register":
        return cls(
            idx=idx,
            name=str(payload.get("name") or idx),
            value=payload.get("value"),
            unit=str(payload.get("unit") or ""),
            fitted=bool(payload.get("fitted", True)),
        )


@dataclass
class Status:
    version: str | None = None
    controller: str | None = None
    system_time: str | None = None
    uptime: str | None = None
    boot_count: int | None = None
    set_count: int | None = None
    hd_online: str | None = None
    alarm_active: bool = False
    alarm_text: str | None = None
    alarm_code: int | None = None

    def as_dict(self) -> dict:
        return {
            "version": self.version,
            "controller": self.controller,
            "system_time": self.system_time,
            "uptime": self.uptime,
            "boot_count": self.boot_count,
            "set_count": self.set_count,
            "hd_online": self.hd_online,
            "alarm_active": self.alarm_active,
            "alarm_text": self.alarm_text,
            "alarm_code": self.alarm_code,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "Status":
        return cls(
            version=payload.get("version"),
            controller=payload.get("controller"),
            system_time=payload.get("system_time"),
            uptime=payload.get("uptime"),
            boot_count=payload.get("boot_count"),
            set_count=payload.get("set_count"),
            hd_online=payload.get("hd_online"),
            alarm_active=bool(payload.get("alarm_active")),
            alarm_text=payload.get("alarm_text"),
            alarm_code=payload.get("alarm_code"),
        )


@dataclass
class Sample:
    ts: datetime
    status: Status
    registers: dict[str, Register] = field(default_factory=dict)
    # Live grid draw from the Smappee, when it answered. Not an H66 register.
    grid: "GridReading | None" = None

    def value(self, idx: str) -> float | None:
        reg = self.registers.get(idx)
        if reg is None or not reg.fitted or reg.value is None:
            return None
        return float(reg.value)

    def raw(self, idx: str) -> float | None:
        """Register value even when the sensor is marked not fitted."""
        reg = self.registers.get(idx)
        if reg is None or reg.value is None:
            return None
        return float(reg.value)


@dataclass
class Event:
    ts: datetime
    kind: str
    payload: dict
    id: int | None = None
