"""Execute the two offline hammer tutorials in fresh Python kernels."""

import csv
import importlib.util
import os
from pathlib import Path
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = ROOT / "fluvial_seismology/notebooks/instrument_calibration"
DEPENDENCIES = ("ipykernel", "matplotlib", "nbclient", "nbformat", "obspy", "pandas",
                "safetensors", "torch")


@unittest.skipUnless(
    all(importlib.util.find_spec(name) for name in DEPENDENCIES),
    "requires the cnn and notebooks extras",
)
class NotebookTests(unittest.TestCase):
    def test_generated_tutorials_run_in_clean_kernels(self):
        import nbformat
        from jupyter_client import AsyncKernelManager
        from jupyter_client.kernelspec import KernelSpecManager
        from nbclient import NotebookClient

        notebooks = {
            "train_hammer_cnn.ipynb": "held_picks.csv",
            "pick_hammer_arrivals.ipynb": "hammer_picks.csv",
        }
        for name, output in notebooks.items():
            with self.subTest(notebook=name), tempfile.TemporaryDirectory() as temp:
                notebook = nbformat.read(NOTEBOOKS / name, as_version=4)
                nbformat.validate(notebook)
                env = os.environ.copy()
                env.update(
                    TMPDIR=temp, TEMP=temp, TMP=temp, MPLCONFIGDIR=temp, IPYTHONDIR=temp,
                )
                # Select the running environment's native kernel without user kernelspecs.
                kernel = AsyncKernelManager(
                    kernel_name="python3", kernel_spec_manager=KernelSpecManager(kernel_dirs=[]),
                )
                client = NotebookClient(notebook, km=kernel, timeout=120)
                client.execute(cwd=str(ROOT), env=env, cleanup_kc=True)
                self.assertTrue(any(
                    "image/png" in result.get("data", {})
                    for cell in notebook.cells if cell.cell_type == "code"
                    for result in cell.outputs
                ), "expected a rendered waveform")
                csv_path, = Path(temp).rglob(output)
                with csv_path.open(newline="", encoding="utf-8") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertTrue(rows, f"{output} should contain synthetic proposals")
                self.assertTrue(all(int(row["utc_ns"]) > 0 for row in rows))
