"""Replay an existing two-group hammer pilot with selective timing policies."""

import argparse
import json
from pathlib import Path

import pandas as pd
import torch

from . import hammer_picker as hp
from .hammer_cnn import MS, candidates, load_picker, select_times
from .hammer_pairs import _trim_shared
from .hammer_routing import gap_limit_ns, retime, route
from .hammer_scores import eligible, weighted_mae_ms
from .hammer_windows import GUARD, _load_marks, _load_sources, load_dataset
from .train_hammer_cnn import (
    METHODS, SEEDS, _baselines, _continuous_test, _json, _weights,
)

BASES = {"unresolved": "classical", "corrected_unresolved": "corrected",
         "unusual_gap": "classical"}
POLICIES = (*METHODS, *BASES, *(name + "_constant" for name in BASES))


def _predict(keys, traces, offsets, model, correction, constant, limit, output):
    """Run each policy on all candidates before spacing, without access to labels."""
    audit, proposals, windows, intervals = [], [], [], []
    for key, trace, offset in zip(keys, traces, offsets, strict=True):
        start = trace.stats.starttime.ns
        low, high = start + GUARD * MS, start + (len(trace) - GUARD - 1) * MS
        intervals.append((low, high))
        valid, shifts = candidates(trace, model)
        # Rejected candidates stay at the trigger for the window diagnostic only.
        window = {i: dict(trace_id=key[1], trigger_ns=start + i * MS,
                          **{name: 0 for name in POLICIES if name not in METHODS})
                  for i in shifts}
        for method in POLICIES:
            routed = set()
            if method in METHODS:
                kept = select_times(valid, shifts, method, correction)
            else:
                rule = method.removesuffix("_constant")
                threshold = limit if rule == "unusual_gap" else None
                changed = []
                for p in valid:
                    shift = shifts.get(p.trigger)
                    if route(p, shift, limit_ns=threshold):
                        routed.add(p.trigger)
                    q = retime(p, shift, limit_ns=threshold,
                               correction_ms=correction if BASES[rule] == "corrected" else 0,
                               constant_ms=constant if method.endswith("_constant") else None)
                    changed.append(q)
                    if p.trigger in window:
                        window[p.trigger][method] = q.sample - p.trigger
                kept = hp.suppress(changed, hp.Config())
                survivors = {p.trigger for p in kept}
                for p, q in zip(valid, changed, strict=True):
                    audit.append(dict(method=method, trace_id=key[1],
                                      trigger_ns=start + p.trigger * MS, status=p.status,
                                      classical_ms=p.sample - p.trigger, contrast=p.contrast,
                                      cnn_ms=shifts.get(p.trigger), selected_ms=q.sample - p.trigger,
                                      routed=p.trigger in routed, kept=p.trigger in survivors,
                                      guarded=low <= start + q.sample * MS <= high))
            for q in kept:
                utc = start + q.sample * MS
                proposals.append(dict(method=method, trace_id=key[1], source_sha256=key[2],
                                      trigger_ns=start + q.trigger * MS, utc_ns=utc,
                                      sample_index=offset + q.sample, status=q.status,
                                      guarded=low <= utc <= high))
        windows.extend(window.values())
    pd.DataFrame(audit).to_csv(output / "routing.csv", index=False)
    pd.DataFrame(proposals).to_csv(output / "proposals.csv", index=False)
    return proposals, intervals, pd.DataFrame(windows)


def compare(scores, errors, name):
    """Check each mark by identity, including losses caused by changed spacing."""
    base = BASES[name]
    reference, new = errors[base].abs(), errors[name].abs()
    changes = {}
    for bound in (5, 100):
        before = reference.le(bound * MS).fillna(False)
        after = new.le(bound * MS).fillna(False)
        changes[f"lost{bound}"] = int((before & ~after).sum())
        changes[f"gained{bound}"] = int((after & ~before).sum())
    candidate = scores[name]
    checks = dict(
        classical=eligible(candidate, scores["classical"]),
        base=eligible(candidate, scores[base]),
        beats_corrected=candidate["loss"] < scores["corrected"]["loss"],
        beats_control=candidate["loss"] < scores[name + "_constant"]["loss"],
        protected=changes["lost5"] == changes["lost100"] == 0,
    )
    return dict(**changes, checks=checks, passed=all(checks.values()))


