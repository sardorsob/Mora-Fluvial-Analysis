"""Synthetic checks for the isolated hammer timing experiment arms."""

import math
import unittest

import numpy as np

try:
    import obspy
    import pandas
    import safetensors
    import torch
except ModuleNotFoundError as error:
    if error.name not in {"obspy", "pandas", "safetensors", "torch"}:
        raise
    HAVE_CNN = False
else:
    from fluvial_seismology.scripts.processing import hammer_cnn as baseline
    from fluvial_seismology.scripts.processing import hammer_cnn_variants as experiment

    HAVE_CNN = True


@unittest.skipUnless(HAVE_CNN, "requires optional hammer CNN dependencies")
class HammerCNNVariantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(torch.set_num_threads, torch.get_num_threads())
        torch.set_num_threads(1)

    def test_background_normalization_and_edge_offsets(self):
        class ReadNormalized(torch.nn.Module):
            def forward(self, x):
                expected = torch.tensor([[-32., 32., 1.], [-20., 20., 2.], [0., 0., 0.]])
                torch.testing.assert_close(x[:, 0, [200, 600, 400]], expected)
                return torch.stack((-x[0, 0, 200:601], x[1, 0, 200:601], x[2, 0, 200:601]))

        windows = np.full((3, 1, 801), 100, dtype=np.int32)
        windows[1, 0, :80:2] = 98
        windows[1, 0, 1:80:2] = 102
        windows[:2, 0, [200, 600]] = [60, 140]
        windows[:2, 0, 400] = [101, 104]
        picks = experiment.predict_variant(ReadNormalized(), windows, variant="background")
        self.assertEqual(picks, [-200, 200, None])
        self.assertTrue(all(type(pick) is int for pick in picks[:2]))

    def test_interval_point_fit_matches_original_fit(self):
        rng = np.random.default_rng(2)
        windows = rng.normal(size=(4, 1, 801)).astype(np.float32)
        offsets = np.array([-200_000_000, -500_000, 500_000, 200_000_000])
        bounds = np.array([[-200, -200], [-1, -1], [0, 0], [200, 200]])
        weights = [1., 2., 0.5, 1.]
        original, reference = baseline.fit(windows, offsets, weights, seed=11, epochs=2)
        model, history = experiment.fit_variant(
            windows, offsets, weights, variant="interval", seed=11, epochs=2, interval_bounds=bounds,
        )
        np.testing.assert_allclose(history, reference, rtol=1e-7)
        for name, parameter in model.state_dict().items():
            torch.testing.assert_close(parameter, original.state_dict()[name])
        self.assertEqual(
            experiment.predict_variant(model, windows, variant="interval"),
            baseline.predict_offsets(original, windows),
        )

    def test_interval_loss_counts_both_endpoints_and_weights_rows(self):
        windows = np.random.default_rng(7).normal(size=(2, 1, 801)).astype(np.float32)
        offsets = np.array([-200_000_000, 200_000_000])
        weights = [1., 3.]
        torch.manual_seed(11)
        with torch.no_grad():
            probabilities = baseline.TimingCNN()(baseline.normalize(windows)).softmax(dim=1)
        left = float(probabilities[0, 0] + probabilities[0, 1])
        right = float(probabilities[1, 398] + probabilities[1, 399] + probabilities[1, 400])
        expected = -(math.log(left) + 3 * math.log(right)) / 4
        _, history = experiment.fit_variant(
            windows, offsets, weights, variant="interval", seed=11, epochs=1,
            interval_bounds=np.array([[-200, -199], [198, 200]]),
        )
        self.assertAlmostEqual(history[0], expected, places=6)

    def test_multiscale_keeps_native_alignment_and_context_inside_window(self):
        model = experiment.make_model("multiscale").eval()
        impulse = torch.zeros(1, 1, 801)
        impulse[0, 0, 400] = 1
        shift = 7
        with torch.no_grad():
            for parameter in model.parameters():
                parameter.fill_(0.1)
            scores = model(impulse)
            shifted = model(torch.roll(impulse, shift, dims=-1))
            self.assertEqual(scores.shape, (1, 401))
            torch.testing.assert_close(scores[:, :-shift], shifted[:, shift:])

        # Positive weights and input keep all ReLUs active so the nonzero
        # input derivatives reveal the complete field for either edge logit.
        window = torch.ones(1, 1, 801, requires_grad=True)
        scores = model(window)
        for output_index, expected in ((0, torch.arange(26, 375)), (400, torch.arange(426, 775))):
            gradient, = torch.autograd.grad(scores[0, output_index], window, retain_graph=True)
            torch.testing.assert_close(gradient[0, 0].nonzero().flatten(), expected)

    def test_rejects_bad_intervals_and_out_of_support_points(self):
        window = np.arange(801).reshape(1, 1, 801)
        for bounds in (None, [[-1, 0.0]], [[-201, 0]], [[0, 201]], [[1, 2]], [[0, -1]], [-1, 0]):
            with self.subTest(bounds=bounds), self.assertRaisesRegex(ValueError, "interval bounds"):
                experiment.fit_variant(
                    window, [0], [1.], variant="interval", seed=11, epochs=1, interval_bounds=bounds,
                )
        for offset in (-200_000_001, 200_000_001):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, "offset"):
                experiment.fit_variant(window, [offset], [1.], variant="background", seed=11, epochs=1)
        with self.assertRaisesRegex(ValueError, "only accepted"):
            experiment.fit_variant(
                window, [0], [1.], variant="multiscale", seed=11, epochs=1, interval_bounds=[[0, 0]],
            )

    def test_smoke_fit_readback_and_invalid_windows(self):
        windows = np.zeros((3, 1, 801), dtype=np.float32)
        offsets = np.array([-70, 0, 70])
        windows[np.arange(3), 0, 400 + offsets] = 20.
        flat = np.full((1, 1, 801), 8.)
        nonfinite = flat.copy()
        nonfinite[0, 0, 500] = np.nan
        for variant in ("background", "interval", "multiscale"):
            kwargs = {"interval_bounds": np.stack((offsets, offsets), axis=1)} if variant == "interval" else {}
            with self.subTest(variant=variant):
                model, history = experiment.fit_variant(
                    windows, offsets * baseline.MS, [1., 1., 2.], variant=variant, seed=11, epochs=2, **kwargs,
                )
                self.assertFalse(model.training)
                self.assertEqual(len(history), 2)
                self.assertTrue(np.isfinite(history).all())
                restored = experiment.make_model(variant).eval()
                restored.load_state_dict(model.state_dict(), strict=True)
                picks = experiment.predict_variant(restored, np.concatenate((windows, flat)), variant=variant)
                self.assertEqual(picks[:-1], experiment.predict_variant(model, windows, variant=variant))
                self.assertTrue(all(type(pick) is int and -200 <= pick <= 200 for pick in picks[:-1]))
                self.assertIsNone(picks[-1])
                self.assertEqual(experiment.predict_variant(model, windows[:0], variant=variant), [])
                with self.assertRaisesRegex(ValueError, "finite"):
                    experiment.predict_variant(model, nonfinite, variant=variant)
                with self.assertRaisesRegex(ValueError, "801"):
                    experiment.predict_variant(model, windows[..., :800], variant=variant)
                with self.assertRaisesRegex(ValueError, "flat training window"):
                    experiment.fit_variant(flat, [0], [1.], variant=variant, seed=11, epochs=1)
                with self.assertRaisesRegex(ValueError, "positive finite weight"):
                    experiment.fit_variant(
                        windows, offsets * baseline.MS, [1., 0., 1.], variant=variant, seed=11, epochs=1, **kwargs,
                    )
