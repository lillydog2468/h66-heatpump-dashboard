"""Live grid draw from the Smappee energy monitor, read-only.

The H66 gateway only has a 'Power consumption' register that adds up watt
figures typed in by hand (all 0 W here), so it is not a measurement. The
Smappee at the mains does measure, and its local report needs no logon:

    GET http://<smappee>/gateway/apipublic/reportInstantaneousValues

Only that one GET is ever made. Nothing here can raise into the poll loop:
fetch_grid() returns None when the Smappee is slow, down, or answers oddly.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("h66poller.grid")

REPORT_PATH = "/gateway/apipublic/reportInstantaneousValues"

_VOLTAGE = re.compile(r"voltage=(-?[0-9]+(?:\.[0-9]+)?)\s*Vrms")
_PHASE = re.compile(
    r"Phase\s+(\d):\s*.*?current=(-?[0-9]+(?:\.[0-9]+)?)\s*A,\s*activePower=(-?[0-9]+(?:\.[0-9]+)?)\s*W",
    re.S,
)


@dataclass
class GridConfig:
    enabled: bool = False
    url: str = ""
    timeout_seconds: float = 3.0


def parse_config(data: Optional[dict]) -> GridConfig:
    data = data or {}
    base = str(data.get("url") or "").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = "http://" + base
    if base.endswith(REPORT_PATH):
        base = base[: -len(REPORT_PATH)]
    timeout = min(10.0, max(0.5, float(data.get("timeout_seconds", 3))))
    return GridConfig(enabled=bool(data.get("enabled")) and bool(base), url=base, timeout_seconds=timeout)


@dataclass
class GridReading:
    watts: float
    amps: float
    volts: Optional[float] = None
    # One (watts, amps) pair per phase, L1 to L3.
    phases: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "watts": round(self.watts),
            "amps": round(self.amps, 1),
            "volts": None if self.volts is None else round(self.volts, 1),
            "phases": [{"watts": round(w), "amps": round(a, 1)} for w, a in self.phases],
            "source": "smappee",
        }


def parse_report(raw: str) -> GridReading:
    """Parse the Smappee report. Raises ValueError if the three phases are not all there."""
    try:
        text = json.loads(raw).get("report") or raw
    except (json.JSONDecodeError, AttributeError):
        text = raw
    found = {int(p): (float(w), float(a)) for p, a, w in _PHASE.findall(text)}
    if not all(k in found for k in (1, 2, 3)):
        raise ValueError("Smappee report did not list all three phases")
    volts = _VOLTAGE.search(text)
    phases = [found[1], found[2], found[3]]
    return GridReading(
        watts=sum(w for w, _ in phases),
        amps=sum(a for _, a in phases),
        volts=float(volts.group(1)) if volts else None,
        phases=phases,
    )


def fetch_grid(cfg: GridConfig) -> Optional[GridReading]:
    """One read-only GET. Returns None on any failure."""
    if not cfg.enabled:
        return None
    request = urllib.request.Request(cfg.url + REPORT_PATH, data=None, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=cfg.timeout_seconds) as response:
            raw = response.read(65536).decode("utf-8", "replace")
        return parse_report(raw)
    except Exception as exc:  # noqa: BLE001 - grid draw must never stop the H66 poll
        log.warning("grid draw unavailable (%s)", exc)
        return None


class GridSource:
    """Reads the grid draw on a worker thread, alongside the H66 read.

    begin() starts the read at the top of a poll; collect() waits a little for
    it after the H66 has been read. A slow Smappee costs the poll at most
    timeout_seconds, and never makes the H66 reading fail.
    """

    def __init__(self, cfg: GridConfig) -> None:
        self.cfg = cfg
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="h66-grid") if cfg.enabled else None
        self._future: Optional[Future] = None

    def begin(self) -> None:
        if self._pool is None:
            return
        if self._future is not None and not self._future.done():
            return  # previous read still running; do not stack them up
        self._future = self._pool.submit(fetch_grid, self.cfg)

    def collect(self) -> Optional[GridReading]:
        future, self._future = self._future, None
        if future is None:
            return None
        try:
            return future.result(timeout=self.cfg.timeout_seconds + 1)
        except Exception:  # noqa: BLE001
            return None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.shutdown(wait=False)
