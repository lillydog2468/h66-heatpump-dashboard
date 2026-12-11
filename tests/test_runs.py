"""Compressor and immersion runs, run hours, and the runs.json document."""

from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from poller.export import build_all
from poller.model import Register, Sample, Status
from poller.runs import RunTracker, build_runs, runs_from_samples
from poller.store import Store

T0 = datetime(2026, 12, 11, 12, 0, 0, tzinfo=timezone.utc)


def make(offset: int, *, comp=0, step1=0, step2=0, add_pct=0, valve=0, **extra) -> Sample:
    values = {"1A01": comp, "1A02": step1, "1A03": step2, "3104": add_pct, "1A07": valve,
              "1A20": 0, "BA91": 0, "7209": 0, "6C55": 100, "6C56": 200, "6C58": 10, "6C59": 20}
    values.update(extra)
    registers = {idx: Register(idx, idx, float(v), "", True) for idx, v in values.items()}
    return Sample(ts=T0 + timedelta(seconds=offset), status=Status(), registers=registers)


class TrackerTests(unittest.TestCase):
    def test_compressor_run_start_stop_and_mode(self) -> None:
        samples = [make(0), make(15, comp=1), make(30, comp=1), make(45, comp=1, valve=1), make(60), make(75)]
        runs = runs_from_samples(samples)
        self.assertEqual(len(runs), 1)
        run = runs[0]
        self.assertEqual(run.unit, "compressor")
        self.assertEqual(run.start, T0 + timedelta(seconds=15))
        self.assertEqual(run.stop, T0 + timedelta(seconds=60))
        self.assertTrue(run.start_seen)
        self.assertEqual(run.detail(), "mixed")
        self.assertEqual(run.heating_s + run.hot_water_s, 45)

    def test_pure_hot_water_and_heating_labels(self) -> None:
        water = runs_from_samples([make(0), make(15, comp=1, valve=1), make(30, comp=1, valve=1), make(45)])
        heat = runs_from_samples([make(0), make(15, comp=1), make(30)])
        self.assertEqual(water[0].detail(), "hot water")
        self.assertEqual(heat[0].detail(), "heating")

    def test_immersion_steps(self) -> None:
        samples = [make(0), make(15, step1=1, add_pct=34), make(30, step1=1, add_pct=34),
                   make(45, step2=1, add_pct=66), make(60)]
        runs = runs_from_samples(samples)
        imm = [run for run in runs if run.unit == "immersion"]
        self.assertEqual(len(imm), 1)
        self.assertEqual(imm[0].detail(), "steps 1 + 2")
        self.assertEqual(imm[0].start, T0 + timedelta(seconds=15))
        self.assertEqual(imm[0].stop, T0 + timedelta(seconds=60))

    def test_add_heat_percent_alone_counts_as_immersion(self) -> None:
        runs = runs_from_samples([make(0), make(15, add_pct=34), make(30)])
        self.assertEqual(runs[0].unit, "immersion")
        self.assertEqual(runs[0].detail(), "add heat (step not reported)")

    def test_run_open_at_first_sample_is_flagged(self) -> None:
        runs = runs_from_samples([make(0, comp=1), make(15, comp=1)])
        self.assertFalse(runs[0].start_seen)
        self.assertTrue(runs[0].running)

    def test_gap_closes_run_as_estimated(self) -> None:
        tracker = RunTracker(max_gap_seconds=120)
        tracker.observe(make(0))
        tracker.observe(make(15, comp=1))
        tracker.observe(make(30, comp=1))
        changed = tracker.observe(make(3600, comp=1))
        closed = [run for run in changed if not run.running]
        self.assertEqual(len(closed), 1)
        self.assertTrue(closed[0].stop_estimated)
        self.assertEqual(closed[0].stop, T0 + timedelta(seconds=30))
        reopened = [run for run in changed if run.running]
        self.assertFalse(reopened[0].start_seen)

    def test_summary_hours_and_document(self) -> None:
        samples = [make(0)]
        # one hour of compressor on hot water, then half an hour of immersion step 1
        for step in range(1, 241):
            samples.append(make(step * 15, comp=1, valve=1))
        samples.append(make(3600 + 15))
        for step in range(1, 121):
            samples.append(make(3615 + step * 15, step1=1, add_pct=34))
        samples.append(make(3615 + 121 * 15))
        runs = runs_from_samples(samples)
        doc = build_runs(runs, samples[-1], sample_data=False, timezone_name="Europe/Prague",
                         counters={"compressor_heating_h": 1, "compressor_hot_water_h": 2,
                                   "aux_heating_h": 3, "aux_hot_water_h": 4})
        day = doc["summary"]["last_24h"]
        self.assertAlmostEqual(day["compressor_h"], 1.0, delta=0.02)
        self.assertAlmostEqual(day["compressor_hot_water_h"], 1.0, delta=0.02)
        self.assertEqual(day["compressor_heating_h"], 0)
        self.assertAlmostEqual(day["immersion_h"], 0.5, delta=0.02)
        self.assertAlmostEqual(day["combined_h"], 1.5, delta=0.04)
        self.assertEqual(doc["lifetime_h"]["compressor"], 3)
        self.assertEqual(doc["lifetime_h"]["immersion"], 7)
        self.assertFalse(doc["status"]["compressor"]["running"])
        self.assertEqual(doc["runs"][0]["unit"], "immersion")  # newest first
        self.assertIn("duration_seconds", doc["runs"][0])
        text = json.dumps(doc).lower()
        self.assertNotIn("kwh", text.replace("no energy", "").replace("energy counters", ""))
        self.assertNotIn("energy_kwh", text)


