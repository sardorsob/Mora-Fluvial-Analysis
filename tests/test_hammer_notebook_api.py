"""Exercise the notebook pickers with synthetic local recordings and timings."""

import csv
from importlib.util import find_spec
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np


HAVE_OBSPY = find_spec("obspy") is not None
HAVE_CNN = HAVE_OBSPY and all(find_spec(name) for name in ("pandas", "safetensors", "torch"))
MS = 1_000_000
START_NS = 1_764_000_000_000_123_000


def write_recording(path, station, *, start_offset=0, lag=0, length=8000):
    from obspy import Trace, UTCDateTime

    data = np.random.default_rng(402).integers(-3, 4, size=length, dtype=np.int32)
    for strike in (2000, 5000):
        first = strike + lag - start_offset
        data[first:first + 8] = 15
        data[first + 8:first + 108] = (
            500 * np.sin(2 * np.pi * .05 * np.arange(100))
        ).astype(np.int32)
    trace = Trace(data, header=dict(
        network="ZE", station=station, channel="GPZ", sampling_rate=1000,
        starttime=UTCDateTime(ns=START_NS + start_offset * MS),
    ))
    trace.write(str(path), format="MSEED")


@unittest.skipUnless(HAVE_OBSPY, "ObsPy is required for MiniSEED tests")
class HammerNotebookAPITests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.original = self.folder / "original.mseed"
        write_recording(self.original, "ORIG")

    def test_classical_matches_the_paired_cli_with_integer_times_and_lags(self):
        from fluvial_seismology.scripts.processing import hammer_pairs

        calibration = self.folder / "calibration.mseed"
        write_recording(calibration, "CAL", start_offset=5, lag=4)
        output = self.folder / "proposals.csv"
        rows = hammer_pairs.pick_recordings(str(self.original), calibration, max_delay_ms=4)
        hammer_pairs.main([str(self.original), str(calibration), str(output), "--max-delay-ms", "4"])
        with output.open(newline="") as stream:
            exported = list(csv.DictReader(stream))

        self.assertEqual([{key: str(value) for key, value in row.items()} for row in rows], exported)
        self.assertEqual([tuple(row) for row in rows], [hammer_pairs.FIELDS] * 4)
        self.assertEqual([row["source_sample_index"] for row in rows], [2000, 5000, 1999, 4999])
        self.assertEqual([row["pair_id"] for row in rows], [1, 2, 1, 2])
        self.assertEqual([row["lag_ns"] for row in rows], [-4 * MS] * 4)
        self.assertEqual(rows[0]["utc_ns"], START_NS + 2000 * MS)

    def test_classical_single_recording_uses_config_and_requires_two_for_pairing(self):
        from fluvial_seismology.scripts.processing.hammer_pairs import Config, pick_recordings

        rows = pick_recordings(self.original, config=Config(spacing_ms=3100))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["role"], "original")
        self.assertEqual(rows[0]["pair_status"], "not_requested")
        with self.assertRaisesRegex(ValueError, "two recordings"):
            pick_recordings(self.original, max_delay_ms=1)

    def test_classical_import_and_execution_need_neither_torch_nor_pandas(self):
        script = """
import sys

class WithoutCNNDependencies:
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in {"torch", "pandas"}:
            raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)

sys.meta_path.insert(0, WithoutCNNDependencies())
from fluvial_seismology.scripts.processing.hammer_pairs import pick_recordings
assert len(pick_recordings(sys.argv[1])) == 2
"""
        completed = subprocess.run(
            [sys.executable, "-c", script, str(self.original)],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    @unittest.skipUnless(HAVE_CNN, "The CNN picker requires its optional dependencies")
    def test_selective_mode_requires_a_loaded_model(self):
        from fluvial_seismology.scripts.processing.hammer_cnn import load_picker

        with self.assertRaisesRegex(ValueError, "loaded model"):
            load_picker().predict(self.original, unresolved_only=True)

    @unittest.skipUnless(HAVE_CNN, "The CNN picker requires its optional dependencies")
    def test_selective_timing_and_fallbacks_are_recorded_after_spacing(self):
        from fluvial_seismology.scripts.processing.hammer_cnn import Picker
        from fluvial_seismology.scripts.processing.hammer_picker import Proposal

        write_recording(self.original, "ORIG", length=15500)
        proposals = [
            Proposal(3500, 3500, "unresolved", 40),
            Proposal(4499, 4500, "onset", 20),
            Proposal(5600, 5600, "unresolved", 20),
            Proposal(6700, 6700, "flat_reference", 20),
            Proposal(7800, 7800, "unresolved", 20),
            Proposal(8900, 8900, "unresolved", 20),
        ]
        shifts = {3500: -20, 4500: -20, 5600: None, 6700: 12, 7800: 0}
        picker = Picker(object(), "controlled")
        with patch("fluvial_seismology.scripts.processing.hammer_cnn.candidates",
                   return_value=(proposals, shifts)):
            rows = picker.predict(self.original, unresolved_only=True)
            default_rows = picker.predict(self.original)

        self.assertEqual(rows.columns.tolist(), default_rows.columns.tolist())
        self.assertEqual(rows.source_sample_index.tolist(), [3480, 4499, 5600, 6700, 7800, 8900])
        self.assertEqual(default_rows.source_sample_index.tolist(), [3480, 5600, 6700, 7800, 8900])
        self.assertEqual(rows.method.tolist(),
                         ["cnn", "classical", "classical", "classical", "cnn", "classical"])
        self.assertEqual(rows.fallback_reason.tolist(),
                         ["", "onset_kept", "flat_window", "flat_reference", "", "outside_guard"])
        self.assertEqual(rows.utc_ns.tolist(), (START_NS + rows.source_sample_index * MS).tolist())
        self.assertEqual(rows.loc[0, "classical_ns"], START_NS + 3500 * MS)
        self.assertEqual(rows.loc[1, "cnn_ns"], START_NS + 4480 * MS)


if __name__ == "__main__":
    unittest.main()
