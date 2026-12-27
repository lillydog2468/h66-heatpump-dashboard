"""Poll, store, export, and optionally publish."""

from __future__ import annotations

import fcntl
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from poller.config import Config
from poller.electricity import build_from_dir
from poller.export import _dump, _point, build_all, build_events, build_alarms, build_latest, build_runs_doc, write_docs
from poller.fetch import ReadOnlyError, fetch_home
from poller.boost import BoostController, H66Writer
from poller.grid import GridSource
from poller.hubitat import HubitatPusher, MakerClient, make_getter, values_from_sample
from poller.model import Sample, iso, utc_now
from poller.parse import parse_html
from poller.publish import PublishError, publish
from poller.sewage import SewageSource, events_from_reading, merge_events, snapshot_from_reading
from poller.sewage_rules import merge_rule_events
from poller.server import LiveCache, start_server
from poller.store import Store
from poller.summary import summarise

log = logging.getLogger("h66poller")

THIN_EVERY_SECONDS = 3600
THIN_KEEP_SECONDS = 90


def _electricity_doc(cfg: Config) -> dict | None:
    """Read the logger CSVs. Failures stay local; they never stop the H66 poll."""
    if not cfg.electricity.enabled:
        return None
    try:
        return build_from_dir(cfg.electricity.smappee_log_dir, now=datetime.now(timezone.utc), sample_data=False)
    except Exception as exc:  # noqa: BLE001
        log.error("electricity export failed: %s", exc)
        return None


def _write_electricity(cfg: Config, dest: Path, cache: LiveCache | None) -> dict | None:
    doc = _electricity_doc(cfg)
    if doc is None:
        return None
    _dump(dest / "electricity.json", doc)
    if cache is not None:
        cache.set("electricity.json", doc)
    latest = (doc.get("now") or {}).get("total_w")
    log.info(
        "electricity %s, %s",
        "available" if doc.get("available") else "no house readings",
        f"{latest} W" if latest is not None else "n/a",
    )
    return doc


def _export(cfg: Config, store: Store, cache: LiveCache | None, *, push: bool) -> None:
    """Build everything once, write it to docs/data, refresh the live cache, publish."""
    dest = cfg.repo_path / "docs" / "data"
    wrote_heatpump = False
    if store.latest() is None:
        log.info("nothing stored yet, so the published JSON was left as it is")
    else:
        docs = build_all(
            store,
            commissioned_year=cfg.commissioned_year,
            timezone_name=cfg.timezone,
            sample_data=False,
            now=datetime.now(timezone.utc),
        )
        # Leave the preview sewage.json alone until the first real Hubitat read.
        if not cfg.sewage.enabled and store.get_sewage_snapshot() is None:
            docs.pop("sewage.json", None)
        write_docs(docs, dest)
        if cache is not None:
            cache.set_all(docs)
        log.info("wrote JSON in %s", dest)
        wrote_heatpump = True
    # Leave the preview electricity.json alone until logging is enabled.
    wrote_electricity = _write_electricity(cfg, dest, cache) is not None
    if not wrote_heatpump and not wrote_electricity:
        return
    if not push or not cfg.git_push:
        return
    try:
        result = publish(
            cfg.repo_path,
            remote=cfg.git_remote,
            branch=cfg.git_branch,
            push=True,
            include_electricity=bool(cfg.electricity.enabled and cfg.electricity.publish_public),
        )
        log.info("git %s", result)
    except PublishError as exc:
        log.error("git publish failed: %s", exc)


def _poll_sewage(cfg: Config, store: Store, cache: LiveCache | None, source: SewageSource) -> None:
    """Read Hubitat sewage devices, store events, refresh sewage.json in memory.

    Failures never raise into the H66 poll. A failed read leaves the last
    good snapshot in place.
    """
    if not cfg.sewage.enabled:
        return
    try:
        reading = source.collect()
        if reading is None:
            return
        incoming = events_from_reading(reading)
        if incoming:
            store.merge_sewage_events(incoming)
        incoming_rules = []
        for snap in reading.devices.values():
            incoming_rules.extend(getattr(snap, "rule_events", None) or [])
        if incoming_rules:
            store.merge_sewage_rule_events(incoming_rules)
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(hours=max(cfg.sewage.history_hours, 48) + 6)
        stored = store.sewage_events_since(window_start)
        events = merge_events(stored, incoming)
        rule_events = merge_rule_events(store.sewage_rule_events_since(window_start), incoming_rules)
        previous = store.get_sewage_snapshot()
        any_ok = any(snap.ok for snap in reading.devices.values())
        if not any_ok and previous:
            log.warning("sewage Hubitat read failed; keeping the last snapshot")
            return
        doc = snapshot_from_reading(reading, events, cfg.sewage, now=now, sample_data=False, rule_events=rule_events)
        store.set_sewage_snapshot(doc)
        store.prune_sewage_events(now - timedelta(hours=72))
        # Live dashboard reads the in-memory copy; disk is updated on export.
        if cache is not None:
            cache.set("sewage.json", doc)
        log.info(
            "sewage water %s, valve %s%s, compressor %s",
            (doc.get("water") or {}).get("level") or "unknown",
            (doc.get("valve") or {}).get("position") or "unknown",
            " (moving)" if (doc.get("valve") or {}).get("moving") else "",
            "running" if (doc.get("compressor") or {}).get("running") else "off",
        )
    except Exception as exc:  # noqa: BLE001
        log.error("sewage poll failed: %s", exc)


