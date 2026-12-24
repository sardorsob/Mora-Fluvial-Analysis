import unittest

import numpy as np

from fluvial_seismology.scripts.processing.hammer_onset_experiment import (
    corroborated_offsets, local_aic_offset,
)
from fluvial_seismology.scripts.processing.hammer_picker import Proposal


class OnsetExperimentTest(unittest.TestCase):
    def test_change_point_detects_known_variance_jump(self):
        rng = np.random.default_rng(92)
        x = rng.normal(0, 1, 801)
        x[440:] *= 12
        self.assertLessEqual(abs(local_aic_offset(x) - 40), 5)

    def test_invalid_windows_and_flat_noise_abstain(self):
        self.assertIsNone(local_aic_offset(np.ones(801)))
        self.assertIsNone(local_aic_offset(np.ones(800)))
        x = np.ones(801)
        x[50] = np.nan
        self.assertIsNone(local_aic_offset(x))

    def test_cnn_and_aic_need_large_disagreement_and_agreement_with_each_other(self):
        classical = Proposal(350, 400, "onset", 99)
        self.assertEqual(corroborated_offsets(classical, 40, 43), (40, 43))
        self.assertIsNone(corroborated_offsets(classical, 40, 60))
        self.assertIsNone(corroborated_offsets(classical, -40, -42))
        self.assertIsNone(corroborated_offsets(classical, 40, None))
        self.assertIsNone(corroborated_offsets(classical, None, 40))

    def test_only_eligible_candidates_can_move(self):
        for status in ("edge", "flat_reference", "rejected"):
            self.assertIsNone(corroborated_offsets(Proposal(400, 400, status), 40, 40))
        unresolved = Proposal(400, 400, "unresolved")
        self.assertEqual(corroborated_offsets(unresolved, 6, 5), (6, 5))
        self.assertIsNone(corroborated_offsets(unresolved, 201, 200))
