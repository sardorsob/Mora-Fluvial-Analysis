"""Synthetic regression tests for held-group evaluation and guarded suppression."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

import numpy as np

EXTRAS = ("torch", "pandas", "obspy", "safetensors")


@unittest.skipUnless(all(importlib.util.find_spec(k) for k in EXTRAS), "requires CNN extras")
class ExperimentTests(unittest.TestCase):
    def test_spacing_precedes_scoring_guard(self):
        from fluvial_seismology.scripts.processing.hammer_cnn import select_times
        from fluvial_seismology.scripts.processing.hammer_picker import Proposal
        first = Proposal(2999, 2900, "onset", 100)
        second = Proposal(3500, 3500, "onset", 20)
        for method in ("cnn", "classical", "corrected"):
            kept = select_times([first, second], {3500: -100}, method, 20)
            self.assertEqual([p.sample for p in kept], [2999])
            moved = Proposal(3010, 2990, "onset", 100)
            self.assertEqual(select_times([moved], {}, method, 20)[0].sample, 3010)

    def test_held_annotations_cannot_change_a_prediction(self):
        from fluvial_seismology.scripts.processing.hammer_demo import make_demo
        from fluvial_seismology.scripts.processing.train_hammer_cnn import evaluate_fold
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest, markers = make_demo(root)
            with self.assertRaises(ValueError):
                evaluate_fold(manifest, markers, "A", "A", root / "invalid")
            a = evaluate_fold(manifest, markers, "A", "B", root / "first", epochs=2, synthetic=True)
            lines = markers.read_text().splitlines()
            for i, line in enumerate(lines):
                if line.startswith("B,"):
                    fields = line.split(",")
                    fields[3] = str(int(fields[3]) + 10_000_000)
                    lines[i] = ",".join(fields)
            markers.write_text("\n".join(lines) + "\n")
            b = evaluate_fold(manifest, markers, "A", "B", root / "second", epochs=2, synthetic=True)
            for name in ("proposals.csv", "predicted_offsets.csv"):
                self.assertEqual((root / "first" / name).read_bytes(),
                                 (root / "second" / name).read_bytes())
            self.assertNotEqual(a["window_mae_ms"], b["window_mae_ms"])
            self.assertEqual(a["continuous"]["classical"]["marks"], 16)
            self.assertTrue(np.isfinite(a["history"]).all())
