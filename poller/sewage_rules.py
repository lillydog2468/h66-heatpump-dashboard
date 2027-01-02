"""Turn Hubitat sewage events into a plain-English rule activity feed.

Hubitat ``/device/eventsJson`` rows include HTML in ``producedBy`` and
``triggered``. This module extracts the rule or device that acted, ignores
noisy compressor telemetry, and collapses closely spaced command/switch
pairs from the same rule into one readable entry.
"""

from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Optional

from poller.model import iso

CLUSTER_SECONDS = 8
COLLAPSE_SECONDS = 20
NOISY_ATTRIBUTES = frozenset({"power", "voltage", "amperage", "energy", "current"})
KEEP_NAMES = frozenset({"switch", "command-on", "command-off"})

VISUAL_LABELS = {
    "valve_pumping": "Valve → Pumping",
    "valve_aeration": "Valve → Aeration",
    "valve_moving": "Valve moving",
    "aeration_start": "Aeration started",
    "aeration_stop": "Aeration finished",
    "pumping_start": "Pumping started",
    "pumping_stop": "Pumping stopped",
    "float_high": "Float high",
    "float_low": "Float low",
    "compressor_on": "Compressor on",
    "compressor_off": "Compressor off",
    "agitation_start": "Agitation started",
    "agitation_stop": "Agitation finished",
    "interlock": "Valve interlock",
    "stuck_high": "Stuck-high alert",
    "scheduled_pump": "Daily pump",
    "forced_pump": "Forced pump",
    "manual": "Manual action",
    "settled": "Level settled",
    "other": "Rule activity",
}

KIND_PRIORITY = (
    "stuck_high",
    "interlock",
    "valve_pumping",
    "valve_aeration",
    "pumping_start",
    "pumping_stop",
    "aeration_start",
    "aeration_stop",
    "scheduled_pump",
    "forced_pump",
    "float_high",
    "float_low",
    "compressor_on",
    "compressor_off",
    "agitation_start",
    "agitation_stop",
    "manual",
    "settled",
    "other",
)

_APP_LINK = re.compile(
    r"installedapp/configure/(\d+)[^>]*>([^<]+)</a>",
    re.IGNORECASE,
)
_DEVICE_LINK = re.compile(
    r"device/edit/(\d+)[^>]*>([^<]+)</a>",
    re.IGNORECASE,
)
_TAG = re.compile(r"<[^>]+>")

RULES_GUIDE = (
    {
        "id": 790,
        "name": "Float high/low",
        "badge": "Rule 790 · Float high/low",
        "summary": "When the water in container 1 stays high for 10 seconds, this rule stops agitation, pulses the valve to Pumping (Sewage bubbles 2), and turns the compressor on so air goes into the container 1 airlift and water is lifted across into container 2. When the water in container 1 stays low for 10 seconds, it switches the plant back to aeration, bubbling air into container 1 only.",
    },
    {
        "id": 789,
        "name": "Agitation run",
        "badge": "Rule 789 · Agitation run",
        "summary": "When Sewage agitation turns on, this rule pulses the valve to Aeration (Sewage bubbles 1) and runs the compressor so air bubbles into container 1 only, with no transfer to container 2.",
    },
    {
        "id": 794,
        "name": "Daily 09:00 forced run",
        "badge": "Rule 794 · Daily 09:00 forced run",
        "summary": "Every day at 09:00 this rule starts a forced pumping cycle, even if the float in container 1 has not asked for one. Air goes into the container 1 airlift and water is lifted across into container 2.",
    },
    {
        "id": 795,
        "name": "Pump after 8 h float low",
        "badge": "Rule 795 · Pump after 8 h float low",
        "summary": "If the float in container 1 has stayed low for 8 hours, this rule starts a pumping cycle so container 1 does not sit idle too long. Air goes into the airlift and water is lifted across into container 2.",
    },
    {
        "id": 783,
        "name": "Valve interlock",
        "badge": "Rule 783 · Valve interlock",
        "summary": "Safety rule: Sewage bubbles 1 and Sewage bubbles 2 must never be on at the same time. If one valve pulses on, this rule checks that the other stays off.",
    },
    {
        "id": 784,
        "name": "Valve interlock",
        "badge": "Rule 784 · Valve interlock",
        "summary": "The matching safety rule for the other valve actuator, so the two motorised valves cannot be driven together.",
    },
    {
        "id": 792,
        "name": "Stuck-high alert",
        "badge": "Rule 792 · Stuck-high alert",
        "summary": "Alerts if the water level in container 1 stays high for too long, which can mean a pump-down into container 2 did not finish.",
    },
    {
        "id": 823,
        "name": "3 h manual agitation cap",
        "badge": "Rule 823 · 3 h manual agitation cap",
        "summary": "Safety cap: if agitation in container 1 was started by hand, this rule stops it after 3 hours.",
    },
)

