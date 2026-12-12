"""Synthetic MiniSEED and proposal fixtures for the paired hammer CLI."""

import contextlib
import csv
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

try:
    from obspy import Stream, Trace, UTCDateTime
except ModuleNotFoundError as error:
    if error.name != "obspy":
        raise
    HAVE_OBSPY = False
else:
    HAVE_OBSPY = True


START_NS = 1_764_000_000_000_123_000
MS = 1_000_000


def make_trace(station="ORIG", start=START_NS, length=400, rate=1000):
    return Trace(
        np.arange(length, dtype=np.int32),
        header={
            "network": "ZE",
            "station": station,
            "channel": "GPZ",
            "starttime": UTCDateTime(ns=start),
            "sampling_rate": rate,
        },
    )


@unittest.skipUnless(HAVE_OBSPY, "ObsPy is required for MiniSEED tests")
class HammerPairTests(unittest.TestCase):
    def setUp(self):
        from fluvial_seismology.scripts.processing import hammer_pairs

        self.pairs = hammer_pairs
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.original = Path(folder.name) / "original.mseed"
        self.calibration = Path(folder.name) / "calibration.mseed"
        self.output = Path(folder.name) / "proposals.csv"
        make_trace().write(str(self.original), format="MSEED")
        make_trace("CAL", start=START_NS + 5 * MS, length=300).write(
            str(self.calibration), format="MSEED"
        )
        self.argv = [str(self.original), str(self.calibration), str(self.output)]

    def proposals(self, trace, config):
        del config
        self.assertEqual(trace.stats.starttime.ns, START_NS + 5 * MS)
        self.assertEqual(trace.stats.endtime.ns, START_NS + 304 * MS)
        if trace.stats.station == "ORIG":
            np.testing.assert_array_equal(trace.data, np.arange(5, 305))
            samples = [80, 20, 50, 51, 140]
        else:
            np.testing.assert_array_equal(trace.data, np.arange(300))
            samples = [18, 49, 100, 142]
        return [SimpleNamespace(sample=sample, trigger=sample + 4, status="fixture") for sample in samples]

    def read_output(self):
        with self.output.open(newline="") as stream:
            return list(csv.DictReader(stream))

    def assert_rejected(self, argv, message):
        stderr = io.StringIO()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(stderr):
            self.pairs.main(argv)
        self.assertEqual(caught.exception.code, 2)
        self.assertIn(message, stderr.getvalue())

    def test_complete_legacy_settings_preserve_original_processing(self):
        settings = dict(low_hz=15, high_hz=150, sta_ms=20, lta_ms=1000,
                        trigger_on=12, trigger_off=6, spacing_ms=1000,
                        min_contrast=10, onset_sigma=3)
        path = self.output.with_suffix(".json")
        path.write_text(json.dumps(settings))
        with patch.object(self.pairs, "pick", return_value=[]) as picker:
            self.pairs.main([*self.argv, "--config", str(path)])
        cfg = picker.call_args.args[1]
        self.assertFalse(cfg.rank_by_contrast)
        self.assertEqual(cfg.confirmation_sigma, 0)

    def test_end_to_end_defaults_preserve_source_indices_and_negative_lag(self):
        for path, station, offset, delay in (
            (self.original, "ORIG", 0, 0), (self.calibration, "CAL", 5, 4)
        ):
            trace = make_trace(station, START_NS + offset * MS, length=8000)
            trace.data[:] = np.random.default_rng(402).integers(-3, 4, size=len(trace))
            for i in (2000, 5000):
                first = i + delay - offset
                trace.data[first:first + 8] = 15
                trace.data[first + 8:first + 108] = (
                    500 * np.sin(2 * np.pi * .05 * np.arange(100))
                ).astype(np.int32)
            trace.write(str(path), format="MSEED")
        self.pairs.main([*self.argv, "--max-delay-ms", "4"])
        rows = self.read_output()
        self.assertEqual([int(r["source_sample_index"]) for r in rows], [2000, 5000, 1999, 4999])
        self.assertEqual([r["pair_id"] for r in rows], ["1", "2", "1", "2"])
        self.assertTrue(all(int(r["lag_ns"]) == -4 * MS for r in rows))
        self.assertTrue(all(r["refinement_status"] == "onset" for r in rows))

    def test_export_preserves_unpaired_rows_inclusive_bound_and_lag_sign(self):
        with patch.object(self.pairs, "pick", side_effect=self.proposals):
            self.pairs.main([*self.argv, "--max-delay-ms", "2"])
        rows = self.read_output()
        self.assertEqual(len(rows), 9)
        first = rows[0]
        self.assertEqual(first["trace_id"], "ZE.ORIG..GPZ")
        self.assertEqual(first["source_sha256"], hashlib.sha256(self.original.read_bytes()).hexdigest())
        self.assertEqual(first["source_sample_index"], "25")
        self.assertEqual(first["utc_ns"], str(START_NS + 25 * MS))
        self.assertEqual(first["trigger_ns"], str(START_NS + 29 * MS))
        self.assertEqual(first["refinement_status"], "fixture")
        self.assertEqual(rows[5]["source_sample_index"], "18")
        self.assertEqual(rows[5]["utc_ns"], str(START_NS + 23 * MS))
        self.assertEqual(
            [(r["pair_id"], r["lag_ns"]) for r in rows if r["pair_status"] == "proposed_unverified"],
            [("1", "2000000"), ("2", "-2000000"), ("1", "2000000"), ("2", "-2000000")],
        )
        self.assertEqual([r["pair_status"] for r in rows].count("ambiguous"), 3)
        self.assertEqual([r["pair_status"] for r in rows].count("no_neighbor"), 2)

    def test_default_has_no_pairing_and_protects_existing_paths(self):
        with patch.object(self.pairs, "pick", side_effect=self.proposals):
            self.pairs.main(self.argv)
        rows = self.read_output()
        self.assertEqual(len(rows), 9)
        self.assertTrue(all(r["pair_status"] == "not_requested" for r in rows))
        self.assertTrue(all(not r["pair_id"] and not r["lag_ns"] for r in rows))
        original_bytes = self.original.read_bytes()
        output_bytes = self.output.read_bytes()
        self.assert_rejected(self.argv, "output already exists")
        self.assert_rejected([*self.argv[:2], str(self.original)], "output already exists")
        self.assertEqual(self.original.read_bytes(), original_bytes)
        self.assertEqual(self.output.read_bytes(), output_bytes)

    def test_rejects_unsupported_input_grids_and_invalid_delay(self):
        for delay in ("0", "-1", "nan", "inf"):
            with self.subTest(delay=delay):
                self.assert_rejected([*self.argv, "--max-delay-ms", delay], "finite and positive")
        for trace, message in (
            (make_trace("CAL", rate=500), "expected 1000 Hz"),
            (make_trace("CAL", start=START_NS + MS // 2), "not aligned"),
            (make_trace("CAL", start=START_NS + 400 * MS), "no shared samples"),
            (make_trace("ORIG"), "distinct embedded channel IDs"),
        ):
            with self.subTest(message=message):
                trace.write(str(self.calibration), format="MSEED")
                self.assert_rejected(self.argv, message)
        Stream([make_trace("CAL"), make_trace("CAL", start=START_NS + 800 * MS)]).write(
            str(self.calibration), format="MSEED"
        )
        self.assert_rejected(self.argv, "expected one continuous")
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
