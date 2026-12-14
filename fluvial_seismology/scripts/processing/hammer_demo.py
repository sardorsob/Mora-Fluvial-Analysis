"""Create small, repeatable MiniSEED examples with known synthetic arrival times."""

import csv
import hashlib
from pathlib import Path

import numpy as np
from obspy import Trace, UTCDateTime


def make_demo(directory):
    """Return manifest and marker paths. Use a new or empty directory."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "recordings.csv"
    markers = directory / "markers.csv"
    with manifest.open("x", newline="") as rec, markers.open("x", newline="") as lab:
        recordings, marks = csv.writer(rec), csv.writer(lab)
        recordings.writerow(["group", "role", "path", "trace_id", "source_sha256"])
        marks.writerow(["group", "trace_id", "source_sha256", "saved_ns", "review_status"])
        for i, group in enumerate(("A", "B")):
            rng = np.random.default_rng(100 + i)
            samples = rng.normal(0, 1, 40000)
            times = np.arange(4500, 36500, 2000)
            for onset in times:
                sign = rng.choice([-1, 1])
                samples[onset:onset + 15] += sign * 9 * np.cos(np.arange(15) * 0.35)
                pulse = onset + rng.integers(25, 95)
                t = np.arange(150)
                wave = np.cos(t * rng.uniform(0.24, 0.48)) * np.exp(-t / 75)
                samples[pulse:pulse + len(t)] += sign * 150 * wave

            trace = Trace(samples.astype(np.float32), header={
                "station": group, "channel": "GPZ", "network": "XX",
                "sampling_rate": 1000, "starttime": UTCDateTime(2020, 1, 1 + i),
            })
            path = directory / f"{group}.mseed"
            with path.open("xb") as stream:
                trace.write(stream, format="MSEED")
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            recordings.writerow([group, "original", path.name, trace.id, digest])
            for onset in times:
                stamp = trace.stats.starttime.ns + int(onset) * 1_000_000
                marks.writerow([group, trace.id, digest, stamp, "reviewed"])
    return manifest, markers


def make_pair_demo(directory):
    """Copy a synthetic channel seven samples later to demonstrate lag sign."""
    from obspy import read

    manifest, _ = make_demo(directory)
    original = manifest.parent / "A.mseed"
    calibration = manifest.parent / "delayed.mseed"
    trace, = read(str(original), format="MSEED")
    trace.stats.station = "DELAY"
    trace.data = np.roll(trace.data, 7)
    trace.data[:7] = 0
    with calibration.open("xb") as stream:
        trace.write(stream, format="MSEED")
    return original, calibration


def make_hybrid_demo(directory):
    """Fit on A and introduce one ambiguous start in a separate copy of B."""
    from obspy import read
    from .hammer_cnn import fit, save_picker
    from .hammer_windows import load_dataset

    manifest, markers = make_demo(directory)
    windows, index = load_dataset(manifest, markers)
    train = index[(index.group == "A") & index.saved_ns.notna()]
    model, _ = fit(
        windows[train.index], train.reference_offset_ns.to_numpy(dtype="int64"),
        1 / train.same_mark_windows.to_numpy(dtype=float), seed=11, epochs=10,
    )
    folder = manifest.parent / "model"
    save_picker(model, folder, kind="synthetic", seed=11)

    # A small excursion at the left edge of the onset search makes the start
    # uncertain. Keep the original demo files and their checksums intact.
    trace, = read(str(manifest.parent / "B.mseed"), format="MSEED")
    trace.data[22453:22458] = [3, 3, 4, 6, 4]
    example = manifest.parent / "uncertain.mseed"
    with example.open("xb") as stream:
        trace.write(stream, format="MSEED")
    return example, folder
