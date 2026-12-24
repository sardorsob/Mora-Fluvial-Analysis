"""Check saved example safety and the station workflow with synthetic signals."""

import json
import unittest
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

NOTEBOOK = (
    Path(__file__).resolve().parents[1]
    / "fluvial_seismology/notebooks/modelling/river_spectra.ipynb"
)
CELLS = json.loads(NOTEBOOK.read_text(encoding="utf-8"))["cells"]


def code(prefix):
    return next(
        source
        for cell in CELLS
        if cell["cell_type"] == "code"
        if (source := "".join(cell["source"])).startswith(prefix)
    )


class RiverNotebookTests(unittest.TestCase):
    def test_saved_example_uses_synthetic_data(self):
        setup = code("from datetime import")
        self.assertIn("station_2416_path = None", setup)
        self.assertIn("station_2416_xml = None", setup)
        self.assertIn('method = "calibrated"', setup)
        outputs = [output for cell in CELLS for output in cell.get("outputs", [])]
        self.assertEqual(sum("image/png" in o.get("data", {}) for o in outputs), 8)
        self.assertFalse(any(o["output_type"] == "error" for o in outputs))
        self.assertNotIn("/Users/", NOTEBOOK.read_text(encoding="utf-8"))
        self.assertNotIn("Station 2416 continuous input", json.dumps(outputs))
        self.assertNotIn("ZE.2416..GPZ", json.dumps(outputs))
        self.assertIn("Synthetic data", json.dumps(outputs))

    def test_calibration_needs_metadata_and_isolated_replay(self):
        selector = code("if method not in")
        settings = {
            "station_2416_path": Path("example.zip"),
            "station_2416_xml": None,
            "method": "calibrated",
            "station_2416_segment_index": None,
        }
        with self.assertRaisesRegex(ValueError, "StationXML"):
            exec(selector, settings)  # noqa: S102
        settings["method"] = "historical"
        exec(selector, settings)  # noqa: S102
        self.assertTrue(settings["run_legacy"])
        self.assertFalse(settings["run_density"])
        settings["method"] = "auto"
        with self.assertRaisesRegex(ValueError, "Choose"):
            exec(selector, settings)  # noqa: S102

    def test_calibration_selects_longest_and_averages_linear_power(self):
        # Different powers in consecutive bins distinguish a linear mean from a dB mean.
        freq = np.arange(1, 100.5, 0.5)
        power = np.ones((61, len(freq)))
        power[:, freq == 80] = 42
        power[30:60] *= 4
        power[-1] *= 1e6  # The last partial minute must be ignored.
        segments = [
            SimpleNamespace(
                sample_rate_hz=350,
                sample_count=700 * n,
                trace_id="ZE.2416..GPZ",
                start_time_utc=datetime(2024, 7, 26, hour, tzinfo=UTC),
                psd=SimpleNamespace(frequency_hz=freq, power=power[:n]),
            )
            for hour, n in [(12, 30), (16, 61)]
        ]
        reader = Mock(return_value=segments)
        settings = {
            "station_2416_path": Path("example.zip"),
            "station_2416_xml": Path("native.xml"),
            "method": "calibrated",
            "station_2416_segment_index": None,
            "read_resampled_velocity_psd": reader,
            "np": np,
            "datetime": datetime,
            "UTC": UTC,
            "timedelta": timedelta,
        }
        selector = code("if method not in")
        with redirect_stdout(StringIO()):
            exec(selector, settings)  # noqa: S102
            exec(code("if run_density:\n    all_hz"), settings)  # noqa: S102
            self.assertEqual(settings["index"], 1)
            self.assertFalse(settings["run_legacy"])
            self.assertEqual(settings["minute_db"].shape, (2, 3))
            np.testing.assert_allclose(
                settings["minute_db"][:, 2], 10 * np.log10([2, 8])
            )
            reader.assert_called_once_with(
                Path("example.zip"),
                inventory=Path("native.xml"),
                units="counts",
                native_rate_hz=1000,
                resampling="obspy_hann",
                window_seconds=2,
                frequency_range_hz=(1, 100),
            )
            settings["station_2416_segment_index"] = 0
            exec(selector, settings)  # noqa: S102
            self.assertEqual(settings["index"], 0)
            segments[0].sample_rate_hz = 400
            with self.assertRaisesRegex(ValueError, "350 Hz"):
                exec(selector, settings)  # noqa: S102

    def test_segment_choice_preserves_gap_and_marks_unverified_units(self):
        try:
            import obspy
            from fluvialseis import read_velocity_segments  # noqa: F401
        except ImportError:
            self.skipTest("Install the MiniSEED preview and ObsPy for the input test")

        with TemporaryDirectory() as folder:
            for index, duration in enumerate([605, 620]):
                header = {
                    "network": "ZE",
                    "station": "2416",
                    "channel": "GPZ",
                    "sampling_rate": 300,
                    "starttime": obspy.UTCDateTime(2024, 7, 26, 16, index * 15),
                }
                trace = obspy.Trace(np.arange(300 * duration, dtype=np.int32), header)
                trace.write(str(Path(folder) / f"{1 - index}.mseed"), format="MSEED")
            settings = {
                "np": np,
                "Path": Path,
                "run_legacy": True,
                "demo": False,
                "UTC": UTC,
                "datetime": datetime,
                "timedelta": timedelta,
                "station_2416_clips": {"12:00 UTC": None, "21:00 UTC": None},
                "station_2416_continuous": {"path": folder, "units": "historical_um/s"},
                "station_2416_segment_index": None,
            }
            loader = code("if run_legacy:\n    if not demo")
            with redirect_stdout(StringIO()) as output:
                exec(loader, settings)  # noqa: S102 - execute the local example cell
                self.assertEqual(settings["continuous_samples"].size, 620 * 300)
                self.assertIn("gap before: 0:04:55", output.getvalue())
                self.assertIn("units unverified", output.getvalue())
                settings["station_2416_segment_index"] = 0
                exec(loader, settings)  # noqa: S102 - execute the local example cell
                self.assertEqual(settings["continuous_samples"].size, 605 * 300)
                settings["station_2416_segment_index"] = -1
                with self.assertRaisesRegex(ValueError, "segment index"):
                    exec(loader, settings)  # noqa: S102 - execute the local example cell

    def test_last_complete_interval_and_amplitude_doubling(self):
        import matplotlib.pyplot as plt
        from scipy.signal import periodogram

        block = np.random.default_rng(7).standard_normal(600 * 256)
        settings = {
            "np": np,
            "plt": plt,
            "run_legacy": True,
            "periodogram": periodogram,
            "continuous_fs": 256,
            "continuous_samples": np.concatenate([block, block, 2 * block]),
            "observed": SimpleNamespace(time_seconds=np.array([0, 600])),
            "continuous_source": "Synthetic",
            "bands_hz": ((5, 10), (15, 50), (80, 100)),
            "blue": "blue",
            "orange": "orange",
            "green": "green",
        }
        with redirect_stdout(StringIO()), patch.object(plt, "show"):
            exec(code("if run_legacy:\n    interval_samples ="), settings)  # noqa: S102 - execute the local example cell
            plt.close(settings["fig"])
        result = settings["relative_db"]
        self.assertEqual(result.shape, (3, 3))
        np.testing.assert_allclose(result[:2], 0, atol=1e-10)
        np.testing.assert_allclose(result[-1], 10 * np.log10(4), atol=1e-10)
