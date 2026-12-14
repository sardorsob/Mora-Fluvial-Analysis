"""Prepare raw trigger windows and exact UTC reference offsets from local CSVs."""

from collections import Counter, defaultdict
import csv
import hashlib
from pathlib import Path

import numpy as np
import pandas as pd

from . import hammer_picker as hp
from .hammer_pairs import NS_PER_SAMPLE, _read_source, _trim_shared

HALF_WIDTH = 400
GUARD = 3000
RADIUS_NS = 200 * NS_PER_SAMPLE
SOURCE_KEY = ("group", "trace_id", "source_sha256")
INDEX_COLUMNS = (
    "group", "row", "trace_id", "role", "source_sha256", "sample_index", "trigger_ns",
    "window_sha256", "mark_count", "saved_ns", "reference_offset_ns", "same_mark_windows",
    "status", "approved",
)
EXACT_COLUMNS = ("trigger_ns", "saved_ns", "reference_offset_ns", "same_mark_windows")


def extract_windows(trace, triggers):
    """Return the guarded trigger indices and their unfiltered float32 windows."""
    centers = np.asarray(triggers, dtype=np.int64)
    centers = centers[(centers >= GUARD) & (centers < len(trace) - GUARD)]
    offsets = np.arange(-HALF_WIDTH, HALF_WIDTH + 1)
    windows = trace.data[centers[:, None] + offsets].astype(np.float32)[:, None, :]
    if not np.isfinite(windows).all():
        raise ValueError("trigger windows must be finite as float32")
    return centers, windows


def _csv_rows(path, required):
    with Path(path).open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or ()
        if len(set(fields)) != len(fields) or not set(required).issubset(fields):
            raise ValueError(f"{path}: expected unique CSV columns including {', '.join(required)}")
        for row in reader:
            if None in row or any(not row[field] or not row[field].strip() for field in required):
                raise ValueError(f"{path}:{reader.line_num}: malformed or incomplete CSV row")
            yield row


def _source_key(row):
    return tuple(row[field] for field in SOURCE_KEY)


def _bounds(trace):
    start = trace.stats.starttime.ns
    return start, start + (len(trace) - 1) * NS_PER_SAMPLE


def _load_sources(manifest):
    groups = defaultdict(dict)
    sources = {}
    digests = set()
    intervals = defaultdict(list)
    for row in _csv_rows(manifest, (*SOURCE_KEY, "role", "path")):
        key = _source_key(row)
        group, trace_id, expected_digest = key
        role = row["role"]
        if role not in ("original", "calibration") or role in groups[group]:
            raise ValueError(f"{group}: expected unique original/calibration roles")
        if expected_digest in digests:
            raise ValueError("manifest has duplicate source SHA-256 reuse")
        path = Path(manifest).parent / row["path"]
        trace, digest = _read_source(path)
        if trace.id != trace_id or digest != expected_digest:
            raise ValueError(f"{path}: trace ID or source SHA-256 does not match manifest")
        if not np.isfinite(trace.data).all():
            raise ValueError(f"{path}: expected a finite waveform")
        start, end = _bounds(trace)
        for other_group, other_start, other_end in intervals[trace_id]:
            if group != other_group and start <= other_end and other_start <= end:
                raise ValueError(f"{trace_id}: source UTC intervals overlap across groups")
        intervals[trace_id].append((group, start, end))
        digests.add(digest)
        groups[group][role] = key
        sources[key] = trace
    if not groups:
        raise ValueError("manifest must contain at least one recording")
    return groups, sources


