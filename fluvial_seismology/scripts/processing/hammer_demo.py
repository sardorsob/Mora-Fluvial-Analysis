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
