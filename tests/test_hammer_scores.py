"""Hammer timing scorer checks using synthetic times."""

import unittest

import numpy as np

from fluvial_seismology.scripts.processing.hammer_scores import (
    eligible,
    match,
    score,
    weighted_mae_ms,
    weighted_median_ns,
)


EPOCH_NS = 1_700_000_000_000_000_001
MS = 1_000_000


class HammerScoreTests(unittest.TestCase):
    def test_inclusive_matching_and_earlier_tie(self):
        marks = EPOCH_NS + np.array([0, 500, 900, 1300]) * MS
        picks = EPOCH_NS + np.array([-100 * MS, 100 * MS, 600 * MS, 1000 * MS + 1])
        np.testing.assert_array_equal(match(marks, picks), [0, 2, -1, -1])

    def test_invalid_intervals_and_time_types(self):
        with self.assertRaisesRegex(ValueError, "disjoint"):
            match([0, 200 * MS], [])
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            match([0], [1, 1])
        with self.assertRaisesRegex(ValueError, "integer nanoseconds"):
            match([float(EPOCH_NS)], [])
        with self.assertRaises(ValueError):
            score([[]], [])

    def test_int64_extremes_do_not_wrap_into_a_match(self):
        np.testing.assert_array_equal(match([-(2**63), 2**63 - 1], [2**63 - 1]), [-1, 0])

    def test_score_and_tail_gate(self):
        y = EPOCH_NS + np.array([0, 400, 800, 1200]) * MS
        p = y + np.array([-30 * MS - 1, 30 * MS + 1, -30 * MS, 5 * MS])
        scored = score([y, [EPOCH_NS]], [p, []])
        self.assertEqual(scored["matched"], 4)
        self.assertEqual(scored["missed"], 1)
        self.assertEqual(scored["within5"], 1)
        self.assertEqual(scored["tail"], 2)
        self.assertEqual(scored["channels"][0]["early"], 1)
        self.assertEqual(scored["channels"][0]["late"], 1)
        self.assertAlmostEqual(scored["loss"], 14.5)
        better = score([y, [EPOCH_NS]], [y, []])
        self.assertTrue(eligible(better, scored))
        self.assertFalse(eligible(dict(better, tail=3), scored))
        self.assertFalse(eligible(dict(better, loss=scored["loss"] - 0.99), scored))

    def test_guarded_empty_receivers(self):
        metrics = score([[], [EPOCH_NS]], [[EPOCH_NS], []])
        self.assertEqual(metrics["unmatched"], 1)
        self.assertEqual(metrics["missed"], 1)
        self.assertIsNone(metrics["median"])
        self.assertIsNone(metrics["bias"])
        self.assertIsNone(score([], [])["p90"])

    def test_weighted_median_keeps_ns_and_breaks_ties_lower(self):
        median = weighted_median_ns(
            [EPOCH_NS + 10, EPOCH_NS, EPOCH_NS + 1, EPOCH_NS + 2],
            [1, 1 / 3, 1 / 3, 1 / 3],
        )
        self.assertIs(type(median), int)
        self.assertEqual(median, EPOCH_NS + 2)
        self.assertEqual(weighted_median_ns([2, 1], [3, 1]), 2)

    def test_weighted_mae_counts_each_mark_once(self):
        self.assertEqual(weighted_mae_ms([-MS, MS, 3 * MS], [0.5, 0.5, 1]), 2)
        with self.assertRaisesRegex(ValueError, "positive weights"):
            weighted_mae_ms([MS], [0])


if __name__ == "__main__":
    unittest.main()
