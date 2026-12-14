"""Synthetic checks for selective timing and the shared routing mask."""

from importlib.util import find_spec
import unittest

import numpy as np

from fluvial_seismology.scripts.processing.hammer_picker import Config, Proposal, suppress
from fluvial_seismology.scripts.processing.hammer_routing import gap_limit_ns, retime, route


class HammerRoutingTests(unittest.TestCase):
    def test_weighted_gap_uses_exact_boundary_and_absolute_offsets(self):
        self.assertEqual(gap_limit_ns([20, -10], [19, 1]), 10)  # Exactly 95% at 10 ns.
        self.assertEqual(gap_limit_ns([20, -10], [18, 1]), 20)  # Just below 95% there.
        self.assertEqual(gap_limit_ns([20, -10, 10], [19, 2, 2]), 10)
        limit = gap_limit_ns(np.array([0, 100]), np.array([1, 19]))
        self.assertIs(type(limit), int)
        self.assertEqual(limit, 0)

    def test_invalid_weighted_gap_inputs(self):
        invalid = (
            ([], []), ([1], []), ([], [1]), ([1.0], [1]), ([True], [1]),
            ([1], [0]), ([1], [-1]), ([1], [1.0]), ([1], [True]),
        )
        for offsets, multiplicities in invalid:
            with self.subTest(offsets=offsets, multiplicities=multiplicities):
                with self.assertRaises(ValueError):
                    gap_limit_ns(offsets, multiplicities)

    def test_route_requires_a_prediction_and_a_strict_gap(self):
        unresolved = Proposal(1000, 1000, "unresolved")
        early = Proposal(990, 1000, "onset")
        late = Proposal(1010, 1000, "onset")
        self.assertTrue(route(unresolved, 0))
        self.assertFalse(route(unresolved, None, limit_ns=0))
        for onset in (early, late):
            with self.subTest(onset=onset):
                self.assertFalse(route(onset, 0))
                self.assertFalse(route(onset, 0, limit_ns=10_000_000))
                self.assertTrue(route(onset, 0, limit_ns=9_999_999))
                self.assertFalse(route(onset, None, limit_ns=9_999_999))

    def test_constant_controls_share_the_cnn_routing_mask(self):
        proposals = [
            Proposal(1000, 1000, "unresolved", 2),
            Proposal(1080, 1100, "onset", 3),
            Proposal(1190, 1200, "onset", 4),
            Proposal(1300, 1300, "edge", 5),
            Proposal(1400, 1400, "flat_reference", 6),
            Proposal(1500, 1500, "unresolved", 7),
        ]
        predictions = [30, 30, 30, 30, 30, None]
        for constant_ms, expected in ((None, (1030, 1130)), (4, (1004, 1104)), (0, (1000, 1100))):
            with self.subTest(constant_ms=constant_ms):
                results = [retime(p, cnn_ms, limit_ns=10_000_000, constant_ms=constant_ms)
                           for p, cnn_ms in zip(proposals, predictions, strict=True)]
                self.assertEqual([p.sample for p in results], [*expected, 1190, 1300, 1400, 1500])
                self.assertEqual([(p.trigger, p.status, p.contrast) for p in results],
                                 [(p.trigger, p.status, p.contrast) for p in proposals])

    @unittest.skipUnless(all(find_spec(name) for name in ("torch", "obspy", "pandas", "safetensors")),
                         "Onset correction requires the optional CNN dependencies")
    def test_guarded_onset_correction_and_routed_fallback(self):
        near = Proposal(1195, 1000, "onset", 2)
        far = Proposal(800, 1000, "onset", 3)
        edge = Proposal(1000, 1000, "edge", 4)
        self.assertEqual(retime(near, 7, limit_ns=195_000_000, correction_ms=20).sample, 1200)
        self.assertEqual(retime(far, 7, limit_ns=195_000_000, correction_ms=20).sample, 1007)
        self.assertEqual(retime(far, 7, limit_ns=195_000_000, correction_ms=20, constant_ms=4).sample, 1004)
        self.assertIs(retime(near, None, limit_ns=195_000_000, correction_ms=20), near)
        self.assertIs(retime(near, 7, limit_ns=195_000_000), near)
        self.assertIs(retime(edge, 7, limit_ns=0, correction_ms=20, constant_ms=4), edge)

    def test_retiming_before_suppression_changes_neighbor_retention(self):
        first = Proposal(1000, 1000, "unresolved", 40)
        neighbor = Proposal(1999, 2000, "onset", 20)
        self.assertEqual(suppress([first, neighbor], Config()), [first])
        retimed = retime(first, -20)
        self.assertEqual(retimed.sample, 980)
        self.assertEqual(suppress([retimed, neighbor], Config()), [retimed, neighbor])
