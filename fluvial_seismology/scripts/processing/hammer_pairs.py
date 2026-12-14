"""Export independent hammer pick proposals from two local MiniSEED files."""

import argparse
from bisect import bisect_left, bisect_right
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np
from obspy import Trace, UTCDateTime, read
from obspy.core.util.obspy_types import ObsPyReadingError

from .hammer_picker import Config, pick

NS_PER_SAMPLE = 1_000_000
FIELDS = (
    "role", "trace_id", "source_sha256", "source_sample_index", "utc_ns",
    "trigger_ns", "refinement_status", "pair_id", "pair_status", "lag_ns",
)


def _read_source(path):
    with path.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
        source.seek(0)
        stream = read(source, format="MSEED")
    if len(stream) != 1 or np.ma.is_masked(stream[0].data) or not len(stream[0]):
        raise ValueError(f"{path}: expected one continuous, nonempty MiniSEED trace")
    trace = stream[0]
    if trace.stats.sampling_rate != 1000:
        raise ValueError(f"{path}: expected 1000 Hz, found {trace.stats.sampling_rate:g} Hz")
    return trace, checksum


def _trim_shared(original, calibration):
    starts = [trace.stats.starttime.ns for trace in (original, calibration)]
    if original.id == calibration.id:
        raise ValueError("original and calibration need distinct embedded channel IDs")
    if (starts[0] - starts[1]) % NS_PER_SAMPLE:
        raise ValueError("original and calibration sample grids are not aligned")

    shared_start = max(starts)
    shared_end = min(
        start + (len(trace) - 1) * NS_PER_SAMPLE
        for start, trace in zip(starts, (original, calibration))
    )
    if shared_end < shared_start:
        raise ValueError("original and calibration have no shared samples")

    count = (shared_end - shared_start) // NS_PER_SAMPLE + 1
    offsets = [(shared_start - start) // NS_PER_SAMPLE for start in starts]
    trimmed = []
    for trace, offset in zip((original, calibration), offsets):
        header = trace.stats.copy()
        header.starttime = UTCDateTime(ns=shared_start)
        header.npts = count
        trimmed.append(Trace(data=trace.data[offset:offset + count].copy(), header=header))
    return trimmed, offsets


def _rows(role, trace, offset, checksum, config):
    start = trace.stats.starttime.ns
    proposals = sorted(pick(trace, config), key=lambda p: (p.sample, p.trigger))
    rows = []
    for proposal in proposals:
        sample, trigger = int(proposal.sample), int(proposal.trigger)
        if not (0 <= sample < len(trace) and 0 <= trigger < len(trace)):
            raise ValueError("picker returned an index outside the shared waveform")
        rows.append({
            "role": role,
            "trace_id": trace.id,
            "source_sha256": checksum,
            "source_sample_index": offset + sample,
            "utc_ns": start + sample * NS_PER_SAMPLE,
            "trigger_ns": start + trigger * NS_PER_SAMPLE,
            "refinement_status": proposal.status,
            "pair_id": "",
            "pair_status": "not_requested",
            "lag_ns": "",
        })
    return rows


def _windows(rows, peers, max_delay_ns):
    times = [row["utc_ns"] for row in peers]
    return [
        (bisect_left(times, time - max_delay_ns), bisect_right(times, time + max_delay_ns))
        for time in (row["utc_ns"] for row in rows)
    ]


def _associate(original, calibration, max_delay_ns):
    windows = (
        _windows(original, calibration, max_delay_ns),
        _windows(calibration, original, max_delay_ns),
    )
    for rows, ranges in zip((original, calibration), windows):
        for row, (lo, hi) in zip(rows, ranges):
            row["pair_status"] = "ambiguous" if hi > lo else "no_neighbor"

    pair_id = 0
    for i, (lo, hi) in enumerate(windows[0]):
        if hi - lo != 1 or windows[1][lo] != (i, i + 1):
            continue
        first, second = original[i], calibration[lo]
        pair_id += 1
        lag = first["utc_ns"] - second["utc_ns"]
        for row in (first, second):
            row.update(pair_id=pair_id, pair_status="proposed_unverified", lag_ns=lag)


def pick_recordings(original, calibration=None, max_delay_ms=None, config=None):
    """Pick one MiniSEED trace or two over their shared interval.

    Return FIELDS dictionaries in receiver order, with original first.
    Pass a picker Config to override the defaults. A positive delay bound
    enables unverified pairing when both recordings are supplied.
    """
    if max_delay_ms is not None and (
        calibration is None or not math.isfinite(max_delay_ms) or max_delay_ms <= 0
    ):
        raise ValueError("pairing requires two recordings and a positive finite delay")

    config = Config() if config is None else config
    original, original_sha = _read_source(Path(original))
    if calibration is None:
        return _rows("original", original, 0, original_sha, config)

    calibration, calibration_sha = _read_source(Path(calibration))
    (original, calibration), offsets = _trim_shared(original, calibration)
    original_rows = _rows("original", original, offsets[0], original_sha, config)
    calibration_rows = _rows("calibration", calibration, offsets[1], calibration_sha, config)
    if max_delay_ms is not None:
        # Aligned 1 kHz traces have integer millisecond lags, including zero.
        _associate(original_rows, calibration_rows, math.floor(max_delay_ms) * NS_PER_SAMPLE)
    return original_rows + calibration_rows


def _write_output(path, rows):
    # Finish writing before making the CSV visible. link() refuses every
    # existing target, including one created after the early existence check.
    stream = tempfile.NamedTemporaryFile(mode="w", newline="", dir=path.parent, delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        os.link(temporary, path)
    finally:
        temporary.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("calibration", type=Path)
    parser.add_argument("output", type=Path, help="new CSV path; existing files are protected")
    parser.add_argument("--config", type=Path, help="optional JSON picker configuration")
    parser.add_argument(
        "--max-delay-ms", type=float,
        help="positive, inclusive delay bound for unverified mutual-unique pairs",
    )
    args = parser.parse_args(argv)
    delay = args.max_delay_ms
    if delay is not None and (not math.isfinite(delay) or delay <= 0):
        parser.error("--max-delay-ms must be finite and positive")
    if args.output.exists() or args.output.is_symlink():
        parser.error(f"output already exists: {args.output}")

    try:
        settings = json.loads(args.config.read_text()) if args.config else {}
        # The complete original nine-field export must replay its original algorithm.
        if isinstance(settings, dict) and settings.keys() == {
            "low_hz", "high_hz", "sta_ms", "lta_ms", "trigger_on", "trigger_off",
            "spacing_ms", "min_contrast", "onset_sigma",
        }:
            settings.update(rank_by_contrast=False, confirmation_sigma=0)
        rows = pick_recordings(args.original, args.calibration, delay, Config(**settings))
        _write_output(args.output, rows)
    except (ObsPyReadingError, OSError, ValueError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
