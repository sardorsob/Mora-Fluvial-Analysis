"""Synthetic checks for the experimental first-motion network and loss."""

import unittest

try:
    import torch
except ModuleNotFoundError as error:
    if error.name != "torch":
        raise
    HAVE_TORCH = False
else:
    HAVE_TORCH = True
    from fluvial_seismology.scripts.processing.hammer_picker import Proposal
    from fluvial_seismology.scripts.processing.hammer_first_motion import (
        FirstMotionCNN,
        fit_first_motion,
        interval_loss,
        retime_hybrid,
    )


@unittest.skipUnless(HAVE_TORCH, "first-motion tests require the optional torch dependency")
class FirstMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addClassCleanup(torch.set_num_threads, torch.get_num_threads())
        cls.addClassCleanup(torch.set_rng_state, torch.get_rng_state())
        torch.set_num_threads(1)
        torch.manual_seed(11)

    def test_output_shape_and_backpropagation(self):
        for paired in (False, True):
            for allow_null in (False, True):
                with self.subTest(paired=paired, allow_null=allow_null):
                    model = FirstMotionCNN(paired=paired, allow_null=allow_null)
                    raw = torch.zeros(2, 2 if paired else 1, 801)
                    raw[0, 0, 200] = 1
                    logits = model(raw)
                    self.assertEqual(logits.shape, (2, 402 if allow_null else 401))
                    self.assertTrue(torch.isfinite(logits).all())
                    targets = torch.tensor([0, 401 if allow_null else 400])
                    interval_loss(logits, targets, targets).mean().backward()
                    for parameter in model.parameters():
                        self.assertIsNotNone(parameter.grad)
                        self.assertTrue(torch.isfinite(parameter.grad).all())

    def test_wrong_input_geometry(self):
        for paired, channels, length in [(False, 2, 801), (True, 1, 801), (False, 1, 800)]:
            with self.assertRaisesRegex(ValueError, "expected"):
                FirstMotionCNN(paired=paired)(torch.zeros(1, channels, length))

    def test_invalid_interval_or_mixed_null(self):
        for classes, lo, hi in [
            (401, -1, 0), (401, 9, 8), (401, 401, 401), (402, 400, 401), (402, 401, 402),
        ]:
            with self.assertRaisesRegex(ValueError, "interval"):
                interval_loss(torch.zeros(1, classes), torch.tensor([lo]), torch.tensor([hi]))

    def test_normalization_is_per_receiver_and_uses_pretrigger_baseline(self):
        raw = torch.zeros(1, 2, 801)
        raw[0, 0, :100] = 2
        raw[0, 0, 400] = 5
        raw[0, 1, 403] = -2
        expected = raw.clone()
        expected[:, 0] = (raw[:, 0] - 1) / 4
        expected[:, 1] = raw[:, 1] / 2
        model = FirstMotionCNN(paired=True)
        features = model.encoder(expected.reshape(2, 1, 801))
        aligned = features.reshape(1, 32, 801)[:, :, 200:601]
        target = model.time_head(aligned).squeeze(1)
        torch.testing.assert_close(model(raw), target)
        torch.testing.assert_close(model(raw * 4 + 3), target)

    def test_center_crop_retains_native_sample_indices(self):
        model = FirstMotionCNN()
        # Route one positive sample through the center tap of every kernel.
        with torch.no_grad():
            for layer in model.modules(self):
                if isinstance(layer, torch.nn.Conv1d):
                    layer.weight.zero_()
                    layer.bias.zero_()
                    layer.weight[0, 0, layer.kernel_size[0] // 2] = 1
        raw = torch.zeros(3, 1, 801)
        raw[0, 0, 200] = raw[1, 0, 400] = raw[2, 0, 600] = 1
        torch.testing.assert_close(model(raw).argmax(dim=1), torch.tensor([0, 200, 400]))

    def test_interval_probability_includes_endpoints_and_competes_with_null(self):
        logits = torch.zeros(3, 402, dtype=torch.float64)
        logits[0, 0] = 2
        logits[1, 400] = 5
        logits[2, 401] = 8
        lo = torch.tensor([0, 397, 401])
        hi = torch.tensor([2, 400, 401])
        mass = torch.stack([row[a:b + 1].sum() for row, a, b in zip(logits.softmax(1), lo, hi, strict=True)])
        torch.testing.assert_close(interval_loss(logits, lo, hi), -mass.log())

    def test_single_sample_intervals_match_cross_entropy_even_in_the_tail(self):
        logits = torch.zeros(2, 401)
        logits[:, 200] = 10_000
        target = torch.tensor([0, 400])
        expected = torch.nn.functional.cross_entropy(logits, target, reduction="none")
        torch.testing.assert_close(interval_loss(logits, target, target), expected)

    def test_short_fit_respects_edges_and_reviewed_null(self):
        raw = torch.randn(4, 2, 881)
        lo, hi = torch.tensor([0, 396, 200, 401]), torch.tensor([3, 400, 200, 401])
        model, loss = fit_first_motion(raw, lo, hi, torch.ones(4), epochs=2, allow_null=True)
        self.assertEqual(len(loss), 2)
        self.assertFalse(model.training)
        self.assertEqual(model(raw[:, :, 40:-40]).shape, (4, 402))
        with self.assertRaises(ValueError):
            fit_first_motion(raw, lo, hi, torch.ones(4))

    def test_reject_unsupported_supervision(self):
        raw = torch.randn(3, 1, 881)
        y = torch.full((3,), 200)
        with self.assertRaises(ValueError):
            fit_first_motion(raw, y, y, torch.ones(3), allow_null=True)
        with self.assertRaises(ValueError):
            fit_first_motion(raw, y, y + 11, torch.ones(3))
        with self.assertRaises(ValueError):
            fit_first_motion(raw, y, y, torch.zeros(3))

    def test_hybrid_uses_same_selection_for_both_timers(self):
        from unittest.mock import Mock, patch

        statuses = ["onset", "assisted_onset", "unresolved", "edge", "onset", "onset", "onset"]
        proposals = [Proposal(350, 400, status, 17.0) for status in statuses]
        windows = torch.randn(len(proposals), 1, 801)
        scores = torch.zeros(len(proposals), 402)
        scores[:4, 240] = 30
        scores[4, 401] = 30  # a reviewed absence class
        scores[5, 270] = 30  # disagrees with AIC
        # The final row has no concentrated peak.
        model = Mock(return_value=scores)
        with patch("fluvial_seismology.scripts.processing.hammer_first_motion.local_aic_offset", return_value=43):
            cnn = retime_hybrid(proposals, windows, [model])
            control = retime_hybrid(proposals, windows, [model], timer="aic")
        self.assertEqual([p.sample for p in cnn], [440] * 3 + [350] * 4)
        self.assertEqual([p.sample for p in control], [443] * 3 + [350] * 4)
        self.assertEqual([p.sample for p in proposals], [350] * 7)
        self.assertEqual(cnn[1].status, "assisted_onset")

    def test_hybrid_rejects_misalignment_and_requires_explicit_models(self):
        p = [Proposal(400, 400, "onset")]
        with self.assertRaises(ValueError):
            retime_hybrid(p, torch.zeros(2, 1, 801), [FirstMotionCNN()])
        with self.assertRaises(ValueError):
            retime_hybrid(p, torch.zeros(1, 1, 801), [])