def replay_fold(manifest, markers, prior, output, train, test, seed, *,
                provisional=False, synthetic=False):
    """Evaluate one frozen model and verify all original continuous baselines."""
    prior, output = Path(prior), Path(output)
    old = json.loads((prior / "metrics.json").read_text())
    picker = load_picker(prior / "model", allow_demo=synthetic)
    expected = dict(train=train, test=test, seed=seed, provisional=provisional,
                    synthetic=synthetic, model_id=picker.version)
    if train == test or any(old[k] != v for k, v in expected.items()):
        raise ValueError("expected the original training group, test group, seed and model")
    data, index = load_dataset(manifest, markers, provisional=provisional)
    labeled = index[index.reference_offset_ns.notna()]
    rows = labeled[labeled.group == train]
    targets = rows.reference_offset_ns.to_numpy(dtype="int64")
    constant, correction = _baselines(data[rows.index], targets, _weights(rows))
    limit = gap_limit_ns(targets, rows.same_mark_windows.to_numpy(dtype="int64"))
    if (constant, correction) != (old["constant_ms"], old["correction_ms"]):
        raise ValueError("training controls differ from the original run")
    groups, sources = _load_sources(manifest)
    roles = groups[test]
    keys = [roles[r] for r in ("original", "calibration") if r in roles]
    traces = [sources[k] for k in keys]
    traces, offsets = _trim_shared(*traces) if len(keys) == 2 else (traces, [0])
    output.mkdir(parents=True, exist_ok=False)
    proposals, intervals, predictions = _predict(
        keys, traces, offsets, picker.model, correction, constant, limit, output)
    frozen = pd.read_csv(prior / "proposals.csv").drop(columns="fallback")
    baseline = pd.DataFrame([row for row in proposals if row["method"] in METHODS])
    pd.testing.assert_frame_equal(baseline, frozen, check_exact=True)

    marks = _load_marks(markers, sources, provisional)
    result = _continuous_test(keys, intervals, marks, proposals, output, POLICIES)
    scores = result["continuous"]
    if any(scores[m] != old["continuous"][m] for m in METHODS):
        raise ValueError("original continuous metrics changed")
    errors = pd.read_csv(output / "errors.csv", dtype={"error_ns": "Int64"})
    errors = errors.pivot(index=["trace_id", "saved_ns"], columns="method", values="error_ns")
    decisions = {m: compare(scores, errors, m) for m in BASES}
    windows = labeled[labeled.group == test].merge(
        predictions, on=["trace_id", "trigger_ns"], how="left", validate="one_to_one")
    if windows[list(BASES)].isna().any().any():
        raise ValueError("missing trigger prediction")
    windows.to_csv(output / "labeled_windows.csv", index=False)
    mae = dict(old["window_mae_ms"])
    for name in POLICIES:
        if name not in METHODS:
            delta = windows[name] * MS - windows.reference_offset_ns
            mae[name] = weighted_mae_ms(delta.to_numpy(dtype="int64"), _weights(windows))
    report = dict(**expected, gap_limit_ns=limit, correction_ms=correction, constant_ms=constant,
                  window_mae_ms=mae, continuous=scores, trace_order=result["trace_order"],
                  comparisons=decisions)
    _json(output / "metrics.json", report)
    return report


def run(config, output):
    """Use the original pilot JSON. Keep policy comparisons separate by seed."""
    config, output = Path(config), Path(output)
    settings = json.loads(config.read_text())
    manifest, markers, prior = (config.parent / settings.pop(k)
                                for k in ("manifest", "markers", "output"))
    groups = settings.pop("groups")
    if len(groups) != 2 or len(set(groups)) != 2:
        raise ValueError("expected two distinct recording groups")
    torch.set_num_threads(1)
    output.mkdir(parents=True, exist_ok=False)
    folds = {}
    for seed in SEEDS:
        folds[seed] = []
        for i, train in enumerate(groups):
            name = f"seed{seed}_fold{i+1}"
            report = replay_fold(manifest, markers, prior / name, output / name,
                                 train, groups[1-i], seed, **settings)
            folds[seed].append(report)
    passes = {m: [all(f["comparisons"][m]["passed"] for f in folds[s]) for s in SEEDS]
              for m in BASES}
    summary = dict(folds=folds, seeds_pass=passes,
                   criteria_met={m: p[0] and any(p[1:]) for m, p in passes.items()})
    _json(output / "metrics.json", summary)
    return summary["criteria_met"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True, help="original training JSON")
    parser.add_argument("--output", type=Path, required=True, help="new replay directory")
    args = parser.parse_args()
    print(run(args.config, args.output))
