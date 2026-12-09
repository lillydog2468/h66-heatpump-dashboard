"""SQLite storage. The database stays on the Mac and is not committed."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from poller.detect import diff_events
from poller.model import Event, Register, Sample, Status, as_utc, parse_iso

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
CREATE INDEX IF NOT EXISTS idx_samples_ts ON samples(ts);
CREATE INDEX IF NOT EXISTS idx_events_kind_ts ON events(kind, ts);
"""


def _sample_payload(sample: Sample) -> dict:
    return {
        "status": sample.status.as_dict(),
        "registers": {idx: reg.as_dict() for idx, reg in sample.registers.items()},
    }


def _sample_from_row(ts: str, payload: str) -> Sample:
    data = json.loads(payload)
    registers = {
        idx: Register.from_dict(idx, body) for idx, body in data.get("registers", {}).items()
    }
    return Sample(ts=parse_iso(ts), status=Status.from_dict(data.get("status") or {}), registers=registers)


class Store:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def add_sample(self, sample: Sample, *, preceding: int = 5) -> list[Event]:
        sample.ts = as_utc(sample.ts).replace(microsecond=0)
        history = self.samples_before(sample.ts, limit=800)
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
                "INSERT INTO samples (ts, payload) VALUES (?, ?)",
                (sample.ts.strftime("%Y-%m-%dT%H:%M:%SZ"), payload),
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
        return events

    def latest(self) -> Sample | None:
        row = self._db.execute(
            "SELECT ts, payload FROM samples ORDER BY ts DESC LIMIT 1"
        ).fetchone()
        if row is None:
            return None
        return _sample_from_row(row["ts"], row["payload"])

    def samples_between(self, start: datetime, end: datetime) -> list[Sample]:
        rows = self._db.execute(
            "SELECT ts, payload FROM samples WHERE ts >= ? AND ts <= ? ORDER BY ts",
            (
                start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                end.strftime("%Y-%m-%dT%H:%M:%SZ"),
            ),
        ).fetchall()
        return [_sample_from_row(row["ts"], row["payload"]) for row in rows]

    def samples_before(self, ts: datetime, *, limit: int) -> list[Sample]:
        rows = self._db.execute(
            "SELECT ts, payload FROM samples WHERE ts < ? ORDER BY ts DESC LIMIT ?",
            (ts.strftime("%Y-%m-%dT%H:%M:%SZ"), limit),
        ).fetchall()
        return [_sample_from_row(row["ts"], row["payload"]) for row in reversed(rows)]

    def all_samples(self) -> list[Sample]:
        rows = self._db.execute("SELECT ts, payload FROM samples ORDER BY ts").fetchall()
        return [_sample_from_row(row["ts"], row["payload"]) for row in rows]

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
            self._db.executemany("INSERT INTO samples (ts, payload) VALUES (?, ?)", sample_rows)
            self._db.executemany(
                "INSERT INTO events (ts, kind, payload) VALUES (?, ?, ?)",
                event_rows,
            )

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


def window(end: datetime, **delta) -> tuple[datetime, datetime]:
    return end - timedelta(**delta), end
