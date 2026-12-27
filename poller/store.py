"""SQLite storage. The database stays on the Mac and is not committed."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from poller.detect import diff_events
from poller.grid import GridReading
from poller.model import Event, Register, Sample, Status, as_utc, parse_iso
from poller.runs import DEFAULT_MAX_GAP_SECONDS, Run, RunTracker, runs_from_samples

_HISTORY_LIMIT = 800

# Added later than the first schema, so they are migrated in with ALTER TABLE.
_GRID_COLUMNS = (
    ("grid_w", "REAL"),
    ("grid_a", "REAL"),
    ("grid_v", "REAL"),
    ("grid_phases", "TEXT"),
)
_SAMPLE_COLS = "ts, payload, grid_w, grid_a, grid_v, grid_phases"
_TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL UNIQUE,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    unit TEXT NOT NULL,
    start TEXT NOT NULL,
    stop TEXT,
    body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sewage_events (
    ts TEXT NOT NULL,
    device_id INTEGER NOT NULL,
    value TEXT NOT NULL,
    PRIMARY KEY (ts, device_id, value)
);
CREATE TABLE IF NOT EXISTS sewage_rule_events (
    ts TEXT NOT NULL,
    device_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    value TEXT NOT NULL,
    produced_kind TEXT,
    produced_id INTEGER,
    produced_name TEXT,
    triggered TEXT,
    PRIMARY KEY (ts, device_id, name, value)
);
CREATE INDEX IF NOT EXISTS idx_runs_start ON runs(start);
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts);
CREATE INDEX IF NOT EXISTS idx_sewage_events_ts ON sewage_events(ts);
CREATE INDEX IF NOT EXISTS idx_sewage_rule_events_ts ON sewage_rule_events(ts);
"""


def _sample_payload(sample: Sample) -> dict:
    return {
        "status": sample.status.as_dict(),
        "registers": {idx: reg.as_dict() for idx, reg in sample.registers.items()},
    }


def _grid_values(sample: Sample) -> tuple:
    grid = sample.grid
    if grid is None:
        return (None, None, None, None)
    phases = json.dumps([[round(w, 1), round(a, 3)] for w, a in grid.phases], separators=(",", ":"))
    return (round(grid.watts, 1), round(grid.amps, 3), grid.volts, phases)


def _sample_from_row(ts: str, payload: str, grid_w=None, grid_a=None, grid_v=None, grid_phases=None) -> Sample:
    data = json.loads(payload)
    registers = {
        idx: Register.from_dict(idx, body) for idx, body in data.get("registers", {}).items()
    }
    sample = Sample(ts=parse_iso(ts), status=Status.from_dict(data.get("status") or {}), registers=registers)
    if grid_w is not None and grid_a is not None:
        try:
            phases = [(float(w), float(a)) for w, a in json.loads(grid_phases)] if grid_phases else []
        except (ValueError, TypeError):
            phases = []
        sample.grid = GridReading(watts=float(grid_w), amps=float(grid_a), volts=grid_v, phases=phases)
    return sample


def _row_sample(row) -> Sample:
    return _sample_from_row(
        row["ts"], row["payload"], row["grid_w"], row["grid_a"], row["grid_v"], row["grid_phases"]
    )


