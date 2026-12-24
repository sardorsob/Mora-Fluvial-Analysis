"""Synthetic checks for the pair classifier and its public interfaces."""

from pathlib import Path
import tempfile
import unittest

import numpy as np

try:
    import torch
    from obspy import Trace, UTCDateTime
    from safetensors.torch import save_file
except ModuleNotFoundError as error:
    if error.name not in {"torch", "obspy", "safetensors"}:
        raise
    HAVE_CNN = False
else:
    from fluvial_seismology.scripts.processing import hammer_pair_cnn as cnn

    HAVE_CNN = True


@unittest.skipUnless(HAVE_CNN, "Pair CNN tests require torch, ObsPy, and safetensors")
class PairCNNTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)

    def test_strength_and_scores_for_known_ratios_and_swapped_receivers(self):
        windows = np.zeros((3, 2, 801), dtype=np.float32)
        windows[0, :, :200] = np.tile([-1, 1], 100)
        windows[0, 0, 300:660] = 4
        windows[0, 1, 300:660] = -9
        windows[1] = 5
        windows[2, :, 400:500] = 8
        model = cnn.PairCNN().eval()
        logits = model(torch.from_numpy(windows))
        self.assertEqual(logits.shape, (3,))
        self.assertTrue(torch.isfinite(logits).all())
        strengths = cnn.strength(windows)
        self.assertAlmostEqual(strengths[0], 6)
        self.assertEqual(strengths[1], 0)
        self.assertTrue(np.isfinite(strengths).all())
        scores = cnn.predict_scores(model, windows)
        np.testing.assert_array_equal(scores, cnn.predict_scores(model, windows[:, ::-1]))
        self.assertTrue(np.all((scores > 0) & (scores < 1)))

    def test_empty_scores_and_trace_edges(self):
        model = cnn.PairCNN().eval()
        empty = np.empty((0, 2, 801), dtype=np.float32)
        self.assertEqual(cnn.strength(empty).shape, (0,))
        self.assertEqual(cnn.predict_scores(model, empty).shape, (0,))

        rng = np.random.default_rng(7)
        first = Trace(rng.normal(size=900).astype(np.float32),
                      header={"station": "A", "sampling_rate": 1000})
        second = first.copy()
        second.stats.station = "B"
        second.data[400:440] *= 4
        windows = np.stack((first.data, second.data))
        expected = cnn.predict_scores(model, np.stack((windows[:, :801], windows[:, -801:])))
        np.testing.assert_array_equal(cnn.score_traces(model, first, second, [400, 499]), expected)
        np.testing.assert_array_equal(cnn.score_traces(model, second, first, [400, 499]), expected)
        self.assertEqual(cnn.score_traces(model, first, second, []).shape, (0,))
        for centers in ([399], [500], [400.5], [False], [[400]]):
            with self.subTest(centers=centers), self.assertRaises(ValueError):
                cnn.score_traces(model, first, second, centers)
        third = second.copy()
        third.stats.starttime = UTCDateTime(ns=1)
        with self.assertRaisesRegex(ValueError, "aligned"):
            cnn.score_traces(model, first, third, [400])
        third = second.copy()
        third.data = np.ma.array(third.data, mask=False)
        third.data[0] = np.ma.masked
        with self.assertRaisesRegex(ValueError, "continuous"):
            cnn.score_traces(model, first, third, [499])

    def test_rejects_invalid_waveforms_and_labels(self):
        model = cnn.PairCNN()
        windows = np.zeros((2, 2, 801), dtype=np.float32)
        nonfinite = windows.copy()
        nonfinite[0, 0, 0] = np.nan
        masked = np.ma.array(windows, mask=False)
        masked[0, 0, 0] = np.ma.masked
        for invalid in (windows[:, :1], windows[..., 1:], nonfinite, masked, windows.astype(complex)):
            with self.subTest(shape=np.shape(invalid)), self.assertRaises(ValueError):
                cnn.predict_scores(model, invalid)
        for labels in ([0], [1, 1], [0, 0], [0, 2], [0, np.nan], np.array([[0, 1]])):
            with self.subTest(labels=labels), self.assertRaisesRegex(ValueError, "binary label"):
                cnn.fit(windows, labels)
        with self.assertRaisesRegex(ValueError, "positive integer"):
            cnn.fit(windows, [0, 1], epochs=0)
        with self.assertRaisesRegex(ValueError, "float32"):
            model(torch.from_numpy(windows).double())

    def test_seeded_training_learns_separable_windows(self):
        rng = np.random.default_rng(13)
        windows = rng.normal(0, .05, (128, 2, 801)).astype(np.float32)
        labels = np.repeat([0, 1], [80, 48])
        burst = np.sin(np.arange(60) * .31).astype(np.float32)
        windows[labels == 1, 0, 400:460] += burst
        windows[labels == 1, 1, 414:474] -= .7 * burst
        model, history = cnn.fit(windows, labels, seed=17, epochs=12)
        self.assertFalse(model.training)
        self.assertEqual(len(history), 12)
        self.assertLess(history[-1], history[0])
        scores = cnn.predict_scores(model, windows)
        self.assertGreater(scores[labels == 1].min(), scores[labels == 0].max())
        same_model, same_history = cnn.fit(windows, labels[::-1].copy()[::-1], seed=17, epochs=12)
        np.testing.assert_array_equal(history, same_history)
        np.testing.assert_array_equal(scores, cnn.predict_scores(same_model, windows))

    def test_safetensors_round_trip_and_overwrite_protection(self):
        model = cnn.PairCNN().eval()
        windows = np.random.default_rng(45).normal(size=(3, 2, 801)).astype(np.float32)
        scores = cnn.predict_scores(model, windows)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "pair.safetensors"
            cnn.save_model(model, path)
            original = path.read_bytes()
            loaded = cnn.load_model(path)
            self.assertFalse(loaded.training)
            np.testing.assert_array_equal(cnn.predict_scores(loaded, windows), scores)
            with self.assertRaises(FileExistsError):
                cnn.save_model(model, path)
            self.assertEqual(path.read_bytes(), original)
            incompatible = Path(folder) / "incompatible.safetensors"
            save_file(model.state_dict(), str(incompatible))
            with self.assertRaisesRegex(ValueError, "incompatible"):
                cnn.load_model(incompatible)