def _update_live(cfg: Config, store: Store, cache: LiveCache, sample: Sample, new_events: bool) -> None:
    """Refresh the in-memory documents after every poll. No disk, no git."""
    cache.set_latest(build_latest(sample, sample_data=False))
    cache.set("runs.json", build_runs_doc(store, sample, sample_data=False, timezone_name=cfg.timezone))
    cache.append_series_point(_point([sample], duty=False), iso(sample.ts))
    if new_events:
        now = datetime.now(timezone.utc)
        events = store.events_between(None, now)
        updated = iso(sample.ts)
        cache.set("events.json", build_events(events, updated=updated, sample_data=False, now=now))
        cache.set("alarms.json", build_alarms(events, updated=updated, sample_data=False))


def run(cfg: Config, *, once: bool, push: bool) -> int:
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = cfg.db_path.with_suffix(".lock")
    lock_file = lock_path.open("w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log.error("another poller already has %s", lock_path)
        return 3

    store = Store(cfg.db_path)
    cache: LiveCache | None = None
    server = None
    pusher: HubitatPusher | None = None
    if not once and cfg.local_server_port:
        cache = LiveCache(cfg.poll_interval_seconds)
        try:
            if store.latest() is not None:
                docs = build_all(
                    store,
                    commissioned_year=cfg.commissioned_year,
                    timezone_name=cfg.timezone,
                    sample_data=False,
                    now=datetime.now(timezone.utc),
                )
                if not cfg.sewage.enabled and store.get_sewage_snapshot() is None:
                    docs.pop("sewage.json", None)
                cache.set_all(docs)
            if cfg.electricity.enabled:
                electricity = _electricity_doc(cfg)
                if electricity is not None:
                    cache.set("electricity.json", electricity)
            server = start_server(
                cfg.repo_path / "docs", cache, bind=cfg.local_server_bind, port=cfg.local_server_port
            )
        except OSError as exc:
            log.error("local live server could not start (%s). Carrying on without it.", exc)
            cache = None
    if not once and cfg.hubitat.enabled:
        pusher = HubitatPusher(cfg.hubitat)
        pusher.start()
    boost: BoostController | None = None
    if not once and cfg.boost.enabled:
        if not cfg.hubitat.enabled:
            log.error("hot_water_boost needs hubitat_push to be enabled (Maker API and token). Boost control is off.")
        else:
            boost = BoostController(
                cfg.boost,
                store,
                MakerClient(make_getter(cfg.hubitat), cfg.hubitat.timeout_seconds),
                H66Writer(cfg.h66_url, cfg.boost.write_timeout_seconds),
            )
            log.info(
                "Extra Hot Water boost control is on (switch %s, tariff switch %s, %s min, state %s)",
                cfg.boost.switch_device_id,
                cfg.boost.tariff_device_id,
                cfg.boost.minutes,
                boost.st.state,
            )

    grid_source = GridSource(cfg.grid)
    if cfg.grid.enabled:
        log.info("live grid draw is on (Smappee %s, timeout %s s)", cfg.grid.url, cfg.grid.timeout_seconds)
    if cfg.electricity.enabled:
        log.info(
            "whole-house electricity is on (logger %s, publish %s, read-only)",
            cfg.electricity.smappee_log_dir,
            "public" if cfg.electricity.publish_public else "local only",
        )
    sewage_source = SewageSource(cfg.sewage)
    if cfg.sewage.enabled:
        log.info(
            "sewage plant polling is on (Hubitat %s, devices %s, read-only)",
            cfg.sewage.hubitat_url,
            ",".join(str(item) for item in cfg.sewage.device_ids),
        )
    next_poll = time.monotonic()
    next_export = time.monotonic()
    next_thin = time.monotonic()
    try:
        while True:
            stored = False
            grid_source.begin()  # runs beside the H66 read; failures only leave the value empty
            sewage_source.begin()
            try:
                html = fetch_home(cfg.h66_url, cfg.timeout_seconds)
                parsed = parse_html(html)
                # parsed.network (IP, MAC, signal) is intentionally unused.
                sample = Sample(
                    ts=utc_now(),
                    status=parsed.status,
                    registers=parsed.registers,
                )
                sample.grid = grid_source.collect()
                events = store.add_sample(sample, preceding=cfg.preceding_samples)
                stored = True
                log.info(
                    "read %s registers, %s, alarm %s, grid %s",
                    len(sample.registers),
                    "running" if (sample.raw("1A01") or 0) >= 0.5 else "idle",
                    sample.status.alarm_code if sample.status.alarm_active else "clear",
                    "%d W / %.1f A" % (sample.grid.watts, sample.grid.amps) if sample.grid else "n/a",
                )
                for event in events:
                    log.info("event %s: %s", event.kind, event.payload.get("summary", ""))
                if cache is not None:
                    try:
                        _update_live(cfg, store, cache, sample, bool(events))
                    except Exception as exc:  # noqa: BLE001
                        log.error("live update failed: %s", exc)
                _poll_sewage(cfg, store, cache, sewage_source)
                if cache is not None and cfg.electricity.enabled:
                    electricity = _electricity_doc(cfg)
                    if electricity is not None:
                        cache.set("electricity.json", electricity)
                if pusher is not None:
                    pusher.submit(values_from_sample(sample))
                if boost is not None:
                    boost.step(sample)  # never raises; logs its own errors
            except ReadOnlyError as exc:
                log.error("read-only check failed: %s", exc)
                if once:
                    return 1
            except OSError as exc:
                log.error("H66 unreachable (%s). Will retry.", exc)
                if once:
                    return 1
            except Exception as exc:  # noqa: BLE001 — keep the launchd job alive
                log.error("poll failed: %s", exc)
                if once:
                    return 1
            if not stored:
                # Still try sewage even if the H66 read failed, so the plant view stays current.
                _poll_sewage(cfg, store, cache, sewage_source)

            due = once or time.monotonic() >= next_export
            if (stored or cfg.electricity.enabled) and due:
                try:
                    _export(cfg, store, cache, push=push)
                except Exception as exc:  # noqa: BLE001
                    log.error("export failed: %s", exc)
                    if once:
                        return 1
                next_export = time.monotonic() + cfg.export_interval_seconds
            if not once and time.monotonic() >= next_thin:
                try:
                    cutoff = datetime.now(timezone.utc) - timedelta(hours=cfg.raw_keep_hours)
                    removed = store.thin_samples(older_than=cutoff, keep_seconds=THIN_KEEP_SECONDS)
                    if removed:
                        log.info("thinned %s old samples to one per %s s", removed, THIN_KEEP_SECONDS)
                except Exception as exc:  # noqa: BLE001
                    log.error("thinning failed: %s", exc)
                next_thin = time.monotonic() + THIN_EVERY_SECONDS
            if once:
                return 0 if stored else 1
            # Fixed cadence, so a slow poll does not push every later one back.
            next_poll += cfg.poll_interval_seconds
            delay = next_poll - time.monotonic()
            if delay < 1:
                next_poll = time.monotonic() + 1
                delay = 1
            time.sleep(delay)
    finally:
        grid_source.close()
        sewage_source.close()
        if server is not None:
            server.shutdown()
            server.server_close()
        store.close()
        fcntl.flock(lock_file, fcntl.LOCK_UN)
        lock_file.close()


def dry_run(cfg: Config) -> int:
    """Fetch once and print a summary. Does not write the database or JSON."""
    try:
        html = fetch_home(cfg.h66_url, cfg.timeout_seconds)
        parsed = parse_html(html)
        sample = Sample(ts=utc_now(), status=parsed.status, registers=parsed.registers)
    except ReadOnlyError as exc:
        log.error("read-only check failed: %s", exc)
        return 1
    except OSError as exc:
        log.error("H66 unreachable (%s).", exc)
        return 1
    print(summarise(sample))
    print(f"registers: {len(sample.registers)}")
    print(f"controller: {sample.status.controller or 'unknown'}")
    print(f"gateway version: {sample.status.version or 'unknown'}")
    if sample.status.alarm_active:
        print(f"alarm: {sample.status.alarm_text}")
    return 0