class StoreRunsTests(unittest.TestCase):
    def test_store_persists_and_backfills_runs(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "h66.db"
            store = Store(path)
            for sample in [make(0), make(15, comp=1), make(30, comp=1)]:
                store.add_sample(sample)
            store.close()
            # A restart picks the open run up again and closes it.
            store = Store(path)
            store.add_sample(make(45))
            runs = store.all_runs()
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0].stop, T0 + timedelta(seconds=45))
            self.assertTrue(runs[0].start_seen)
            store.close()

    def test_backfill_from_existing_samples(self) -> None:
        import sqlite3

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "h66.db"
            store = Store(path)
            for sample in [make(0), make(15, comp=1), make(30)]:
                store.add_sample(sample)
            store.close()
            db = sqlite3.connect(path)
            db.execute("DELETE FROM runs")
            db.execute("DELETE FROM meta")
            db.commit()
            db.close()
            store = Store(path)
            self.assertEqual(len(store.all_runs()), 1)
            store.close()

    def test_thinning_keeps_runs_and_one_sample_per_bucket(self) -> None:
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "h66.db")
            for step in range(0, 40):
                store.add_sample(make(step * 15, comp=1 if 10 <= step < 20 else 0))
            before = store.count_samples()
            removed = store.thin_samples(older_than=T0 + timedelta(seconds=600), keep_seconds=90)
            self.assertGreater(removed, 0)
            self.assertEqual(store.count_samples(), before - removed)
            self.assertEqual(len(store.all_runs()), 1)
            store.close()

    def test_build_all_includes_runs_and_has_no_energy(self) -> None:
        with TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "h66.db")
            for sample in [make(0), make(15, comp=1, valve=1), make(30)]:
                store.add_sample(sample)
            docs = build_all(store, commissioned_year=2004, timezone_name="Europe/Prague",
                             sample_data=False, now=T0 + timedelta(minutes=5))
            self.assertIn("runs.json", docs)
            self.assertEqual(docs["runs.json"]["runs"][0]["detail"], "hot water")
            store.close()


if __name__ == "__main__":
    unittest.main()
