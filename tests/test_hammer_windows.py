"""Synthetic source and label verification for the hammer window loader."""

import csv
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

try:
    from obspy import Trace, UTCDateTime
    import pandas as pd
except ModuleNotFoundError as error:
    if error.name not in {"obspy", "pandas"}:
        raise
    HAVE_DATA_DEPS = False
else:
    from fluvial_seismology.scripts.processing import hammer_windows as hw

    HAVE_DATA_DEPS = True

START = 1_764_000_000_000_123_000
MS = 1_000_000


@unittest.skipUnless(HAVE_DATA_DEPS, "ObsPy and pandas are required for window tests")
class HammerWindowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.manifest = self.root / "manifest.csv"
        self.markers = self.root / "markers.csv"

    def source(self, group="a", role="original", station="MAIN", *, start=START,
               values=None, rate=1000):
        trace = Trace(
            data=np.arange(10_001, dtype=np.int32) if values is None else values,
            header={"network": "ZZ", "station": station, "channel": "GPZ",
                    "starttime": UTCDateTime(ns=start), "sampling_rate": rate},
        )
        path = self.root / f"{group}_{role}.mseed"
        trace.write(str(path), format="MSEED")
        return dict(group=group, role=role, path=path.name, trace_id=trace.id,
                    source_sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def mark(self, source, time, status="reviewed"):
        return {**{field: source[field] for field in hw.SOURCE_KEY}, "saved_ns": time,
                "review_status": status}

    def load(self, sources, marks=(), **kwargs):
        for path, fields, rows in (
            (self.manifest, (*hw.SOURCE_KEY, "role", "path"), sources),
            (self.markers, (*hw.SOURCE_KEY, "saved_ns", "review_status"), marks),
        ):
            with path.open("w", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
        return hw.load_dataset(self.manifest, self.markers, **kwargs)

    def test_single_windows_preserve_guards_and_off_grid_nanoseconds(self):
        source = self.source()
        mark_ns = START + 3800 * MS + 1
        with patch.object(hw.hp, "triggers", return_value=[2999, 3000, 4000, 4100, 7000, 7001]):
            windows, index = self.load([source], [self.mark(source, mark_ns)])
        self.assertEqual(windows.shape, (4, 1, 801))
        self.assertEqual(windows.dtype, np.float32)
        np.testing.assert_array_equal(windows[:, 0, 400], [3000, 4000, 4100, 7000])
        self.assertEqual(index.status.tolist(), ["unknown", "reviewed", "unknown", "unknown"])
        self.assertEqual(index.loc[1, "saved_ns"], mark_ns)
        self.assertEqual(index.loc[1, "reference_offset_ns"], -200 * MS + 1)
        self.assertEqual(index.loc[1, "trigger_ns"], START + 4000 * MS)
        self.assertEqual(index.loc[1, "window_sha256"], hashlib.sha256(windows[1].tobytes()).hexdigest())
        self.assertIs(index.loc[0, "saved_ns"], pd.NA)
        self.assertEqual(str(index.saved_ns.dtype), "Int64")

    def test_paired_original_offset_and_ambiguous_mark_weights(self):
        original = self.source()
        calibration = self.source(role="calibration", station="CAL", start=START + 5 * MS)
        first_mark = self.mark(original, START + 4105 * MS)
        second_mark = self.mark(original, START + 4355 * MS)
        with patch.object(hw.hp, "triggers", return_value=[4000, 4100, 4250]):
            windows, index = self.load([calibration, original], [first_mark, second_mark])
        self.assertEqual(index.sample_index.tolist(), [4005, 4105, 4255, 4000, 4100, 4250])
        np.testing.assert_array_equal(windows[:, 0, 400], index.sample_index)
        self.assertEqual(index.status.tolist(), ["reviewed", "reviewed", "ambiguous"] + ["unknown"] * 3)
        weights = 1 / index.same_mark_windows.dropna()
        self.assertEqual(weights.tolist(), [0.5, 0.5])
        self.assertEqual(weights.sum(), 1)
        self.assertIs(index.loc[2, "reference_offset_ns"], pd.NA)

    def test_empty_and_provisional_mode(self):
        source = self.source()
        mark = self.mark(source, START + 4000 * MS, "provisional")
        with self.assertRaisesRegex(ValueError, "provisional=True"):
            self.load([source], [mark])
        with patch.object(hw.hp, "triggers", return_value=[4000]):
            _, index = self.load([source], [mark], provisional=True)
        self.assertEqual(index.status.tolist(), ["provisional"])
        self.assertEqual(index.approved.tolist(), [0])
        with patch.object(hw.hp, "triggers", return_value=[]):
            windows, index = self.load([source])
        self.assertEqual(windows.shape, (0, 1, 801))
        self.assertTrue(index.empty)
        self.assertEqual(str(index.trigger_ns.dtype), "Int64")
        with self.assertRaisesRegex(ValueError, "at least one recording"):
            self.load([])

    def test_frozen_detector_proposes_a_window_without_labels(self):
        rng = np.random.default_rng(12)
        samples = rng.normal(size=10_001).astype(np.float32)
        samples[4990:5040] += 100 * np.sin(2 * np.pi * 0.06 * np.arange(50))
        windows, index = self.load([self.source(values=samples)])
        self.assertTrue(((index.sample_index >= 4800) & (index.sample_index <= 5050)).any())
        self.assertTrue((index.status == "unknown").all())
        np.testing.assert_array_equal(windows[:, 0, 400], samples[index.sample_index])

    def test_bad_marker_keys_and_waveforms_are_rejected(self):
        source = self.source()
        mark = self.mark(source, START + 4000 * MS)
        for marks, message in (
            ([{**mark, "group": "unknown"}], "does not identify"),
            ([{**mark, "saved_ns": START - 1}], "outside"),
            ([{**mark, "saved_ns": "4.0"}], "integer nanoseconds"),
            ([mark, mark], "duplicate marker"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.load([source], marks)
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.load([{**source, "source_sha256": "0" * 64}])
        with self.assertRaisesRegex(ValueError, "1000 Hz"):
            self.load([self.source("wrong-rate", rate=500)])
        values = np.full(10_001, np.nan, dtype=np.float32)
        with self.assertRaisesRegex(ValueError, "finite waveform"):
            self.load([self.source("nonfinite", values=values)])

    def test_cross_group_source_interval_and_window_reuse_are_rejected(self):
        first = self.source()
        with self.assertRaisesRegex(ValueError, "source SHA-256 reuse"):
            self.load([first, {**first, "group": "b"}])
        overlapping = self.source("b", start=START + MS)
        with self.assertRaisesRegex(ValueError, "UTC intervals overlap"):
            self.load([first, overlapping])
        separate = self.source("c", start=START + 20_000 * MS)
        with patch.object(hw.hp, "triggers", return_value=[4000]):
            with self.assertRaisesRegex(ValueError, "raw windows occur across groups"):
                self.load([first, separate])


if __name__ == "__main__":
    unittest.main()
