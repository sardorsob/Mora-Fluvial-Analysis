"""Public MiniSEED scoring adapter checks."""

from pathlib import Path
import tempfile
import unittest

import numpy as np

try:
    import torch
    from obspy import Trace, UTCDateTime
    import safetensors  # noqa: F401
except ModuleNotFoundError as error:
    if error.name not in {"torch", "obspy", "safetensors"}:
        raise
    HAVE_CNN = False
else:
    from fluvial_seismology.scripts.processing import hammer_pair_cnn as cnn
    from fluvial_seismology.scripts.processing import hammer_pair_review as review
    from fluvial_seismology.scripts.processing import hammer_pairs as pairs

    HAVE_CNN = True

START_NS = 1_764_000_000_000_123_000
MS = 1_000_000


def trace(station, offset, events):
    data = np.random.default_rng(402).integers(-3, 4, 11500, dtype=np.int32)
    burst = np.sin(2 * np.pi * .05 * np.arange(100))
    for sample, amplitude in events:
        data[sample - offset:sample - offset + len(burst)] = (amplitude * burst).astype(np.int32)
    return Trace(data, header={
        "station": station, "channel": "GPZ", "sampling_rate": 1000,
        "starttime": UTCDateTime(ns=START_NS + offset * MS),
    })


@unittest.skipUnless(HAVE_CNN, "Paired review tests require torch, ObsPy, and safetensors")
class HammerPairReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)

    def test_retains_pair_and_singleton_rows_scores_shared_windows_and_excludes_edges(self):
        original = trace("ORIG", 0, [(2000, 300), (4000, 300), (7000, 300), (9500, 300)])
        calibration = trace("CAL", 5, [(2005, 30), (4005, 30), (9505, 30)])
        model = cnn.PairCNN().eval()
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "original.mseed"
            second = Path(folder) / "calibration.mseed"
            original.write(str(first), format="MSEED")
            calibration.write(str(second), format="MSEED")
            scored = review.score_recordings(model, first, second)
            all_rows = pairs.pick_recordings(first, second, max_delay_ms=100, receiver_assist=True)

        self.assertEqual(len(all_rows), 7)
        self.assertEqual([r["source_sample_index"] for r in scored], [4001, 7001, 4001])
        self.assertEqual([r["refinement_status"] for r in scored],
                         ["onset", "onset", "assisted_onset"])
        expected_rows = [r for r in all_rows if 3000 <= r["source_sample_index"] < 8500]
        self.assertEqual([r["pair_id"] for r in expected_rows], [2, "", 2])
        self.assertEqual([{k: r[k] for k in pairs.FIELDS} for r in scored],
                         [dict(r, pair_id=1) if r["pair_id"] else r for r in expected_rows])
        self.assertEqual([r["center_ns"] for r in scored],
                         [START_NS + 4003 * MS, START_NS + 7001 * MS, START_NS + 4003 * MS])
        windows = np.stack([
            np.stack((original.data[c - 400:c + 401], calibration.data[c - 405:c + 396]))
            for c in (4003, 7001)
        ])
        scores = cnn.predict_scores(model, windows)
        np.testing.assert_array_equal([r["score"] for r in scored], scores[[0, 1, 0]])

    def test_guard_applies_before_pairing_and_keeps_exact_boundary_samples(self):
        original = trace("ORIG", 0, [(3003, 300), (8498, 300)])
        calibration = trace("CAL", 5, [(3004, 30), (8499, 30)])
        model = cnn.PairCNN().eval()
        with tempfile.TemporaryDirectory() as folder:
            first, second = [Path(folder) / f"{name}.mseed" for name in ("first", "second")]
            original.write(str(first), format="MSEED")
            calibration.write(str(second), format="MSEED")
            rows = review.score_recordings(model, first, second)
        self.assertEqual(
            [(r["role"], r["utc_ns"], r["center_ns"], r["pair_status"]) for r in rows],
            [("original", START_NS + 8499 * MS, START_NS + 8499 * MS, "no_neighbor"),
             ("calibration", START_NS + 3005 * MS, START_NS + 3005 * MS, "no_neighbor")],
        )
