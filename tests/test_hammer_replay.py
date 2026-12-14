"""End-to-end checks for frozen-model selective replay on generated signals."""
import importlib.util
from pathlib import Path
import tempfile
import unittest


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in
                         ("obspy", "pandas", "safetensors", "torch")), "requires CNN extras")
class ReplayTests(unittest.TestCase):
    def test_swap_of_accurate_marks_fails_even_when_total_is_unchanged(self):
        import pandas as pd
        from fluvial_seismology.scripts.processing.evaluate_hammer_routing import compare
        from fluvial_seismology.scripts.processing.hammer_scores import score

        base = score([[0, 500_000_000]], [[0, 550_000_000]])
        candidate = score([[0, 500_000_000]], [[6_000_000, 500_000_000]])
        scores = dict(classical=base, corrected=base, unresolved=candidate,
                      unresolved_constant=base)
        errors = pd.DataFrame(dict(classical=[0, 50_000_000], unresolved=[6_000_000, 0]),
                              dtype="Int64")
        result = compare(scores, errors, "unresolved")
        self.assertEqual((result["gained5"], result["lost5"]), (1, 1))
        self.assertFalse(result["passed"])
        errors.loc[0, "unresolved"] = pd.NA
        self.assertEqual(compare(scores, errors, "unresolved")["lost100"], 1)
        errors.loc[0, "unresolved"] = 5_000_000
        self.assertTrue(compare(scores, errors, "unresolved")["passed"])
        scores["unresolved_constant"] = candidate
        self.assertFalse(compare(scores, errors, "unresolved")["passed"])

    def test_frozen_control_and_label_independence(self):
        from fluvial_seismology.scripts.processing.evaluate_hammer_routing import replay_fold
        from fluvial_seismology.scripts.processing.hammer_demo import make_demo
        from fluvial_seismology.scripts.processing.train_hammer_cnn import evaluate_fold
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manifest, markers = make_demo(root)
            prior = root / "original"
            old = evaluate_fold(manifest, markers, "A", "B", prior, epochs=2, synthetic=True)
            def replay(path, seed=11):
                return replay_fold(manifest, markers, prior, path, "A", "B", seed, synthetic=True)
            result = replay(root / "first")
            for name, expected in old["continuous"].items():
                self.assertEqual(result["continuous"][name], expected)
            with self.assertRaises(FileExistsError):
                replay(root / "first")
            with self.assertRaisesRegex(ValueError, "original training group"):
                replay(root / "wrong", 23)
            lines = markers.read_text().splitlines()
            for i, line in enumerate(lines):
                if line.startswith("B,"):
                    row = line.split(",")
                    row[3] = str(int(row[3]) + 1_000_000)
                    lines[i] = ",".join(row)
            markers.write_text("\n".join(lines) + "\n")
            with self.assertRaisesRegex(ValueError, "original continuous metrics changed"):
                replay(root / "changed")
            for name in ("routing.csv", "proposals.csv"):
                self.assertEqual((root / "first" / name).read_bytes(),
                                 (root / "changed" / name).read_bytes())