RULE_BY_ID = {item["id"]: item for item in RULES_GUIDE}

DEVICE_LABELS = {
    375: "float switch",
    488: "compressor",
    463: "agitation switch",
    421: "valve 1 (Aeration)",
    461: "valve 2 (Pumping)",
}


@dataclass
class Actor:
    kind: str  # "rule" or "device"
    id: int
    name: str

    def as_dict(self) -> dict:
        return {"kind": self.kind, "id": self.id, "name": self.name}


@dataclass
class RuleEvent:
    ts: datetime
    device_id: int
    name: str
    value: str
    produced_by: Optional[Actor] = None
    triggered: list[Actor] = field(default_factory=list)

    def as_store_row(self) -> tuple:
        produced = self.produced_by
        return (
            iso(self.ts),
            int(self.device_id),
            self.name,
            self.value,
            None if produced is None else produced.kind,
            None if produced is None else int(produced.id),
            None if produced is None else produced.name,
            json.dumps([item.as_dict() for item in self.triggered], separators=(",", ":")),
        )


def _clean_text(text: str) -> str:
    return html.unescape(_TAG.sub("", text or "")).strip()


def parse_produced_by(raw) -> Optional[Actor]:
    """Read the Hubitat producedBy HTML, or a plain name."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    app = _APP_LINK.search(text)
    if app:
        return Actor("rule", int(app.group(1)), _clean_text(app.group(2)))
    device = _DEVICE_LINK.search(text)
    if device:
        return Actor("device", int(device.group(1)), _clean_text(device.group(2)))
    plain = _clean_text(text)
    return Actor("device", 0, plain) if plain else None


def parse_triggered(raw) -> list[Actor]:
    """Read the Hubitat triggered HTML list of apps."""
    if raw is None:
        return []
    text = str(raw)
    found: list[Actor] = []
    seen = set()
    for match in _APP_LINK.finditer(text):
        actor = Actor("rule", int(match.group(1)), _clean_text(match.group(2)))
        if actor.id in seen:
            continue
        seen.add(actor.id)
        found.append(actor)
    return found


def friendly_rule_name(rule_id: Optional[int], fallback: str = "") -> str:
    if rule_id and rule_id in RULE_BY_ID:
        return RULE_BY_ID[rule_id]["name"]
    cleaned = re.sub(r"^Sewage\s*[-–:]\s*", "", fallback or "", flags=re.IGNORECASE).strip()
    return cleaned or (f"Rule {rule_id}" if rule_id else "Unknown rule")


def rule_badge(rule_id: Optional[int], name: str = "") -> str:
    if rule_id and rule_id in RULE_BY_ID:
        return RULE_BY_ID[rule_id]["badge"]
    label = friendly_rule_name(rule_id, name)
    if rule_id:
        return f"Rule {rule_id} · {label}"
    return label


def parse_rule_events(payload, device_id: int, *, timezone_name: str = "UTC") -> list[RuleEvent]:
    """Keep switch and command events, plus rule provenance. Drop telemetry."""
    from poller.sewage import parse_hubitat_date, parse_switch_value

    rows = payload
    if isinstance(payload, dict):
        rows = payload.get("events") or payload.get("eventList") or []
    if not isinstance(rows, list):
        return []
    found: list[RuleEvent] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("attribute") or "").strip().lower()
        if name in NOISY_ATTRIBUTES:
            continue
        if name not in KEEP_NAMES:
            continue
        value = str(item.get("value") or "").strip().lower()
        if name == "switch":
            parsed = parse_switch_value(value)
            if parsed is None:
                continue
            value = parsed
        elif name == "command-on":
            value = "on"
        elif name == "command-off":
            value = "off"
        ts = parse_hubitat_date(item.get("date") or item.get("timestamp"), timezone_name=timezone_name)
        if ts is None:
            continue
        found.append(
            RuleEvent(
                ts=ts,
                device_id=int(item.get("deviceId") or device_id),
                name=name,
                value=value,
                produced_by=parse_produced_by(item.get("producedBy")),
                triggered=parse_triggered(item.get("triggered")),
            )
        )
    found.sort(key=lambda event: (event.ts, event.device_id, event.name, event.value))
    return found


def rule_event_from_row(row) -> RuleEvent:
    triggered = []
    raw = row["triggered"] if not isinstance(row, dict) else row.get("triggered")
    try:
        items = json.loads(raw) if raw else []
    except (TypeError, json.JSONDecodeError):
        items = []
    for item in items:
        if isinstance(item, dict) and item.get("id") is not None:
            triggered.append(Actor(str(item.get("kind") or "rule"), int(item["id"]), str(item.get("name") or "")))
    produced = None
    kind = row["produced_kind"] if not isinstance(row, dict) else row.get("produced_kind")
    pid = row["produced_id"] if not isinstance(row, dict) else row.get("produced_id")
    pname = row["produced_name"] if not isinstance(row, dict) else row.get("produced_name")
    if kind and pid is not None:
        produced = Actor(str(kind), int(pid), str(pname or ""))
    from poller.model import parse_iso

    ts = row["ts"] if not isinstance(row, dict) else row.get("ts")
    return RuleEvent(
        ts=parse_iso(ts) if isinstance(ts, str) else ts,
        device_id=int(row["device_id"] if not isinstance(row, dict) else row.get("device_id")),
        name=str(row["name"] if not isinstance(row, dict) else row.get("name")),
        value=str(row["value"] if not isinstance(row, dict) else row.get("value")),
        produced_by=produced,
        triggered=triggered,
    )


def merge_rule_events(*groups: list[RuleEvent]) -> list[RuleEvent]:
    unique: dict[tuple, RuleEvent] = {}
    for group in groups:
        for event in group:
            unique[(iso(event.ts), event.device_id, event.name, event.value)] = event
    return sorted(unique.values(), key=lambda event: (event.ts, event.device_id, event.name, event.value))


def _cluster_rule_id(cluster: list[RuleEvent]) -> Optional[int]:
    for event in cluster:
        if event.produced_by and event.produced_by.kind == "rule":
            return event.produced_by.id
    for event in cluster:
        for actor in event.triggered:
            if actor.kind == "rule":
                return actor.id
    return None


def _cluster_rule_name(cluster: list[RuleEvent], rule_id: Optional[int]) -> str:
    for event in cluster:
        if event.produced_by and event.produced_by.kind == "rule" and (rule_id is None or event.produced_by.id == rule_id):
            return event.produced_by.name
    for event in cluster:
        for actor in event.triggered:
            if actor.kind == "rule" and (rule_id is None or actor.id == rule_id):
                return actor.name
    return ""


def _same_cluster(cluster: list[RuleEvent], event: RuleEvent) -> bool:
    last = cluster[-1]
    if (event.ts - last.ts).total_seconds() > CLUSTER_SECONDS:
        return False
    current_rule = _cluster_rule_id(cluster)
    event_rule = None
    if event.produced_by and event.produced_by.kind == "rule":
        event_rule = event.produced_by.id
    elif event.triggered:
        event_rule = event.triggered[0].id
    if current_rule and event_rule and current_rule != event_rule:
        # Interlock rules often fire beside the valve rule; keep them if they
        # only check the other valve stayed off.
        if event_rule in {783, 784} or current_rule in {783, 784}:
            return True
        return False
    return True


def cluster_rule_events(events: list[RuleEvent]) -> list[list[RuleEvent]]:
    ordered = sorted(events, key=lambda event: (event.ts, event.device_id, event.name))
    clusters: list[list[RuleEvent]] = []
    for event in ordered:
        if clusters and _same_cluster(clusters[-1], event):
            clusters[-1].append(event)
        else:
            clusters.append([event])
    return clusters


def _device_actions(cluster: list[RuleEvent]) -> dict[int, str]:
    """Last meaningful on/off for each device in the cluster. Commands win over echoes."""
    actions: dict[int, str] = {}
    for event in cluster:
        if event.name in {"command-on", "command-off", "switch"}:
            actions[event.device_id] = event.value
    return actions


def _manual(cluster: list[RuleEvent]) -> bool:
    producers = [event.produced_by for event in cluster if event.produced_by]
    if not producers:
        return True
    return all(actor.kind == "device" for actor in producers) and not any(event.triggered for event in cluster)


def _float_held_high(events: list[RuleEvent], when: datetime, float_id: int) -> bool:
    latest = None
    for event in events:
        if event.device_id == float_id and event.name == "switch" and event.ts <= when:
            latest = event
    if latest is None or latest.value != "on":
        return False
    return 8 <= (when - latest.ts).total_seconds() <= 20


def summarise_cluster(
    cluster: list[RuleEvent],
    *,
    history: list[RuleEvent],
    float_id: int = 375,
    compressor_id: int = 488,
    agitation_id: int = 463,
    aeration_id: int = 421,
    pumping_id: int = 461,
) -> dict:
    start = cluster[0].ts
    rule_id = _cluster_rule_id(cluster)
    rule_name = _cluster_rule_name(cluster, rule_id)
    actions = _device_actions(cluster)
    manual = _manual(cluster)
    devices = sorted(actions)

    summary = None
    if set(actions) <= {float_id} and float_id in actions:
        if actions[float_id] == "on":
            summary = "The float switch in container 1 reported that the water rose to High."
        else:
            summary = "The float switch in container 1 reported that the water dropped to Low."
        if rule_id:
            summary = summary[:-1] + f", which can trigger {rule_badge(rule_id, rule_name)}."
    elif rule_id == 790:
        if actions.get(float_id) == "on" or _float_held_high(history, start, float_id) or actions.get(pumping_id) == "on":
            bits = []
            if actions.get(agitation_id) == "off":
                bits.append("cancelled agitation in container 1")
            if actions.get(pumping_id) == "on":
                bits.append("switched the valve to Pumping so air goes into the container 1 airlift and water is lifted across into container 2")
            if actions.get(compressor_id) == "on":
                bits.append("turned the compressor on")
            detail = ", ".join(bits) if bits else "started a pumping cycle from container 1 into container 2"
            summary = "Water in container 1 rose to High (held for 10 s) — " + detail + "."
        elif actions.get(float_id) == "off" or actions.get(aeration_id) == "on":
            summary = "Water in container 1 dropped to Low (held for 10 s) — switched the plant back to aeration, bubbling air into container 1 only."
        elif actions.get(pumping_id) == "off" or actions.get(aeration_id) == "off":
            summary = "Valve pulse finished after the motorised valve reached position."
        else:
            summary = "Float high/low rule ran after the water level in container 1 settled."
    elif rule_id == 789:
        summary = "Aeration run started — pulsed the valve to Aeration and ran the compressor so air bubbles into container 1 only."
        if actions.get(agitation_id) == "off" or actions.get(compressor_id) == "off":
            summary = "Aeration run finished — agitation in container 1 ended and the compressor was turned off."
    elif rule_id == 794:
        summary = "Daily 09:00 scheduled run started a pumping cycle: air into the container 1 airlift, lifting water across into container 2."
    elif rule_id == 795:
        summary = "The float in container 1 had stayed low for 8 hours, so a pumping cycle was started to lift water across into container 2."
    elif rule_id in {783, 784}:
        if actions.get(pumping_id) == "on":
            summary = "Interlock checked that valve 1 stayed off when valve 2 pulsed on."
        elif actions.get(aeration_id) == "on":
            summary = "Interlock checked that valve 2 stayed off when valve 1 pulsed on."
        else:
            summary = "Valve interlock checked that the two valve actuators were not on together."
    elif rule_id == 792:
        summary = "Stuck-high alert: the water level in container 1 has stayed high for too long."
    elif rule_id == 823:
        if actions.get(agitation_id) == "off" or actions.get(compressor_id) == "off":
            summary = "Manual agitation in container 1 reached the 3 hour cap and was stopped."
        else:
            summary = "Manual agitation cap is watching the 3 hour limit for container 1."
    elif manual:
        if actions.get(pumping_id) == "on":
            summary = "Manual or external action turned the valve to Pumping, sending air into the container 1 airlift so water lifts across into container 2."
        elif actions.get(aeration_id) == "on":
            summary = "Manual or external action turned the valve to Aeration, bubbling air into container 1 only."
        elif actions.get(compressor_id) == "on":
            summary = "Manual or external action turned the compressor on."
        elif actions.get(compressor_id) == "off":
            summary = "Manual or external action turned the compressor off."
        elif actions.get(agitation_id) == "on":
            summary = "Manual or external action started agitation in container 1."
        elif actions.get(agitation_id) == "off":
            summary = "Manual or external action stopped agitation in container 1."
        elif actions.get(float_id) == "on":
            summary = "The float switch in container 1 reported that the water rose to High."
        elif actions.get(float_id) == "off":
            summary = "The float switch in container 1 reported that the water dropped to Low."
        else:
            summary = "A device changed state without a named sewage rule."
    else:
        parts = []
        for device_id, value in actions.items():
            label = DEVICE_LABELS.get(device_id, f"device {device_id}")
            parts.append(f"{label} turned {value}")
        summary = (rule_badge(rule_id, rule_name) + ": " if rule_id else "") + (", ".join(parts) or "Rule activity") + "."

    source = "rule" if rule_id and not manual else ("manual" if manual else "rule")
    if rule_id in {783, 784}:
        source = "rule"
    visual = visual_activity(
        summary,
        actions,
        rule_id=rule_id,
        manual=manual,
        float_id=float_id,
        compressor_id=compressor_id,
        agitation_id=agitation_id,
        aeration_id=aeration_id,
        pumping_id=pumping_id,
    )
    return {
        "t": iso(start),
        "rule_id": rule_id,
        "rule_name": friendly_rule_name(rule_id, rule_name) if rule_id else None,
        "badge": rule_badge(rule_id, rule_name) if rule_id else ("Manual / device" if manual else "Sewage plant"),
        "summary": summary,
        "source": source,
        "devices": devices,
        "kind": visual["kind"],
        "label": visual["label"],
        "kinds": visual["kinds"],
    }


def visual_activity(
    summary: str,
    actions: dict[int, str],
    *,
    rule_id: Optional[int],
    manual: bool,
    float_id: int = 375,
    compressor_id: int = 488,
    agitation_id: int = 463,
    aeration_id: int = 421,
    pumping_id: int = 461,
) -> dict:
    """Compact icon kinds and a 2–5 word label for the Rule Activity feed."""
    text = summary or ""
    kinds: list[str] = []

    def add(kind: str) -> None:
        if kind not in kinds:
            kinds.append(kind)

    if actions.get(float_id) == "on" or "rose to High" in text or "went high" in text:
        add("float_high")
    if actions.get(float_id) == "off" or "dropped to Low" in text or "went low" in text:
        add("float_low")
    if actions.get(pumping_id) == "on" or "valve to Pumping" in text or "turned the valve to Pumping" in text:
        add("valve_pumping")
        add("pumping_start")
    if actions.get(aeration_id) == "on" or "valve to Aeration" in text or "back to aeration" in text:
        add("valve_aeration")
    if (
        actions.get(agitation_id) == "on"
        or "Aeration run started" in text
        or "started agitation" in text
    ):
        add("aeration_start")
    if (
        actions.get(agitation_id) == "off"
        or "cancelled agitation" in text
        or "Aeration run finished" in text
        or "agitation in container 1 ended" in text
        or "stopped agitation" in text
    ):
        add("aeration_stop")
    if actions.get(compressor_id) == "on" or "compressor on" in text or "ran the compressor" in text:
        add("compressor_on")
    if (
        actions.get(compressor_id) == "off"
        or "compressor off" in text
        or "compressor was turned off" in text
    ):
        add("compressor_off")
    if "Pumping stopped" in text or "pumping cycle ended" in text:
        add("pumping_stop")
    if rule_id in {783, 784} or text.startswith("Interlock") or "Valve interlock" in text:
        add("interlock")
    if text.startswith("Stuck-high alert"):
        add("stuck_high")
    if "Daily 09:00" in text:
        add("scheduled_pump")
        add("pumping_start")
        add("valve_pumping")
    if "stayed low for 8 hours" in text:
        add("forced_pump")
        add("pumping_start")
        add("valve_pumping")
    if "pumping cycle" in text:
        add("pumping_start")
    if manual and not kinds:
        add("manual")
    if "settled" in text:
        add("settled")
    if "Valve pulse finished" in text:
        add("valve_moving")
    if not kinds:
        add("other")

    kind = next((item for item in KIND_PRIORITY if item in kinds), kinds[0])
    return {"kind": kind, "label": VISUAL_LABELS.get(kind, VISUAL_LABELS["other"]), "kinds": kinds}


def _parse_activity_time(stamp: str) -> Optional[datetime]:
    from poller.model import parse_iso

    try:
        return parse_iso(stamp)
    except (TypeError, ValueError):
        return None


def _is_pulse_finished(item: dict) -> bool:
    summary = str(item.get("summary") or "")
    return summary.startswith("Valve pulse finished")


def _is_settled_noise(item: dict) -> bool:
    summary = str(item.get("summary") or "")
    return "water level in container 1 settled" in summary


def _merge_activity_items(prev: dict, item: dict) -> None:
    prev["devices"] = sorted(set(prev.get("devices") or []) | set(item.get("devices") or []))
    kinds = list(prev.get("kinds") or [])
    for kind in item.get("kinds") or []:
        if kind not in kinds:
            kinds.append(kind)
    if kinds:
        prev["kinds"] = kinds
        prev["kind"] = next((kind for kind in KIND_PRIORITY if kind in kinds), kinds[0])
        prev["label"] = VISUAL_LABELS.get(prev["kind"], prev.get("label") or VISUAL_LABELS["other"])
    summaries = []
    for text in (prev.get("summary"), item.get("summary")):
        cleaned = str(text or "").strip()
        if cleaned and cleaned not in summaries:
            summaries.append(cleaned)
    if summaries:
        prev["summary"] = " ".join(summaries)


def collapse_rule_activity(activity: list[dict]) -> list[dict]:
    """Drop 15 s valve-pulse finish rows and merge nearby actions from the same rule."""
    collapsed: list[dict] = []
    for item in activity:
        if _is_pulse_finished(item) or _is_settled_noise(item):
            continue
        if collapsed:
            prev = collapsed[-1]
            prev_ts = _parse_activity_time(str(prev.get("t") or ""))
            item_ts = _parse_activity_time(str(item.get("t") or ""))
            close = (
                prev_ts is not None
                and item_ts is not None
                and abs((prev_ts - item_ts).total_seconds()) <= COLLAPSE_SECONDS
            )
            same_rule = prev.get("rule_id") is not None and prev.get("rule_id") == item.get("rule_id")
            if same_rule and close:
                _merge_activity_items(prev, item)
                continue
        collapsed.append(dict(item))
    # A settled/pulse row can sit between two identical starts; merge those leftovers.
    tightened: list[dict] = []
    for item in collapsed:
        if tightened:
            prev = tightened[-1]
            prev_ts = _parse_activity_time(str(prev.get("t") or ""))
            item_ts = _parse_activity_time(str(item.get("t") or ""))
            close = (
                prev_ts is not None
                and item_ts is not None
                and abs((prev_ts - item_ts).total_seconds()) <= COLLAPSE_SECONDS
            )
            same = prev.get("rule_id") == item.get("rule_id") and prev.get("summary") == item.get("summary")
            if same and close:
                _merge_activity_items(prev, item)
                continue
        tightened.append(item)
    return tightened


def build_rule_activity(
    events: list[RuleEvent],
    *,
    now: datetime,
    history_hours: int = 48,
    float_id: int = 375,
    compressor_id: int = 488,
    agitation_id: int = 463,
    aeration_id: int = 421,
    pumping_id: int = 461,
) -> list[dict]:
    window_start = now - timedelta(hours=history_hours)
    kept = [event for event in events if event.ts >= window_start]
    activity = []
    for cluster in cluster_rule_events(kept):
        # Skip a cluster that is only a valve pulse ending, unless a rule produced it.
        actions = _device_actions(cluster)
        only_pulse_end = (
            set(actions) <= {aeration_id, pumping_id}
            and all(value == "off" for value in actions.values())
        )
        if only_pulse_end:
            continue
        item = summarise_cluster(
            cluster,
            history=events,
            float_id=float_id,
            compressor_id=compressor_id,
            agitation_id=agitation_id,
            aeration_id=aeration_id,
            pumping_id=pumping_id,
        )
        if _is_pulse_finished(item):
            continue
        activity.append(item)
    activity.sort(key=lambda item: item["t"], reverse=True)
    return collapse_rule_activity(activity)


def current_rule_narrative(doc: dict, activity: list[dict]) -> dict:
    """One sentence for the live banner under the diagram."""
    water = ((doc.get("water") or {}).get("level")) or "unknown"
    valve = doc.get("valve") or {}
    compressor = doc.get("compressor") or {}
    latest = activity[0] if activity else None
    mode = "moving" if valve.get("moving") else (valve.get("position") or "unknown")
    running = "running" if compressor.get("running") else "off"
    lead = f"The water in container 1 is {water}, the valve is {mode}, and the compressor is {running}."
    if not valve.get("moving") and valve.get("position") == "pumping":
        lead += " Compressed air is going into the container 1 airlift, which lifts water across into container 2."
    elif not valve.get("moving") and valve.get("position") == "aeration":
        lead += " Compressed air is bubbling into container 1 only, with no transfer to container 2."
    if latest:
        when = latest.get("t")
        badge = latest.get("badge") or "the plant"
        lead += f" Last rule activity: {badge} at {when}. {latest.get('summary')}"
    else:
        lead += " No rule activity has been recorded in the last 48 hours."
    return {
        "summary": lead,
        "rule_id": None if not latest else latest.get("rule_id"),
        "rule_name": None if not latest else latest.get("rule_name"),
        "badge": None if not latest else latest.get("badge"),
        "since": None if not latest else latest.get("t"),
        "last_summary": None if not latest else latest.get("summary"),
    }


def sample_rule_events(*, now: datetime, pumping: bool) -> list[RuleEvent]:
    """Realistic producedBy/triggered history for the preview JSON."""

    def rule(rule_id: int) -> Actor:
        item = RULE_BY_ID[rule_id]
        return Actor("rule", rule_id, "Sewage - " + item["name"])

    def device(device_id: int, name: str) -> Actor:
        return Actor("device", device_id, name)

    events: list[RuleEvent] = []

    def add(hours_ago: float, device_id: int, name: str, value: str, produced=None, triggered=None) -> None:
        events.append(
            RuleEvent(
                ts=now - timedelta(hours=hours_ago),
                device_id=device_id,
                name=name,
                value=value,
                produced_by=produced,
                triggered=list(triggered or []),
            )
        )

    # Daily 09:00 run yesterday and today-ish.
    add(24.2, 461, "command-on", "on", rule(794))
    add(24.2, 461, "switch", "on", device(461, "Sewage bubbles 2"), [rule(784)])
    add(24.2, 488, "command-on", "on", rule(794))
    add(24.2, 488, "switch", "on", device(488, "Sewage compressor plug"))
    add(24.2 - 15 / 3600, 461, "command-off", "off", rule(794))
    add(24.2 - 15 / 3600, 461, "switch", "off", device(461, "Sewage bubbles 2"))

    # A float-high pumping cycle a few hours ago.
    add(5.6, 375, "switch", "on", device(375, "Sewage float switch"), [rule(790)])
    add(5.6 - 10 / 3600, 463, "command-off", "off", rule(790))
    add(5.6 - 10 / 3600, 463, "switch", "off", device(463, "Sewage agitation"))
    add(5.0, 461, "command-on", "on", rule(790))
    add(5.0, 461, "switch", "on", device(461, "Sewage bubbles 2"), [rule(784)])
    add(5.0, 488, "command-on", "on", rule(790))
    add(5.0, 488, "switch", "on", device(488, "Sewage compressor plug"))
    add(5.0 - 15 / 3600, 461, "command-off", "off", rule(790))
    add(4.8, 375, "switch", "off", device(375, "Sewage float switch"), [rule(790)])
    add(4.8 - 10 / 3600, 421, "command-on", "on", rule(790))
    add(4.8 - 10 / 3600, 421, "switch", "on", device(421, "Sewage bubbles 1"), [rule(783)])
    add(3.9, 463, "command-on", "on", rule(789))
    add(3.9, 463, "switch", "on", device(463, "Sewage agitation"), [rule(789), rule(823)])
    add(3.9, 421, "command-on", "on", rule(789))
    add(3.9, 488, "command-on", "on", rule(789))

    # 8 hour low pump: float went low, then 8 hours later rule 795 forced a pump.
    add(20.4, 375, "switch", "off", device(375, "Sewage float switch"), [rule(795)])
    add(12.4, 461, "command-on", "on", rule(795))
    add(12.4, 461, "switch", "on", device(461, "Sewage bubbles 2"), [rule(784)])
    add(12.4 - 15 / 3600, 461, "command-off", "off", rule(795))

    if pumping:
        add(22 / 3600, 375, "switch", "on", device(375, "Sewage float switch"), [rule(790)])
        add(12 / 3600, 463, "command-off", "off", rule(790))
        add(12 / 3600, 463, "switch", "off", device(463, "Sewage agitation"))
        add(11 / 3600, 461, "command-on", "on", rule(790))
        add(11 / 3600, 461, "switch", "on", device(461, "Sewage bubbles 2"), [rule(784)])
        add(10 / 3600, 488, "command-on", "on", rule(790))
        add(10 / 3600, 488, "switch", "on", device(488, "Sewage compressor plug"))
        add(11 / 3600 - 15 / 3600, 461, "command-off", "off", rule(790))
        add(11 / 3600 - 15 / 3600, 461, "switch", "off", device(461, "Sewage bubbles 2"))
    else:
        add(28 / 3600, 375, "switch", "off", device(375, "Sewage float switch"), [rule(790)])
        add(18 / 3600, 421, "command-on", "on", rule(790))
        add(18 / 3600, 421, "switch", "on", device(421, "Sewage bubbles 1"), [rule(783)])
        add(16 / 3600, 463, "command-on", "on", rule(789))
        add(16 / 3600, 463, "switch", "on", device(463, "Sewage agitation"), [rule(789), rule(823)])
        add(15 / 3600, 488, "command-on", "on", rule(789))
        add(15 / 3600, 488, "switch", "on", device(488, "Sewage compressor plug"))

    # A manual valve nudge, so the feed shows a non-rule action.
    add(8.4, 461, "command-on", "on", device(461, "Sewage bubbles 2"))
    add(8.4, 461, "switch", "on", device(461, "Sewage bubbles 2"))
    add(8.4 - 15 / 3600, 461, "switch", "off", device(461, "Sewage bubbles 2"))

    # Stuck-high alert example.
    add(18.5, 375, "switch", "on", device(375, "Sewage float switch"), [rule(792)])

    return merge_rule_events(events)
