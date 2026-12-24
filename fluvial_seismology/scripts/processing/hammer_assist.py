"""Use independent onsets to review nearby weak triggers on a second receiver."""

from dataclasses import replace

from obspy import Trace

from . import hammer_picker as hp

EVIDENCE_MS = 100
MIN_ASSISTED_CONTRAST = 5


def _additions(trace, baseline, peer_baseline, config):
    anchors = [
        proposal.sample for proposal in peer_baseline
        if proposal.status == "onset"
        and all(abs(proposal.sample - local.sample) > EVIDENCE_MS for local in baseline)
    ]
    if not anchors:
        return []

    weak_config = replace(config, min_contrast=MIN_ASSISTED_CONTRAST)
    candidates = []
    for trigger in hp.triggers(trace, weak_config):
        candidate = hp.refine(trace.data, trigger, weak_config)
        if (
            candidate is not None
            and candidate.status == "onset"
            and MIN_ASSISTED_CONTRAST <= candidate.contrast < config.min_contrast
            and all(abs(candidate.sample - local.sample) > config.spacing_ms for local in baseline)
        ):
            candidates.append(candidate)

    selected = []
    for anchor in anchors:
        nearby = (p for p in candidates if abs(p.sample - anchor) <= EVIDENCE_MS)
        winner = min(nearby, key=lambda p: (-p.contrast, p.trigger), default=None)
        if winner is not None:
            selected.append(replace(winner, status="assisted_onset"))
    return hp.suppress(sorted(selected, key=lambda p: p.trigger), config)


def pick_assisted(original: Trace, calibration: Trace) -> tuple[list[hp.Proposal], list[hp.Proposal]]:
    """Return independent and assisted proposals on two shared 1 kHz sample grids."""
    if original.id == calibration.id:
        raise ValueError("receiver assistance needs distinct embedded channel IDs")
    if original.stats.starttime.ns != calibration.stats.starttime.ns or len(original) != len(calibration):
        raise ValueError("receiver assistance requires aligned traces with the same start and length")

    config = hp.Config()
    original_baseline = hp.pick(original, config)
    calibration_baseline = hp.pick(calibration, config)
    original_additions = _additions(original, original_baseline, calibration_baseline, config)
    calibration_additions = _additions(calibration, calibration_baseline, original_baseline, config)
    return (
        sorted(original_baseline + original_additions, key=lambda p: (p.sample, p.trigger)),
        sorted(calibration_baseline + calibration_additions, key=lambda p: (p.sample, p.trigger)),
    )
