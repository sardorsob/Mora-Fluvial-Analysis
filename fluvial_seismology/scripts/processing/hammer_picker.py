"""Offline, single-receiver hammer proposals from continuous 1 kHz data."""

from dataclasses import dataclass
import math

import numpy as np


@dataclass(frozen=True)
class Config:
    """Times are integer samples (milliseconds at 1 kHz). Ratios are unitless."""

    low_hz: float = 15
    high_hz: float = 150
    sta_ms: int = 20
    lta_ms: int = 1000
    trigger_on: float = 12
    trigger_off: float = 6
    spacing_ms: int = 1000
    min_contrast: float = 10
    onset_sigma: float = 3

    def __post_init__(self):
        if not all(type(v) in (int, float) and math.isfinite(v) for v in vars(self).values()):
            raise ValueError("Picker settings must be finite numbers.")
        if not 0 < self.low_hz < self.high_hz < 500:
            raise ValueError("Require 0 < low_hz < high_hz < 500.")
        if not all(type(v) is int for v in (self.sta_ms, self.lta_ms, self.spacing_ms)):
            raise ValueError("STA, LTA and spacing must be integer milliseconds.")
        if not 0 < self.sta_ms < self.lta_ms or self.spacing_ms < 300:
            raise ValueError("Require 0 < STA < LTA and spacing >= 300 ms.")
        if not 0 < self.trigger_off < self.trigger_on < self.lta_ms / self.sta_ms:
            raise ValueError("Require 0 < trigger_off < trigger_on < LTA/STA.")
        if self.min_contrast < 1 or self.onset_sigma <= 0:
            raise ValueError("Require min_contrast >= 1 and onset_sigma > 0.")


@dataclass(frozen=True)
class Proposal:
    """Indices relative to the input trace, not to a stacked or filtered window."""

    sample: int
    trigger: int
    status: str


def triggers(trace, config):
    """Preserve the notebook's trigger convention, including strict spacing."""
    from obspy.signal.trigger import classic_sta_lta, trigger_onset

    if trace.stats.sampling_rate != 1000:
        raise ValueError("Hammer picker requires 1000 Hz.")
    if len(trace) <= config.lta_ms:
        raise ValueError("Trace must be longer than the LTA.")
    if np.ma.is_masked(trace.data) or not np.isfinite(trace.data).all():
        raise ValueError("Require a continuous, finite waveform.")
    if trace.data.min() == trace.data.max():
        return []
    work = trace.copy().detrend("demean").detrend("linear").taper(max_percentage=0.05)
    work.filter("bandpass", freqmin=config.low_hz, freqmax=config.high_hz,
                corners=4, zerophase=True)
    ratio = classic_sta_lta(work.data, config.sta_ms, config.lta_ms)
    kept = []
    for onset, _ in trigger_onset(ratio, config.trigger_on, config.trigger_off):
        if not kept or onset - kept[-1] > config.spacing_ms:
            kept.append(int(onset))
    return kept


def refine(data, trigger, config):
    """Require local amplitude contrast, then locate sustained motion on raw samples.

    The trigger can precede or follow visible motion. Estimate background well
    before it and use the first of three consecutive threshold exceedances.
    Preserve unresolved trigger times for review when support is insufficient.
    """
    if trigger < 320 or trigger + 200 > len(data):
        return Proposal(trigger, trigger, "edge")
    window = np.asarray(data[trigger - 320:trigger + 200], dtype=np.float64)
    reference = window[:200]
    scale = reference.std()
    if scale == 0:
        return Proposal(trigger, trigger, "flat_reference")
    amplitude = np.abs(window[200:] - reference.mean()) / scale
    if np.sqrt(np.mean(amplitude[70:] ** 2)) < config.min_contrast:
        return None
    above = amplitude[:280] >= config.onset_sigma
    starts = np.flatnonzero(above[:-2] & above[1:-1] & above[2:])
    if not starts.size or starts[0] == 0:
        return Proposal(trigger, trigger, "unresolved")
    return Proposal(trigger - 120 + int(starts[0]), trigger, "onset")


def pick(trace, config=None):
    """Return ordered independent proposals. No source times or geometry are inferred."""
    config = Config() if config is None else config
    proposals = (refine(trace.data, i, config) for i in triggers(trace, config))
    return [p for p in proposals if p is not None]
