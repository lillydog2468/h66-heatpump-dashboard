"""Extra Hot Water boost: a Hubitat/HomeKit switch that runs Rego register 7209.

This is the ONLY module that can write to the heat pump, and the only write it
can make is register 7209 (Extra Warm Water, 0-1440 minutes). It never sends
any other register, and it never reads or prints the Hubitat token.

How it behaves (one virtual switch, one tariff switch, one state machine):

  idle      Switch pressed ON.
              alarm 1A20 active        -> refuse, switch turned back OFF
              7209 already above 0     -> adopt as active, nothing is posted
              tariff switch is "on"    -> POST 7209 = minutes, state active
              tariff switch is "off"   -> keep the switch ON, state queued
  queued    Waits for the cheap rate.
              switch turned OFF        -> cancel the queue, idle
              alarm 1A20 active        -> cancel, switch OFF, idle
              tariff switch turns "on" -> POST 7209 = minutes, state active
  active    Rego counts the minutes down itself.
              switch turned OFF early  -> POST 7209 = 0, idle
              alarm 1A20 active        -> POST 7209 = 0, switch OFF, idle
              7209 back to 0           -> switch OFF, idle (finished)

The state is kept in the SQLite meta table, so a restart keeps a queued or
active boost. Hubitat errors are logged and retried on the next poll; they
never raise out of step().
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Callable, Optional

from poller.model import Event, Sample, iso, utc_now

log = logging.getLogger("h66poller.boost")

REGISTER = "7209"  # Extra Warm Water, minutes. The only register this module can write.
MIN_MINUTES = 0
MAX_MINUTES = 1440
FIELD_NAME = "SETHP:" + REGISTER
STATE_KEY = "extra_hot_water_state"
EVENT_KIND = "boost_control"

IDLE = "idle"
QUEUED = "queued_for_cheap_rate"
ACTIVE = "active"


class BoostConfigError(ValueError):
    pass


@dataclass
class BoostConfig:
    enabled: bool = False
    switch_device_id: int = 0
    tariff_device_id: int = 0
    minutes: int = 120
    grace_polls: int = 3
    write_timeout_seconds: float = 10.0


def parse_config(data: Optional[dict]) -> BoostConfig:
    """Read the hot_water_boost block. Missing or disabled means off."""
    if not data or not data.get("enabled"):
        return BoostConfig(enabled=False)
    try:
        cfg = BoostConfig(
            enabled=True,
            switch_device_id=int(data["switch_device_id"]),
            tariff_device_id=int(data["tariff_device_id"]),
            minutes=int(data.get("minutes", 120)),
            grace_polls=int(data.get("grace_polls", 3)),
            write_timeout_seconds=float(data.get("write_timeout_seconds", 10)),
        )
    except (KeyError, TypeError, ValueError):
        raise BoostConfigError("hot_water_boost needs switch_device_id and tariff_device_id") from None
    if cfg.switch_device_id <= 0 or cfg.tariff_device_id <= 0 or cfg.switch_device_id == cfg.tariff_device_id:
        raise BoostConfigError("hot_water_boost device ids look wrong")
    if not 1 <= cfg.minutes <= MAX_MINUTES:
        raise BoostConfigError("hot_water_boost minutes must be 1 to 1440")
    cfg.grace_polls = min(10, max(2, cfg.grace_polls))
    cfg.write_timeout_seconds = min(30.0, max(2.0, cfg.write_timeout_seconds))
    return cfg


# ---- the one write path to the heat pump ---------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def build_write_request(h66_home_url: str, minutes: int) -> urllib.request.Request:
    """The H66 form post for register 7209, exactly as the web page sends it.

    The H66 page ?id=20 has <form action='.' method='post'> with one text
    input named SETHP:7209. A browser sends it url-encoded to the home page.
    """
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise ValueError("minutes must be a whole number")
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise ValueError("minutes must be 0 to 1440")
    parts = urllib.parse.urlsplit(h66_home_url.strip())
    if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username or parts.password:
        raise ValueError("the H66 URL needs a plain http(s) host")
    url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
    body = urllib.parse.urlencode({FIELD_NAME: f"{minutes:.1f}"}).encode("ascii")
    return urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "h66-poller-boost/1.0",
        },
    )


class H66Writer:
    """Posts register 7209 and nothing else. set_minutes returns True when the
    gateway accepted the form (HTTP 2xx, or a 3xx redirect after the post)."""

    def __init__(self, h66_home_url: str, timeout: float = 10.0, opener=None) -> None:
        self._url = h66_home_url
        self._timeout = timeout
        self._opener = opener or urllib.request.build_opener(_NoRedirect)

    def set_minutes(self, minutes: int) -> bool:
        request = build_write_request(self._url, minutes)
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                response.read(256)
                return 200 <= int(response.status) < 400
        except urllib.error.HTTPError as exc:
            if 300 <= exc.code < 400:
                return True
            log.error("H66 refused the %s post: HTTP %s", REGISTER, exc.code)
            return False
        except Exception as exc:  # noqa: BLE001 - never include the URL or body
            log.error("H66 %s post failed: %s", REGISTER, type(exc).__name__)
            return False


# ---- state ---------------------------------------------------------------


@dataclass
class BoostState:
    state: str = IDLE
    requested_at: Optional[str] = None
    queued_at: Optional[str] = None
    started_at: Optional[str] = None
    minutes: int = 0
    adopted: bool = False
    seen_running: bool = False
    zero_polls: int = 0
    cancel_reason: Optional[str] = None
    cancel_failures: int = 0
    pending_off: bool = False
    verify_zero: int = 0
    verify_reason: Optional[str] = None

    def dumps(self) -> str:
        return json.dumps(asdict(self), separators=(",", ":"))

    @classmethod
    def loads(cls, text: Optional[str]) -> "BoostState":
        if not text:
            return cls()
        try:
            data = json.loads(text)
            fields = cls.__dataclass_fields__
            state = cls(**{k: v for k, v in data.items() if k in fields})
        except (ValueError, TypeError, AttributeError):
            log.error("stored boost state was unreadable; starting idle")
            return cls()
        if state.state not in {IDLE, QUEUED, ACTIVE}:
            return cls()
        return state


class BoostController:
    MAX_CANCEL_FAILURES = 5

    def __init__(self, cfg: BoostConfig, store, hub, writer, clock: Callable[[], datetime] = utc_now) -> None:
        self.cfg = cfg
        self.store = store
        self.hub = hub
        self.writer = writer
        self.clock = clock
        self.st = BoostState.loads(store.get_meta(STATE_KEY))

    # -- helpers -----------------------------------------------------------

    def _save(self) -> None:
        self.store.set_meta(STATE_KEY, self.st.dumps())

    def _event(self, action: str, summary: str, **extra) -> None:
        payload = {"action": action, "summary": summary, "minutes": self.cfg.minutes}
        payload.update(extra)
        self.store.add_event(Event(ts=self.clock(), kind=EVENT_KIND, payload=payload))
        log.info("boost %s: %s", action, summary)

    def _switch_off(self) -> None:
        self.st.pending_off = not self.hub.set_switch(self.cfg.switch_device_id, False)
        if self.st.pending_off:
            log.warning("could not turn the Extra Hot Water switch off yet; will retry")

    def _go_idle(self, *, turn_off: bool, verify: Optional[str] = None) -> None:
        self.st = BoostState(pending_off=self.st.pending_off)
        if verify:
            self.st.verify_zero = self.cfg.grace_polls
            self.st.verify_reason = verify
        if turn_off:
            self._switch_off()
        self._save()

    def _start(self, now: datetime, *, was_queued: bool) -> None:
        if not self.writer.set_minutes(self.cfg.minutes):
            self._event("error", "Extra Hot Water could not be started: the heat pump gateway did not accept it", reason="post_failed")
            self._go_idle(turn_off=True)
            return
        self.st.state = ACTIVE
        self.st.started_at = iso(now)
        self.st.minutes = self.cfg.minutes
        self.st.zero_polls = 0
        self.st.seen_running = False
        self.st.adopted = False
        self._save()
        self._event(
            "started",
            f"Extra Hot Water started for {self.cfg.minutes} min" + (" (cheap rate returned)" if was_queued else ""),
            queued=was_queued,
        )

    # -- the poll step -----------------------------------------------------

    def step(self, sample: Sample) -> None:
        try:
            self._step(sample)
        except Exception as exc:  # noqa: BLE001 - never stop the poller
            log.error("boost step failed: %s", type(exc).__name__)

    def _step(self, sample: Sample) -> None:
        now = self.clock()
        alarm = bool(sample.status.alarm_active) or (sample.raw("1A20") or 0) >= 0.5
        boost_min = sample.raw(REGISTER)
        switch = self.hub.switch_state(self.cfg.switch_device_id)

        if self.st.verify_zero > 0:
            self._verify_zero(boost_min)

        if self.st.state == IDLE:
            self._idle(switch, alarm, boost_min, now)
        elif self.st.state == QUEUED:
            self._queued(switch, alarm, boost_min, now)
        else:
            self._active(switch, alarm, boost_min, now)

    def _verify_zero(self, boost_min: Optional[float]) -> None:
        st = self.st
        if boost_min is None:
            return
        if boost_min <= 0:
            st.verify_zero = 0
            st.verify_reason = None
        else:
            st.verify_zero -= 1
            if st.verify_zero <= 0:
                self._event("error", "Extra Hot Water cancel was not confirmed: the heat pump still shows a boost running", reason="cancel_unconfirmed")
                st.verify_reason = None
        self._save()

    def _adopt(self, boost_min: float, now: datetime, text: str) -> None:
        st = self.st
        st.state = ACTIVE
        st.started_at = iso(now)
        st.minutes = int(round(boost_min))
        st.adopted = True
        st.seen_running = True
        self._save()
        self._event("adopted", text.format(m=int(round(boost_min))), adopted=True)

    def _idle(self, switch: Optional[str], alarm: bool, boost_min: Optional[float], now: datetime) -> None:
        st = self.st
        if st.pending_off:
            self._switch_off()
            self._save()
            return
        if switch != "on":
            return
        st.requested_at = iso(now)
        if alarm:
            self._event("refused", "Extra Hot Water refused: the heat pump alarm is active", reason="alarm")
            self._go_idle(turn_off=True)
            return
        if boost_min is None:
            return  # 7209 not read this poll; decide on the next one
        if boost_min > 0:
            self._adopt(boost_min, now, "Extra Hot Water switch matched a boost already running ({m} min left)")
            return
        cheap = self.hub.switch_state(self.cfg.tariff_device_id)
        if cheap is None:
            log.warning("HDO tariff switch unreadable; waiting before starting Extra Hot Water")
            return
        if cheap == "on":
            self._start(now, was_queued=False)
        else:
            st.state = QUEUED
            st.queued_at = iso(now)
            self._save()
            self._event("queued", "Extra Hot Water queued: it will start when the cheap rate returns")

    def _queued(self, switch: Optional[str], alarm: bool, boost_min: Optional[float], now: datetime) -> None:
        if switch == "off":
            self._event("cancelled", "Extra Hot Water queue cancelled (switch turned off)")
            self._go_idle(turn_off=False)
            return
        if alarm:
            self._event("refused", "Extra Hot Water queue cancelled: the heat pump alarm is active", reason="alarm")
            self._go_idle(turn_off=True)
            return
        if switch is None or boost_min is None:
            return
        if boost_min > 0:
            self._adopt(boost_min, now, "Queued Extra Hot Water matched a boost already running ({m} min left)")
            return
        if self.hub.switch_state(self.cfg.tariff_device_id) == "on":
            self._start(now, was_queued=True)

    def _active(self, switch: Optional[str], alarm: bool, boost_min: Optional[float], now: datetime) -> None:
        st = self.st
        if st.cancel_reason is None:
            if switch == "off":
                st.cancel_reason = "user"
            elif alarm:
                st.cancel_reason = "alarm"
        if st.cancel_reason is not None:
            self._cancel()
            return
        if boost_min is None:
            return
        if boost_min > 0:
            if not st.seen_running or st.zero_polls:
                st.seen_running = True
                st.zero_polls = 0
                self._save()
            return
        if st.seen_running:
            self._event("completed", "Extra Hot Water finished: the timer ran down to 0")
            self._go_idle(turn_off=True)
            return
        st.zero_polls += 1
        if st.zero_polls >= self.cfg.grace_polls:
            self._event("error", "Extra Hot Water did not show on the heat pump after it was started", reason="no_readback")
            self._go_idle(turn_off=True)
        else:
            self._save()

    def _cancel(self) -> None:
        st = self.st
        reason = st.cancel_reason
        if self.writer.set_minutes(0):
            if reason == "alarm":
                self._event("aborted", "Extra Hot Water aborted: the heat pump alarm came on, boost set to 0", reason="alarm")
            else:
                self._event("cancelled", "Extra Hot Water cancelled early (switch turned off), boost set to 0", reason="user")
            self._go_idle(turn_off=(reason == "alarm"), verify=reason)
            return
        st.cancel_failures += 1
        self._save()
        if st.cancel_failures >= self.MAX_CANCEL_FAILURES:
            self._event("error", "Extra Hot Water could not be cancelled on the heat pump", reason="cancel_failed")
            self._go_idle(turn_off=True)