class Store:
    def __init__(self, path: Path, *, max_gap_seconds: int = DEFAULT_MAX_GAP_SECONDS) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        self._migrate()
        self._recent: list[Sample] = []
        self._latest_cache: Sample | None = None
        self._tracker = RunTracker(max_gap_seconds)
        self._max_gap_seconds = max_gap_seconds
        self._backfill_runs()
        self._restore_tracker()

    def _migrate(self) -> None:
        """Add the grid draw columns if they are missing. Safe to run every start."""
        have = {row["name"] for row in self._db.execute("PRAGMA table_info(samples)").fetchall()}
        with self._db:
            for name, kind in _GRID_COLUMNS:
                if name not in have:
                    self._db.execute(f"ALTER TABLE samples ADD COLUMN {name} {kind}")

    # ---- runs ----------------------------------------------------------

    def _meta(self, key: str) -> str | None:
        row = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if row is None else row["value"]

    def get_meta(self, key: str) -> str | None:
        return self._meta(key)

    def set_meta(self, key: str, value: str) -> None:
        with self._db:
            self._db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    def add_event(self, event: Event) -> Event:
        """Store an event that did not come from the sample detector."""
        with self._db:
            cursor = self._db.execute(
                "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                (
                    as_utc(event.ts).strftime(_TS_FORMAT),
                    event.kind,
                    json.dumps(event.payload, separators=(",", ":")),
                ),
            )
        event.id = int(cursor.lastrowid)
        return event

    def _backfill_runs(self) -> None:
        """Build the runs table once from the samples already stored."""
        if self._meta("runs_backfilled") == "1":
            return
        rows = self._db.execute("SELECT " + _SAMPLE_COLS + " FROM samples ORDER BY ts").fetchall()
        samples = [_row_sample(row) for row in rows]
        runs = runs_from_samples(samples, self._max_gap_seconds)
        with self._db:
            self._db.execute("DELETE FROM runs")
            for run in runs:
                self._save_run(run)
            self._db.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('runs_backfilled', '1')"
            )

    def _restore_tracker(self) -> None:
        rows = self._db.execute(
            "SELECT id, unit, start, stop, body FROM runs WHERE stop IS NULL"
        ).fetchall()
        open_runs = [_run_from_row(row) for row in rows]
        last = self._db.execute("SELECT ts FROM samples ORDER BY ts DESC LIMIT 1").fetchone()
        self._tracker.restore(open_runs, parse_iso(last["ts"]) if last else None)

    def _save_run(self, run: Run) -> None:
        body = json.dumps(run.as_dict(), separators=(",", ":"))
        start = run.start.strftime(_TS_FORMAT)
        stop = run.stop.strftime(_TS_FORMAT) if run.stop else None
        if run.id is None:
            cursor = self._db.execute(
                "INSERT INTO runs (unit, start, stop, body) VALUES (?, ?, ?, ?)",
                (run.unit, start, stop, body),
            )
            run.id = int(cursor.lastrowid)
        else:
            self._db.execute(
                "UPDATE runs SET stop = ?, body = ? WHERE id = ?", (stop, body, run.id)
            )

    def all_runs(self) -> list[Run]:
        rows = self._db.execute(
            "SELECT id, unit, start, stop, body FROM runs ORDER BY start, id"
        ).fetchall()
        return [_run_from_row(row) for row in rows]

    def runs_since(self, since: datetime) -> list[Run]:
        """Runs that started after ``since``, plus any still open."""
        rows = self._db.execute(
            """
            SELECT id, unit, start, stop, body FROM runs
            WHERE start >= ? OR stop IS NULL OR stop >= ?
            ORDER BY start, id
            """,
            (since.strftime(_TS_FORMAT), since.strftime(_TS_FORMAT)),
        ).fetchall()
        return [_run_from_row(row) for row in rows]

    # ---- retention -----------------------------------------------------

    def thin_samples(self, *, older_than: datetime, keep_seconds: int = 90) -> int:
        """Keep one sample per ``keep_seconds`` for anything older than the cut-off.

        Runs and events are stored separately, so they are not affected.
        """
        cutoff = older_than.strftime(_TS_FORMAT)
        with self._db:
            cursor = self._db.execute(
                """
                DELETE FROM samples
                WHERE ts < ?
                  AND id NOT IN (
                    SELECT MIN(id) FROM samples
                    WHERE ts < ?
                    GROUP BY CAST(strftime('%s', ts) AS INTEGER) / ?
                  )
                """,
                (cutoff, cutoff, keep_seconds),
            )
        self._recent = []
        return int(cursor.rowcount or 0)

    def close(self) -> None:
        self._db.close()

    def add_sample(self, sample: Sample, *, preceding: int = 5) -> list[Event]:
        sample.ts = as_utc(sample.ts).replace(microsecond=0)
        if self._recent and self._recent[-1].ts < sample.ts:
            history = self._recent
        else:
            history = self.samples_before(sample.ts, limit=_HISTORY_LIMIT)
        previous = history[-1] if history else None
        boost_started_at = self._open_boost_start()
        events, _open = diff_events(
            previous,
            sample,
            history,
            preceding=preceding,
            boost_started_at=boost_started_at,
        )
        payload = json.dumps(_sample_payload(sample), separators=(",", ":"))
        with self._db:
            self._db.execute(
                "INSERT INTO samples (ts, payload, grid_w, grid_a, grid_v, grid_phases) VALUES (?, ?, ?, ?, ?, ?)",
                (sample.ts.strftime("%Y-%m-%dT%H:%M:%SZ"), payload, *_grid_values(sample)),
            )
            for event in events:
                cursor = self._db.execute(
                    "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                    (
                        event.ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        event.kind,
                        json.dumps(event.payload, separators=(",", ":")),
                    ),
                )
                event.id = int(cursor.lastrowid)
            for run in self._tracker.observe(sample):
                self._save_run(run)
        self._recent = (list(history) + [sample])[-_HISTORY_LIMIT:]
        self._latest_cache = sample
        return events

    def latest(self) -> Sample | None:
        if self._latest_cache is not None:
            return self._latest_cache
        row = self._db.execute(
            "SELECT " + _SAMPLE_COLS + " FROM samples ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return _row_sample(row)

    def samples_between(self, start: datetime, end: datetime) -> list[Sample]:
        rows = self._db.execute(
            "SELECT " + _SAMPLE_COLS + " FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (
                start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            ),
        ).fetchall()
        return [_row_sample(row) for row in rows]

    def samples_before(self, ts: datetime, *, limit: int) -> list[Sample]:
        rows = self._db.execute(
            "SELECT " + _SAMPLE_COLS + " FROM samples WHERE ts < ? ORDER BY ts DESC LIMIT ?",
            (ts.strftime("%Y-%m-%dT%H:%M:%SZ"), limit),
        ).fetchall()
        return [_row_sample(row) for row in reversed(rows)]

    def all_samples(self) -> list[Sample]:
        rows = self._db.execute("SELECT " + _SAMPLE_COLS + " FROM samples ORDER BY ts").fetchall()
        return [_row_sample(row) for row in rows]

    def events_between(self, start: datetime | None, end: datetime | None) -> list[Event]:
        clauses = []
        args: list[str] = []
        if start is not None:
            clauses.append("ts >= ?")
            args.append(start.strftime("%Y-%m-%dT%H:%M:%SZ"))
        if end is not None:
            clauses.append("ts <= ?")
            args.append(end.strftime("%Y-%m-%dT%H:%M:%SZ"))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._db.execute(
            f"SELECT id, ts, kind, payload FROM events {where} ORDER BY ts, id",
            args,
        ).fetchall()
        return [
            Event(
                id=row["id"],
                ts=parse_iso(row["ts"]),
                kind=row["kind"],
                payload=json.loads(row["payload"]),
            )
            for row in rows
        ]

    def import_history(self, samples: list[Sample], *, preceding: int = 5) -> None:
        """Insert a ready-made history. Events are detected in memory.

        Used to build the preview JSON. The live poller inserts one sample
        at a time through add_sample, which uses the same detector.
        """
        history: list[Sample] = []
        boost_at = None
        sample_rows = []
        event_rows = []
        for sample in samples:
            sample.ts = as_utc(sample.ts).replace(microsecond=0)
            events, boost_at = diff_events(
                history[-1] if history else None,
                sample,
                history[-800:],
                preceding=preceding,
                boost_started_at=boost_at,
            )
            history.append(sample)
            sample_rows.append(
                (
                    sample.ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    json.dumps(_sample_payload(sample), separators=(",", ":")),
                    *_grid_values(sample),
                )
            )
            for event in events:
                event_rows.append(
                    (
                        event.ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                        event.kind,
                        json.dumps(event.payload, separators=(",", ":")),
                    )
                )
        with self._db:
            self._db.executemany(
                "INSERT INTO samples (ts, payload, grid_w, grid_a, grid_v, grid_phases) VALUES (?, ?, ?, ?, ?, ?)",
                sample_rows,
            )
            self._db.executemany(
                "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                event_rows,
            )
            self._db.execute("DELETE FROM runs")
            for run in runs_from_samples(history, self._max_gap_seconds):
                self._save_run(run)
        self._restore_tracker()
        self._latest_cache = None
        self._recent = []

    def count_samples(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM samples").fetchone()[0])

    def _open_boost_start(self) -> datetime | None:
        row = self._db.execute(
            """
            SELECT ts, kind FROM events
            WHERE kind IN ('boost_start', 'boost_end')
            ORDER BY ts DESC, id DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None or row["kind"] != "boost_start":
            return None
        return parse_iso(row["ts"])

    def earliest_ts(self) -> datetime | None:
        row = self._db.execute("SELECT ts FROM samples ORDER BY ts LIMIT 1").fetchone()
        if row is None:
            return None
        return parse_iso(row["ts"])

    # ---- sewage (Hubitat, read-only) -----------------------------------

    def merge_sewage_events(self, events: list) -> int:
        """Insert switch events. Duplicates are ignored. Returns how many were new."""
        rows = []
        for event in events:
            rows.append((as_utc(event.ts).strftime(_TS_FORMAT), int(event.device_id), str(event.value)))
        if not rows:
            return 0
        with self._db:
            before = self._db.total_changes
            self._db.executemany(
                "INSERT OR IGNORE INTO sewage_events (ts, device_id, value) VALUES (?, ?, ?)",
                rows,
            )
            return int(self._db.total_changes - before)

    def sewage_events_since(self, since: datetime) -> list:
        from poller.sewage import SwitchEvent

        rows = self._db.execute(
            "SELECT ts, device_id, value FROM sewage_events WHERE ts >= ? ORDER BY ts, device_id",
            (since.strftime(_TS_FORMAT),),
        ).fetchall()
        return [SwitchEvent(ts=parse_iso(row["ts"]), device_id=int(row["device_id"]), value=row["value"]) for row in rows]

    def prune_sewage_events(self, older_than: datetime) -> int:
        cutoff = older_than.strftime(_TS_FORMAT)
        with self._db:
            cursor = self._db.execute("DELETE FROM sewage_events WHERE ts < ?", (cutoff,))
            self._db.execute("DELETE FROM sewage_rule_events WHERE ts < ?", (cutoff,))
        return int(cursor.rowcount or 0)

    def merge_sewage_rule_events(self, events: list) -> int:
        rows = [event.as_store_row() for event in events]
        if not rows:
            return 0
        with self._db:
            before = self._db.total_changes
            self._db.executemany(
                """
                INSERT OR IGNORE INTO sewage_rule_events
                    (ts, device_id, name, value, produced_kind, produced_id, produced_name, triggered)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return int(self._db.total_changes - before)

    def sewage_rule_events_since(self, since: datetime) -> list:
        from poller.sewage_rules import rule_event_from_row

        rows = self._db.execute(
            """
            SELECT ts, device_id, name, value, produced_kind, produced_id, produced_name, triggered
            FROM sewage_rule_events WHERE ts >= ? ORDER BY ts, device_id, name
            """,
            (since.strftime(_TS_FORMAT),),
        ).fetchall()
        return [rule_event_from_row(row) for row in rows]

    def set_sewage_snapshot(self, payload: dict) -> None:
        self.set_meta("sewage_snapshot", json.dumps(payload, separators=(",", ":")))

    def get_sewage_snapshot(self) -> dict | None:
        raw = self.get_meta("sewage_snapshot")
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, dict) else None


def _run_from_row(row) -> Run:
    return Run.from_row(
        int(row["id"]),
        row["unit"],
        parse_iso(row["start"]),
        parse_iso(row["stop"]) if row["stop"] else None,
        json.loads(row["body"]),
    )


def window(end: datetime, **delta) -> tuple[datetime, datetime]:
    return end - timedelta(**delta), end