def _load_marks(markers, sources, provisional):
    by_source = defaultdict(dict)
    for row in _csv_rows(markers, (*SOURCE_KEY, "saved_ns", "review_status")):
        key = _source_key(row)
        if key not in sources:
            raise ValueError(f"{markers}: marker does not identify a manifest recording")
        status = row["review_status"]
        if status not in ("reviewed", "provisional"):
            raise ValueError(f"{markers}: expected reviewed or provisional review_status")
        if status == "provisional" and not provisional:
            raise ValueError("provisional markers require provisional=True")
        try:
            saved_ns = int(row["saved_ns"])
        except ValueError as exc:
            raise ValueError(f"{markers}: saved_ns must be integer nanoseconds") from exc
        start, end = _bounds(sources[key])
        if not start <= saved_ns <= end:
            raise ValueError(f"{markers}: marker UTC is outside its source recording")
        if saved_ns in by_source[key]:
            raise ValueError(f"{markers}: duplicate marker key")
        by_source[key][saved_ns] = status
    return by_source


def _index_windows(key, role, trace, offset, marks, row_start, hash_groups):
    group, trace_id, source_sha256 = key
    start, end = _bounds(trace)
    margin = GUARD * NS_PER_SAMPLE
    if len(trace) < 2 * GUARD + 1:
        raise ValueError(f"{group}: shared recording must have a sample inside the 3 s guards")
    eligible = np.array(sorted(time for time in marks if start + margin <= time <= end - margin),
                        dtype=np.int64)
    centers, windows = extract_windows(trace, hp.triggers(trace, hp.Config()))
    times = start + centers * NS_PER_SAMPLE
    lower = np.searchsorted(eligible, times - RADIUS_NS)
    upper = np.searchsorted(eligible, times + RADIUS_NS, side="right")
    counts = Counter(lower[upper - lower == 1])
    index = []
    for i, (center, time, lo, hi, window) in enumerate(
        zip(centers, times, lower, upper, windows, strict=True)
    ):
        count = int(hi - lo)
        saved = int(eligible[lo]) if count == 1 else None
        status = marks[saved] if count == 1 else "ambiguous" if count else "unknown"
        window_digest = hashlib.sha256(window.tobytes()).hexdigest()
        if hash_groups.setdefault(window_digest, group) != group:
            raise ValueError("identical raw windows occur across groups")
        index.append({
            "group": group, "row": row_start + i, "trace_id": trace_id, "role": role,
            "source_sha256": source_sha256, "sample_index": offset + int(center),
            "trigger_ns": int(time), "window_sha256": window_digest, "mark_count": count,
            "saved_ns": saved, "reference_offset_ns": None if saved is None else saved - int(time),
            "same_mark_windows": counts[lo] if count == 1 else None, "status": status,
            "approved": int(status == "reviewed"),
        })
    return windows, index


def load_dataset(manifest, markers, *, provisional=False):
    """Load a recording manifest and a separate saved-marker CSV.

    Paths in the manifest are relative to its directory. Each recording group is
    an original trace, optionally with a calibration trace cropped to the shared
    interval. Both triggers and usable marks must fall within the 3 s guards.
    All guarded trigger windows are returned, including unknown and ambiguous
    examples. Only windows with exactly one eligible mark have a timing target.
    """
    groups, sources = _load_sources(manifest)
    marks = _load_marks(markers, sources, provisional)
    batches, rows = [], []
    hash_groups = {}
    for group, roles in groups.items():
        if "original" not in roles:
            raise ValueError(f"{group}: missing original receiver")
        receivers = [(role, roles[role]) for role in ("original", "calibration") if role in roles]
        traces = [sources[key] for _, key in receivers]
        traces, offsets = _trim_shared(*traces) if len(traces) == 2 else (traces, [0])
        row_start = 0
        for (role, key), trace, offset in zip(receivers, traces, offsets, strict=True):
            windows, index = _index_windows(key, role, trace, offset, marks[key], row_start, hash_groups)
            batches.append(windows)
            rows.extend(index)
            row_start += len(index)
    columns = {column: [row[column] for row in rows] for column in INDEX_COLUMNS}
    for column in EXACT_COLUMNS:
        columns[column] = pd.array(columns[column], dtype="Int64")
    return np.concatenate(batches, axis=0), pd.DataFrame(columns)
