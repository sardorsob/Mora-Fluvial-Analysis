"""Keep all three hammer tutorials readable offline and runnable in fresh kernels."""

import csv
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = ROOT / "fluvial_seismology/notebooks/instrument_calibration"
CLASSICAL = "pick_hammer_arrivals.ipynb"
TRAINING = "train_hammer_cnn.ipynb"
HYBRID = "pick_hammer_hybrid.ipynb"
BASE = ("ipykernel", "matplotlib", "nbclient", "nbformat", "obspy", "pandas")
CNN = ("safetensors", "torch")


def installed(names):
    return all(importlib.util.find_spec(name) for name in names)


def read_rows(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


class SavedExamples(unittest.TestCase):
    def test_example_outputs_and_paths(self):
        for name in (CLASSICAL, TRAINING, HYBRID):
            with self.subTest(notebook=name):
                book = json.loads((NOTEBOOKS / name).read_text(encoding="utf-8"))
                cells = [c for c in book["cells"] if c["cell_type"] == "code"]
                self.assertIn("None", "".join(cells[0]["source"]))
                outputs = [o for c in cells for o in c["outputs"]]
                self.assertGreaterEqual(sum("image/png" in o.get("data", {}) for o in outputs), 2)
                self.assertFalse(any(o["output_type"] == "error" for o in outputs))
                self.assertNotRegex(json.dumps(outputs), r"/Users/|/private/tmp/|/var/folders/")


@unittest.skipUnless(installed(BASE), "requires the notebooks extra")
class NotebookTests(unittest.TestCase):
    def execute(self, name, temp, **paths):
        import nbformat
        from jupyter_client import AsyncKernelManager
        from jupyter_client.kernelspec import KernelSpecManager
        from nbclient import NotebookClient

        book = nbformat.read(NOTEBOOKS / name, as_version=4)
        nbformat.validate(book)
        code = [c for c in book.cells if c.cell_type == "code"]
        for cell in code:
            cell.outputs = []  # Cached pictures must not satisfy the live check.
            cell.execution_count = None
        for key, value in paths.items():
            self.assertIn(f"{key} = None", code[0].source)
            code[0].source += f"\n{key} = {str(value)!r}"
        if name == CLASSICAL:
            code[-1].source += "\nimport sys\nassert 'torch' not in sys.modules"

        env = os.environ.copy()
        env.update(TMPDIR=str(temp), TEMP=str(temp), TMP=str(temp),
                   MPLCONFIGDIR=str(temp), IPYTHONDIR=str(temp))
        kernel = AsyncKernelManager(
            kernel_name="python3", kernel_spec_manager=KernelSpecManager(kernel_dirs=[]),
        )
        NotebookClient(book, km=kernel, timeout=120).execute(
            cwd=str(ROOT), env=env, cleanup_kc=True,
        )
        self.assertTrue(any("image/png" in o.get("data", {}) for c in code for o in c.outputs))

    def test_classical_pair_lag(self):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            self.execute(CLASSICAL, temp)
            path, = temp.rglob("hammer_picks.csv")
            rows = read_rows(path)
            self.assertEqual({r["role"] for r in rows}, {"original", "calibration"})
            self.assertEqual(int(rows[0]["lag_ns"]), -7_000_000)

    @unittest.skipUnless(installed(CNN), "requires CNN extra")
    def test_demo_training_and_hybrid(self):
        with tempfile.TemporaryDirectory() as folder:
            temp = Path(folder)
            self.execute(TRAINING, temp)
            path, = temp.rglob("held_picks.csv")
            self.assertTrue(read_rows(path))
            self.execute(HYBRID, temp)
            path, = temp.rglob("hybrid_picks.csv")
            rows = read_rows(path)
            self.assertEqual({r["method"] for r in rows}, {"classical", "cnn"})
            for row in rows:
                self.assertEqual(row["utc_ns"], row[row["method"] + "_ns"])
                if row["method"] == "cnn":
                    self.assertEqual(row["refinement_status"], "unresolved")

    @unittest.skipUnless(installed(CNN), "requires CNN extra")
    def test_custom_paths_train_then_reuse_model(self):
        from fluvial_seismology.scripts.processing.hammer_demo import make_demo

        with tempfile.TemporaryDirectory(prefix="hammer test ") as folder:
            temp = Path(folder)
            manifest, markers = make_demo(temp)
            config = temp / "pilot.json"
            config.write_text(json.dumps(dict(
                manifest=manifest.name, markers=markers.name, groups=["A", "B"], output="my run",
            )))
            self.execute(CLASSICAL, temp, original=temp / "B.mseed", output_dir=temp / "review")
            self.execute(TRAINING, temp, local_config=config)
            model = temp / "my run-tutorial" / "model"
            self.assertTrue((model / "weights.safetensors").is_file())
            self.assertFalse((temp / "my run").exists())
            self.execute(HYBRID, temp, original=temp / "B.mseed", model_dir=model,
                         output_dir=temp / "compare")
            for path in ("review/hammer_picks.csv", "compare/classical_picks.csv",
                         "compare/cnn_picks.csv", "compare/hybrid_picks.csv"):
                self.assertTrue(read_rows(temp / path))
            def times(path):
                return [int(r["utc_ns"]) for r in read_rows(temp / path)]
            self.assertEqual(times("review/hammer_picks.csv"), times("compare/classical_picks.csv"))
            self.assertEqual(times("my run-tutorial/held_picks.csv"), times("compare/cnn_picks.csv"))
