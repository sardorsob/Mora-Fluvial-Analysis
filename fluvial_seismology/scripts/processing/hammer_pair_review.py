"""Attach pair CNN review scores to local MiniSEED hammer proposals."""

from pathlib import Path

from .hammer_assist import pick_assisted
from .hammer_pair_cnn import score_traces
from .hammer_pairs import NS_PER_SAMPLE, _associate, _read_source, _rows, _trim_shared

GUARD_SAMPLES = 3000
PAIR_DELAY_NS = 100 * NS_PER_SAMPLE


def score_recordings(model, original, calibration):
    """Score timestamp groups in the guarded shared interval of two recordings."""
    original_trace, original_sha = _read_source(Path(original))
    calibration_trace, calibration_sha = _read_source(Path(calibration))
    (first, second), offsets = _trim_shared(original_trace, calibration_trace)
    proposals = pick_assisted(first, second)
    upper = len(first) - GUARD_SAMPLES
    first_rows, second_rows = (
        _rows(role, trace, offset, checksum,
              [p for p in picked if GUARD_SAMPLES <= p.sample < upper])
        for role, trace, offset, checksum, picked in zip(
            ("original", "calibration"), (first, second), offsets,
            (original_sha, calibration_sha), proposals, strict=True,
        )
    )
    _associate(first_rows, second_rows, PAIR_DELAY_NS)

    rows = first_rows + second_rows
    groups: dict[int, list] = {}
    for index, row in enumerate(rows, 1):
        groups.setdefault(row["pair_id"] or -index, []).append(row)
    start = first.stats.starttime.ns
    centers = [
        # A pair's midpoint is exact or half a sample. Round the tie earlier.
        sum(row["utc_ns"] - start for row in group) // (NS_PER_SAMPLE * len(group))
        for group in groups.values()
    ]
    scores = score_traces(model, first, second, centers)
    for group, center, score in zip(groups.values(), centers, scores, strict=True):
        for row in group:
            row.update(center_ns=start + center * NS_PER_SAMPLE, score=float(score))
    return rows
