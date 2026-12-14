"""Synthetic checks for the hammer timing network and public picker."""

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

try:
    import pandas as pd
    import torch
    from obspy import read, UTCDateTime
    from safetensors.torch import load_file
except ModuleNotFoundError as error:
    if error.name not in {"pandas", "torch", "obspy", "safetensors"}:
        raise
    HAVE_CNN = False
else:
    from fluvial_seismology.scripts.processing import hammer_cnn as cnn
    from fluvial_seismology.scripts.processing.hammer_demo import make_demo

    HAVE_CNN = True


def pulse_windows(offsets, delays, noise, *, seed, polarity=1):
    rng = np.random.default_rng(seed)
    windows = rng.normal(0, noise, (len(offsets), 1, 801)).astype(np.float32)
    for row, offset, delay in zip(windows, offsets, delays, strict=True):
        onset = 400 + offset
        row[0, onset:onset + 15] += polarity * 0.22 * np.cos(np.arange(15) * 0.35)
        peak = onset + delay
        row[0, peak:peak + 70] += polarity * np.cos(np.arange(70) * 0.35)
    return windows


@unittest.skipUnless(HAVE_CNN, "CNN tests require the optional torch, ObsPy, pandas and safetensors dependencies")
class HammerCNNTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)

    def test_shapes_parameter_count_and_shift(self):
        torch.manual_seed(11)
        model = cnn.TimingCNN().eval()
        self.assertEqual(sum(parameter.numel() for parameter in model.parameters()), 10_241)
        pulse = torch.zeros(1, 1, 801)
        pulse[0, 0, 396:405] = torch.linspace(-1, 1, 9)
        shifted = torch.roll(pulse, 7, dims=-1)
        with torch.inference_mode():
            self.assertEqual(model(pulse).shape, (1, 401))
            self.assertEqual(model(torch.zeros(32, 1, 801)).shape, (32, 401))
            torch.testing.assert_close(model(pulse)[:, :-7], model(shifted)[:, 7:])

    def test_step_has_finite_gradients_and_updates_weights(self):
        torch.manual_seed(11)
        model = cnn.TimingCNN()
        before = [parameter.detach().clone() for parameter in model.parameters()]
        waveform = cnn.normalize(pulse_windows([0], [70], 0.01, seed=112))
        optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
        loss = cnn.train_step(model, waveform, torch.tensor([200]), torch.ones(1), optimizer)
        self.assertTrue(np.isfinite(loss))
        for parameter in model.parameters():
            self.assertIsNotNone(parameter.grad)
            self.assertTrue(torch.isfinite(parameter.grad).all())
        self.assertTrue(any(not torch.equal(old, new) for old, new in zip(before, model.parameters(), strict=True)))

    def test_normalization_ties_and_exact_bounds(self):
        x = torch.arange(801, dtype=torch.float32).reshape(1, 1, 801)
        torch.testing.assert_close(cnn.normalize(x), cnn.normalize(4 * x + 16))
        model = cnn.TimingCNN()
        with torch.no_grad():
            for parameter in model.parameters():
                parameter.zero_()
        self.assertEqual(cnn.predict_offsets(model, torch.cat((x, torch.zeros_like(x)))), [-200, None])
        ns = np.asarray([-200 * cnn.MS, -500_000, 0, 500_000, 500_001, 200 * cnn.MS])
        np.testing.assert_array_equal(cnn.nearest_ms(ns) + 200, [0, 199, 200, 200, 201, 400])
        for offset in (-200 * cnn.MS - 1, 200 * cnn.MS + 1):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, "offset"):
                cnn.fit(x, np.array([offset]), [1], epochs=1)

    def test_overfit_eight_known_weak_onsets(self):
        targets = np.arange(-105, 106, 30)
        windows = pulse_windows(targets, [70] * len(targets), 0.01, seed=112)
        model, history = cnn.fit(windows, targets * cnn.MS, np.ones(len(targets)), epochs=150)
        self.assertTrue(np.isfinite(history).all())
        self.assertLess(history[-1], history[0])
        np.testing.assert_allclose(cnn.predict_offsets(model, windows), targets, rtol=0, atol=2)

    def test_bundle_validation_and_exact_prediction_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            manifest, markers = make_demo(folder / "data")
            original = manifest.parent / "A.mseed"
            manifest.unlink()
            markers.unlink()
            model = cnn.TimingCNN()
            path = folder / "model"
            cnn.save_picker(model, path)
            with self.assertRaises(FileExistsError):
                cnn.save_picker(model, path)
            with self.assertRaisesRegex(ValueError, "allow_demo"):
                cnn.load_picker(path)

            waveform = pulse_windows([0], [70], 0.01, seed=112)
            state = load_file(str(path / "weights.safetensors"))
            for name, value in model.state_dict().items():
                torch.testing.assert_close(value, state[name], rtol=0, atol=0)
            classical = cnn.load_picker().predict(original)
            self.assertGreater(len(classical), 0)
            self.assertTrue(classical.cnn_ns.isna().all())
            self.assertTrue((classical.utc_ns == classical.classical_ns).all())
            before = cnn.Picker(model.eval(), "in-memory").predict(original)
            picker = cnn.load_picker(path, allow_demo=True)
            after = picker.predict(original)
            self.assertTrue(after.cnn_ns.notna().any())
            pd.testing.assert_frame_equal(before.drop(columns="model_id"), after.drop(columns="model_id"))
            pd.testing.assert_frame_equal(after, cnn.load_picker(path, allow_demo=True).predict(original))
            self.assertEqual(cnn.predict_offsets(model, waveform), cnn.predict_offsets(picker.model, waveform))

            config = path / "config.json"
            meta = json.loads(config.read_text())
            config.write_text(json.dumps({**meta, "architecture": "unknown"}))
            with self.assertRaisesRegex(ValueError, "incompatible"):
                cnn.load_picker(path, allow_demo=True)
            config.write_text(json.dumps(meta))
            weights = path / "weights.safetensors"
            with weights.open("ab") as stream:
                stream.write(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum"):
                cnn.load_picker(path, allow_demo=True)
            weights.unlink()
            with self.assertRaises(FileNotFoundError):
                cnn.load_picker(path, allow_demo=True)

    def test_offset_pair_uses_original_file_indices_and_quiet_trace_stays_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            manifest, _ = make_demo(folder)
            original = manifest.parent / "A.mseed"
            calibration = folder / "offset.mseed"
            trace, = read(str(original), format="MSEED")
            start = trace.stats.starttime.ns
            trace.stats.starttime = UTCDateTime(ns=start + 5 * cnn.MS)
            trace.stats.station = "CAL"
            trace.write(str(calibration), format="MSEED")
            picker = cnn.load_picker()
            paired = picker.predict(original, calibration=calibration, max_delay_ms=100)
            self.assertEqual(set(paired.role), {"original", "calibration"})
            self.assertTrue((paired.pair_status == "proposed_unverified").any())
            for role, start_ns in (("original", start), ("calibration", start + 5 * cnn.MS)):
                picks = paired[paired.role == role]
                self.assertEqual(picks.utc_ns.tolist(), (start_ns + picks.source_sample_index * cnn.MS).tolist())
            for _, picks in paired.dropna(subset="pair_id").groupby("pair_id"):
                pair = picks.set_index("role")
                lag = pair.loc["original", "utc_ns"] - pair.loc["calibration", "utc_ns"]
                self.assertEqual(pair.lag_ns.tolist(), [lag, lag])
            trace.data = np.zeros_like(trace.data)
            quiet = folder / "quiet.mseed"
            trace.write(str(quiet), format="MSEED")
            empty = picker.predict(quiet)
            self.assertTrue(empty.empty)
            self.assertEqual(str(empty.utc_ns.dtype), "Int64")


if __name__ == "__main__":
    unittest.main()
