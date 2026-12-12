"""Regression checks on synthetic data. No park inputs are required."""
import unittest
from unittest.mock import patch

import numpy as np

from fluvial_seismology.scripts.processing.hammer_picker import Config, Proposal, pick, refine


class RefinementTests(unittest.TestCase):
    def setUp(self):
        self.x = np.tile([1., -1.], 1000)

    def test_weak_first_motion_precedes_dominant_pulse(self):
        self.x[949] = 50  # isolated spike
        self.x[981:988] = 6
        self.x[1010:1050] = -100
        self.assertEqual(refine(self.x, 1000, Config()), Proposal(981, 1000, "onset"))

    def test_filter_trigger_can_precede_the_onset(self):
        self.x[1060:1080] = 100
        self.assertEqual(refine(self.x, 1000, Config()).sample, 1060)

    def test_low_contrast_and_unresolved_windows(self):
        self.assertIsNone(refine(self.x, 1000, Config()))
        self.assertEqual(refine(self.x, 1920, Config()).status, "edge")
        self.assertEqual(refine(self.x * 0, 1000, Config()).status, "flat_reference")
        self.x[1000] = 500
        self.assertEqual(refine(self.x, 1000, Config()).status, "unresolved")

    def test_weak_excursion_requires_confirmation_in_the_next_twelve_samples(self):
        cfg = Config(onset_sigma=2, confirmation_sigma=5)
        self.x[910:915] = 3
        self.x[971:974] = -3
        self.x[982:1030] = 100
        self.assertEqual(refine(self.x, 1000, cfg).sample, 971)
        self.x[982] = 1
        self.assertEqual(refine(self.x, 1000, cfg).sample, 983)

    def test_invalid_config(self):
        for kw in (dict(sta_ms=0), dict(sta_ms=20.5), dict(spacing_ms=100),
                   dict(low_hz=-1), dict(high_hz=500), dict(lta_ms=20),
                   dict(trigger_on=50), dict(min_contrast=float("nan")),
                   dict(onset_sigma=False), dict(trigger_off=14),
                   dict(confirmation_sigma=-1), dict(rank_by_contrast=1)):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                Config(**kw)


class PickerTests(unittest.TestCase):
    def setUp(self):
        try:
            from obspy import Trace
        except ModuleNotFoundError:
            self.skipTest("requires ObsPy")
        self.trace = Trace(np.random.default_rng(402).normal(size=8000),
                           header={"sampling_rate": 1000})

    def test_does_not_mutate_or_group_in_fives(self):
        for i in (2000, 5000):
            self.trace.data[i:i + 100] += 100 * np.sin(2 * np.pi * .05 * np.arange(100))
        before = self.trace.data.copy()
        result = pick(self.trace)
        self.assertEqual(len(result), 2)
        np.testing.assert_allclose([p.sample for p in result], [2000, 5000], atol=3)
        np.testing.assert_array_equal(self.trace.data, before)

    def test_weak_trigger_cannot_mask_a_stronger_arrival(self):
        self.trace.data[:] = np.tile([1., -1.], 4000)
        self.trace.data[2000:2100] = 40
        self.trace.data[2600:2700] = 100
        self.trace.data[3600:3700] = 50
        self.trace.data[4601:4701] = 60
        with patch("obspy.signal.trigger.trigger_onset",
                   return_value=[(1800, 1900), (2000, 2100), (2600, 2700),
                                 (3600, 3700), (4601, 4701)]):
            cfg = Config(rank_by_contrast=True)
            self.assertEqual([p.sample for p in pick(self.trace, cfg)], [2600, 4601])
            legacy = Config(rank_by_contrast=False)
            self.assertEqual([p.sample for p in pick(self.trace, legacy)], [3600, 4601])

    def test_reject_invalid_input(self):
        tr = self.trace
        with self.assertRaises(ValueError):
            pick(tr.slice(endtime=tr.stats.starttime + .3))
        tr.stats.sampling_rate = 200
        with self.assertRaises(ValueError):
            pick(tr)
        tr.stats.sampling_rate = 1000
        tr.data[42] = np.nan
        with self.assertRaises(ValueError):
            pick(tr)
        tr.data = np.ma.masked_invalid(tr.data)
        with self.assertRaises(ValueError):
            pick(tr)
        tr.data = np.zeros(8000)
        self.assertEqual(pick(tr), [])
