"""Routing and timing rules for the selective hammer CNN experiment."""

from collections.abc import Iterable
from dataclasses import replace
from fractions import Fraction
from numbers import Integral

from .hammer_picker import Proposal


def gap_limit_ns(offsets_ns: Iterable[int], multiplicities: Iterable[int]) -> int:
    """Return the first absolute gap reaching 95% of inverse-multiplicity weight."""
    weighted_gaps = []
    for offset, multiplicity in zip(offsets_ns, multiplicities, strict=True):
        if not isinstance(offset, Integral) or isinstance(offset, bool):
            raise ValueError("Offsets must be integer nanoseconds.")
        if (not isinstance(multiplicity, Integral) or isinstance(multiplicity, bool)
                or multiplicity <= 0):
            raise ValueError("Multiplicities must be positive integers.")
        weighted_gaps.append((abs(int(offset)), Fraction(1, int(multiplicity))))
    if not weighted_gaps:
        raise ValueError("At least one offset and multiplicity is required.")

    threshold = Fraction(19, 20) * sum(weight for _, weight in weighted_gaps)
    cumulative = Fraction(0)
    for gap, weight in sorted(weighted_gaps):
        cumulative += weight
        if cumulative >= threshold:
            return gap
    raise AssertionError("Positive weights must reach the quantile threshold.")


def route(p: Proposal, cnn_ms: int | None, *, limit_ns: int | None = None) -> bool:
    """Select usable unresolved proposals and onsets beyond an enabled gap limit."""
    return cnn_ms is not None and (
        p.status == "unresolved"
        or (p.status == "onset" and limit_ns is not None
            and abs(int(p.sample) - int(p.trigger)) * 1_000_000 > limit_ns)
    )


def retime(
    p: Proposal,
    cnn_ms: int | None,
    *,
    limit_ns: int | None = None,
    correction_ms: int = 0,
    constant_ms: int | None = None,
) -> Proposal:
    """Apply the selected offset or correct a guarded onset before spacing."""
    if cnn_ms is None:
        return p
    if route(p, cnn_ms, limit_ns=limit_ns):
        offset = cnn_ms if constant_ms is None else constant_ms
    elif p.status == "onset" and correction_ms:
        from .hammer_cnn import adjusted_offset

        offset = adjusted_offset(p, correction_ms)
    else:
        return p
    return replace(p, sample=p.trigger + offset)
