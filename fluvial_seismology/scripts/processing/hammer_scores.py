"""Score hammer timing against saved marks using integer nanoseconds."""

from bisect import bisect_left
from math import fsum

import numpy as np


_NS_PER_MS = 1_000_000
_MATCH_NS = 100 * _NS_PER_MS


def _ns_array(values):
    values = np.asarray(values)
    if values.ndim != 1 or (values.size and values.dtype.kind not in "iu"):
        raise ValueError("expected a one-dimensional array of integer nanoseconds")
    if values.dtype.kind == "u" and np.any(values > np.iinfo(np.int64).max):
        raise ValueError("timestamps must fit in signed 64-bit nanoseconds")
    return values.astype(np.int64, copy=False)


def match(y, p):
    """Return a pick index per guarded mark, or −1 for a miss.

    Inputs are strictly increasing. The inclusive ±100 ms intervals around
    marks must be disjoint. A tie goes to the earlier pick.
    """
    y, p = _ns_array(y), _ns_array(p)
    if any(int(right) - int(left) <= 2 * _MATCH_NS for left, right in zip(y, y[1:])):
        raise ValueError("marks must be sorted with disjoint ±100 ms intervals")
    if np.any(p[1:] <= p[:-1]):
        raise ValueError("picks must be strictly increasing")

    indices = np.full(len(y), -1, dtype=np.intp)
    if not p.size:
        return indices
    for i, right in enumerate(np.searchsorted(p, y)):
        mark = int(y[i])
        left = max(0, right - 1)
        right = min(right, len(p) - 1)
        left_distance = abs(int(p[left]) - mark)
        right_distance = abs(int(p[right]) - mark)
        if min(left_distance, right_distance) <= _MATCH_NS:
            indices[i] = left if left_distance <= right_distance else right
    return indices


def _aggregate(mark_count, pick_count, errors):
    absolute = np.abs(errors)
    matched = len(errors)
    missed = mark_count - matched
    unmatched = pick_count - matched
    return dict(
        marks=mark_count,
        matched=matched,
        unmatched=unmatched,
        missed=missed,
        median=float(np.median(absolute)) if matched else None,
        p90=float(np.percentile(absolute, 90)) if matched else None,
        bias=float(np.median(errors)) if matched else None,
        within5=int(np.count_nonzero(absolute <= 5)),
        loss=5 * missed + unmatched + float(np.minimum(absolute / 10, 3).sum()),
    )


def score(marks, picks):
    """Return pooled and per-receiver pilot metrics for already guarded lists."""
    channels = []
    channel_errors = []
    for y, p in zip(marks, picks, strict=True):
        y, p = _ns_array(y), _ns_array(p)
        indices = match(y, p)
        matched = indices >= 0
        errors = (p[indices[matched]] - y[matched]) / _NS_PER_MS
        metrics = _aggregate(len(y), len(p), errors)
        early = int(np.count_nonzero(errors < -30))
        late = int(np.count_nonzero(errors > 30))
        channels.append(dict(metrics, tail=early + late, early=early, late=late))
        channel_errors.append(errors)

    pooled = _aggregate(
        sum(channel["marks"] for channel in channels),
        sum(len(p) for p in picks),
        np.concatenate(channel_errors) if channel_errors else np.empty(0),
    )
    return dict(pooled, channels=channels, tail=sum(channel["tail"] for channel in channels))


def eligible(s, b):
    """Return whether a score meets the pilot improvement gates."""
    return (
        s["matched"] >= b["matched"]
        and s["unmatched"] <= b["unmatched"]
        and s["median"] is not None
        and b["median"] is not None
        and s["median"] <= b["median"]
        and all(
            new["matched"] >= old["matched"] - 1
            for new, old in zip(s["channels"], b["channels"], strict=True)
        )
        and s["loss"] <= b["loss"] - 1
        and s["tail"] <= b["tail"]
    )


def _weighted_ns(values, weights):
    values = _ns_array(values)
    weights = np.asarray(weights, dtype=float)
    if (
        weights.shape != values.shape
        or not values.size
        or not np.all(np.isfinite(weights) & (weights > 0))
    ):
        raise ValueError("values need matching nonempty, finite, positive weights")
    return values, weights


def weighted_median_ns(values, weights):
    """Return the lower weighted median as an exact Python integer in ns."""
    values, weights = _weighted_ns(values, weights)
    order = np.argsort(values)
    weights = weights[order]
    halfway = fsum(weights) / 2
    index = bisect_left(range(len(weights)), halfway, key=lambda i: fsum(weights[:i + 1]))
    return int(values[order[index]])


def weighted_mae_ms(errors_ns, weights):
    """Return weighted mean absolute timing error in milliseconds."""
    errors_ns, weights = _weighted_ns(errors_ns, weights)
    return float(np.average(np.abs(errors_ns.astype(float)) / _NS_PER_MS, weights=weights))
