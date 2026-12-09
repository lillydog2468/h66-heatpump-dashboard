"""Poll, store, export, and optionally publish."""

from __future__ import annotations

import fcntl
import logging
import time
from datetime import datetime, timezone

from poller.config import Config
from poller.export import export_all
from poller.fetch import ReadOnlyError, fetch_home
from poller.model import Sample, utc_now
from poller.parse import parse_html
from poller.publish import PublishError, publish
from poller.store import Store
from poller.summary import summarise

log = logging.getLogger("h66poller")


def _export(cfg: Config, store: Store, *, push: bool) -> None:
    if store.latest() is None:
        log.info("nothing stored yet, so the published JSON was left as it is")
        return
    dest = cfg.repo_path / "docs" / "data"
    export_all(
        store,
        dest,
        commissioned_year=cfg.commissioned_year,
        timezone_name=cfg.timezone,
        sample_data=False,
        now=datetime.now(timezone.utc),
    )
    log.info("wrote JSON in %s", dest)
    if not push or not cfg.git_push:
        return
    try:
        result = publish(
            cfg.repo_path,
            remote=cfg.git_remote,
            branch=cfg.git_branch,
            push=True,
        )
        log.info("git %s", result)
    except PublishError as exc:
        log.error("git publish failed: %s", exc)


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
    next_export = time.monotonic()
    try:
        while True:
            stored = False
            try:
                html = fetch_home(cfg.h66_url, cfg.timeout_seconds)
                parsed = parse_html(html)
                # parsed.network (IP, MAC, signal) is intentionally unused.
                sample = Sample(
                    ts=utc_now(),
                    status=parsed.status,
                    registers=parsed.registers,
                )
                events = store.add_sample(sample, preceding=cfg.preceding_samples)
                stored = True
                log.info(
                    "read %s registers, %s, alarm %s",
                    len(sample.registers),
                    "running" if (sample.raw("1A01") or 0) >= 0.5 else "idle",
                    sample.status.alarm_code if sample.status.alarm_active else "clear",
                )
                for event in events:
                    log.info("event %s: %s", event.kind, event.payload.get("summary", ""))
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

            due = once or time.monotonic() >= next_export
            if stored and due:
                try:
                    _export(cfg, store, push=push)
                except Exception as exc:  # noqa: BLE001
                    log.error("export failed: %s", exc)
                    if once:
                        return 1
                next_export = time.monotonic() + cfg.export_interval_seconds
            if once:
                return 0 if stored else 1
            time.sleep(cfg.poll_interval_seconds)
    finally:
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
