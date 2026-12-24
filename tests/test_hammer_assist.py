"""Receiver-assisted hammer proposals on aligned traces and MiniSEED exports."""

import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

from fluvial_seismology.scripts.processing import hammer_picker as hp

try:
    from obspy import Trace, UTCDateTime
except ModuleNotFoundError as error:
    if error.name != "obspy":
        raise
    HAVE_OBSPY = False
else:
    HAVE_OBSPY = True

START_NS = 1_764_000_000_000_123_000
MS = 1_000_000


def waveform(station, events=(), *, start=START_NS, length=8000, rate=1000):
    trace = Trace(
        np.random.default_rng(402).integers(-3, 4, length, dtype=np.int32),
        header={
            "station": station,
            "channel": "GPZ",
            "starttime": UTCDateTime(ns=start),
            "sampling_rate": rate,
        },
    )
    pulse = np.sin(2 * np.pi * .05 * np.arange(100))
    for first, amplitude in events:
        trace.data[first:first + len(pulse)] = (amplitude * pulse).astype(np.int32)
    return trace


@unittest.skipUnless(HAVE_OBSPY, "ObsPy is required for hammer picking")
class HammerAssistTests(unittest.TestCase):
    def pick_fixture(self, baseline, anchors, weak):
        # Feed exact refined values to isolate admission and suppression thresholds.
        from fluvial_seismology.scripts.processing.hammer_assist import pick_assisted

        original, calibration = waveform("ORIG"), waveform("CAL")
        proposals = {p.trigger: p for p in weak}
        with (
            patch.object(hp, "pick", side_effect=[baseline, anchors]),
            patch.object(hp, "triggers", side_effect=lambda trace, _: sorted(proposals)
                         if trace is original else []),
            patch.object(hp, "refine", side_effect=lambda _, trigger, __: proposals[trigger]),
        ):
            return pick_assisted(original, calibration)[0]

    def test_weak_waveform_is_added_and_baseline_is_preserved_in_either_direction(self):
        from fluvial_seismology.scripts.processing.hammer_assist import pick_assisted

        original = waveform("ORIG", [(2000, 300), (5000, 30)])
        calibration = waveform("CAL", [(2004, 30), (5004, 300)])
        original_baseline, calibration_baseline = hp.pick(original), hp.pick(calibration)
        self.assertEqual([p.sample for p in original_baseline], [2001])
        self.assertEqual([p.sample for p in calibration_baseline], [5005])

        left, right = pick_assisted(original, calibration)
        self.assertEqual(
            [(p.sample, p.status) for p in left], [(2001, "onset"), (5001, "assisted_onset")]
        )
        self.assertEqual(
            [(p.sample, p.status) for p in right], [(2005, "assisted_onset"), (5005, "onset")]
        )
        for actual, expected in ((left[0], original_baseline[0]), (right[1], calibration_baseline[0])):
            self.assertEqual(actual, expected)
            self.assertEqual(actual.contrast, expected.contrast)
        swapped = pick_assisted(calibration, original)
        self.assertEqual(swapped, (right, left))

    def test_exact_evidence_and_contrast_limits(self):
        for delay, contrast, status, anchor_status, accepted in (
            (-100, 5, "onset", "onset", True),
            (100, 13.99, "onset", "onset", True),
            (-101, 8, "onset", "onset", False),
            (101, 8, "onset", "onset", False),
            (0, 4.99, "onset", "onset", False),
            (0, 14, "onset", "onset", False),
            (0, 8, "unresolved", "onset", False),
            (0, 8, "edge", "onset", False),
            (0, 8, "flat_reference", "onset", False),
            (0, 8, "onset", "unresolved", False),
        ):
            with self.subTest(delay=delay, contrast=contrast, status=status, anchor=anchor_status):
                anchor = hp.Proposal(4000, 4039, anchor_status, 20)
                weak = hp.Proposal(4000 + delay, 4070, status, contrast)
                proposals = self.pick_fixture([], [anchor], [weak])
                if accepted:
                    self.assertEqual(len(proposals), 1)
                    self.assertEqual(
                        (proposals[0].sample, proposals[0].trigger, proposals[0].status, proposals[0].contrast),
                        (weak.sample, weak.trigger, "assisted_onset", contrast),
                    )
                else:
                    self.assertEqual(proposals, [])

    def test_preserves_baseline_even_when_an_added_candidate_is_stronger(self):
        anchor = hp.Proposal(4000, 4002, "onset", 20)
        weak = hp.Proposal(4001, 4006, "onset", 12)
        for baseline_sample, accepted in ((3900, False), (5001, False), (5002, True)):
            with self.subTest(baseline_sample=baseline_sample):
                baseline = hp.Proposal(baseline_sample, baseline_sample, "edge")
                proposals = self.pick_fixture([baseline], [anchor], [weak])
                self.assertEqual(proposals[-1], baseline)
                self.assertEqual([p.sample for p in proposals[:-1]], [4001] if accepted else [])

    def test_admits_one_per_anchor_and_applies_spacing_between_additions(self):
        anchors = [hp.Proposal(sample, sample + 8, "onset", 20) for sample in (2000, 3090, 5000)]
        weak = [
            hp.Proposal(2001, 2011, "onset", 10),
            hp.Proposal(2095, 2111, "onset", 11),
            hp.Proposal(3095, 3100, "onset", 12),
            hp.Proposal(4998, 5014, "onset", 8),
            hp.Proposal(4999, 5013, "onset", 8),
        ]
        proposals = self.pick_fixture([], anchors, weak)
        self.assertEqual([(p.sample, p.trigger) for p in proposals], [(3095, 3100), (4999, 5013)])

    def test_weak_only_event_cannot_seed_an_addition(self):
        from fluvial_seismology.scripts.processing.hammer_assist import pick_assisted

        original = waveform("ORIG", [(2000, 300), (5000, 30)])
        calibration = waveform("CAL", [(5004, 30)])
        self.assertEqual(pick_assisted(original, calibration), (hp.pick(original), []))

    def test_rejects_unsupported_traces_and_configuration(self):
        from fluvial_seismology.scripts.processing.hammer_assist import pick_assisted
        from fluvial_seismology.scripts.processing.hammer_pairs import pick_recordings

        original = waveform("ORIG")
        nonfinite = waveform("CAL")
        nonfinite.data = nonfinite.data.astype(float)
        nonfinite.data[4000] = np.nan
        masked = waveform("CAL")
        masked.data = np.ma.array(masked.data, mask=False)
        masked.data[4000] = np.ma.masked
        for calibration, message in (
            (waveform("ORIG"), "distinct embedded channel IDs"),
            (waveform("CAL", start=START_NS + 1), "same start and length"),
            (waveform("CAL", length=7999), "same start and length"),
            (waveform("CAL", rate=500), "1000 Hz"),
            (nonfinite, "continuous, finite"),
            (masked, "continuous, finite"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                pick_assisted(original, calibration)

        rules = "two recordings and the default picker configuration"
        with self.assertRaisesRegex(ValueError, rules):
            pick_recordings("original.mseed", receiver_assist=True)
        with self.assertRaisesRegex(ValueError, rules):
            pick_recordings("original.mseed", "calibration.mseed",
                            config=hp.Config(min_contrast=13), receiver_assist=True)

    def test_cli_enables_assistance_independently_of_pairing_delay(self):
        from fluvial_seismology.scripts.processing import hammer_pairs as pairs

        original = waveform("ORIG", [(2000, 300), (5000, 300)])
        calibration = waveform("CAL", [(2025, 30), (5100, 30)], start=START_NS + 5 * MS)
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            first, second = directory / "original.mseed", directory / "calibration.mseed"
            original.write(str(first), format="MSEED")
            calibration.write(str(second), format="MSEED")
            common = [str(first), str(second)]
            outputs = {}
            for name, options in (
                ("default", []),
                ("no_pairing", ["--receiver-assist"]),
                ("narrow_pairing", ["--receiver-assist", "--max-delay-ms", "10"]),
                ("wide_pairing", ["--receiver-assist", "--max-delay-ms", "150"]),
            ):
                output = directory / f"{name}.csv"
                pairs.main([*common, str(output), *options])
                with output.open(newline="") as stream:
                    reader = csv.DictReader(stream)
                    self.assertEqual(tuple(reader.fieldnames), pairs.FIELDS)
                    outputs[name] = list(reader)

            independent = outputs["default"]
            self.assertEqual(len(independent), 2)
            self.assertEqual(outputs["no_pairing"][:2], independent)
            self.assertEqual(len(outputs["no_pairing"]), 3)
            assisted = outputs["no_pairing"][2]
            self.assertEqual(assisted["refinement_status"], "assisted_onset")
            self.assertEqual(assisted["trace_id"], calibration.id)
            self.assertEqual(assisted["source_sample_index"], "2026")
            self.assertEqual(assisted["utc_ns"], str(START_NS + 2031 * MS))
            self.assertEqual(outputs["narrow_pairing"][2]["pair_status"], "no_neighbor")
            self.assertEqual(len(outputs["wide_pairing"]), 3)
            self.assertEqual(outputs["wide_pairing"][2]["pair_status"], "proposed_unverified")
            self.assertEqual(outputs["wide_pairing"][2]["lag_ns"], str(-30 * MS))


if __name__ == "__main__":
    unittest.main()
