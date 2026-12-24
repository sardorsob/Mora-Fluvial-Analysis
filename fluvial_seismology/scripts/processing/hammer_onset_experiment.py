"""Experimental onset controls for a native 1 kHz trigger window."""

import numpy as np

from .hammer_picker import Proposal


def local_aic_offset(window: np.ndarray) -> int | None:
    """Propose a bounded variance change only when local energy confirms it."""
    wave = np.asarray(window, dtype=np.float64)
    if wave.shape != (801,) or not np.isfinite(wave).all():
        return None
    wave = wave[200:600]
    wave = wave - np.median(wave[:40])
    prefix = np.r_[0.0, np.cumsum(wave)]
    energy = np.r_[0.0, np.cumsum(wave ** 2)]

    def variance(left, right):
        size = right - left
        mean = (prefix[right] - prefix[left]) / size
        return np.maximum((energy[right] - energy[left]) / size - mean ** 2, 1.0)

    splits = np.arange(40, 361)
    left = variance(0, splits)
    right = variance(splits, 400)
    near_before = variance(splits - 32, splits)
    near_after = variance(splits, splits + 32)
    supported = (right >= 2 * left) & (near_after >= 4 * near_before)
    if not supported.any():
        return None
    supported_splits = splits[supported]
    aic = splits * np.log(left) + (400 - splits) * np.log(right)
    return int(supported_splits[np.argmin(aic[supported])] - 200)


def corroborated_offsets(
    proposal: Proposal, cnn_ms: int | None, aic_ms: int | None,
) -> tuple[int, int] | None:
    """Return the two alternate offsets on a common, waveform-supported mask."""
    if proposal.status not in ("onset", "assisted_onset", "unresolved") or cnn_ms is None or aic_ms is None:
        return None
    if not (-200 <= cnn_ms <= 200 and -200 <= aic_ms <= 200):
        return None
    if abs(cnn_ms - aic_ms) > 8:
        return None
    classical_ms = proposal.sample - proposal.trigger
    if proposal.status != "unresolved" and abs(cnn_ms - classical_ms) < 15:
        return None
    return cnn_ms, aic_ms
