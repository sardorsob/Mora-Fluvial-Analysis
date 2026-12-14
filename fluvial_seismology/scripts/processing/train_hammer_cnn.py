"""Run the fixed two-recording hammer experiment locally on CPU."""

import argparse
import csv
import json
from pathlib import Path
import time

import numpy as np
import pandas as pd
import torch

from . import hammer_picker as hp
from .hammer_cnn import (MS, adjusted_offset, candidates, fit, load_picker,
                         nearest_ms, save_picker, select_times)
from .hammer_pairs import _trim_shared
from .hammer_scores import eligible, match, score, weighted_mae_ms, weighted_median_ns
from .hammer_windows import GUARD, _load_marks, _load_sources, load_dataset

SEEDS = (11, 23, 47)
METHODS = ("classical", "corrected", "cnn")


def _json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")


def _weights(rows):
    return 1.0 / rows.same_mark_windows.to_numpy(dtype=float)


def _baselines(x, offsets, weights):
    """Estimate both constant shifts exclusively from the training group."""
    constant = nearest_ms(weighted_median_ns(offsets, weights))
    residuals, successful = [], []
    for window, target, weight in zip(x, offsets, weights, strict=True):
        p = hp.refine(window[0], 400, hp.Config())
        if p and p.status == "onset":
            residuals.append(int(target) - (p.sample - 400) * MS)
            successful.append(weight)
    if not residuals:
        raise ValueError("no training onsets for the classical correction")
    correction = nearest_ms(weighted_median_ns(residuals, successful))
    return constant, correction


def _replay(traces, file_offsets, keys, model, correction, output):
    """No annotations are available to this function. Freeze all predictions first."""
    windows, proposals, intervals = [], [], []
    for tr, offset, key in zip(traces, file_offsets, keys, strict=True):
        start = tr.stats.starttime.ns
        low, high = start + GUARD * MS, start + (len(tr) - GUARD - 1) * MS
        intervals.append((low, high))
        valid, shifts = candidates(tr, model)
        by_trigger = {p.trigger: p for p in valid}
        for i, shift in shifts.items():
            p = by_trigger.get(i)
            classical = p.sample - i if p else 0
            corrected = adjusted_offset(p, correction) if p else 0
            available = shift is not None and (p is None or p.status != "flat_reference")
            windows.append(dict(
                trace_id=tr.id, trigger_ns=start + i * MS, classical=classical,
                corrected=corrected, cnn=shift if available else classical,
                status=p.status if p else "rejected", usable=available,
            ))
        for method in METHODS:
            for p in select_times(valid, shifts, method, correction):
                utc = start + p.sample * MS
                proposals.append(dict(
                    method=method, trace_id=tr.id, source_sha256=key[2],
                    trigger_ns=start + p.trigger * MS, utc_ns=utc,
                    sample_index=offset + p.sample, status=p.status,
                    guarded=low <= utc <= high,
                    fallback=p.trigger not in shifts or shifts[p.trigger] is None
                    or p.status == "flat_reference",
                ))
    pd.DataFrame(proposals).to_csv(output / "proposals.csv", index=False)
    guesses = pd.DataFrame(windows)
    guesses.to_csv(output / "predicted_offsets.csv", index=False)
    return guesses, proposals, intervals


def _window_test(labels, guesses, constant, output):
    rows = labels.merge(guesses, on=["trace_id", "trigger_ns"], validate="one_to_one",
                        how="left", suffixes=("_label", ""))
    if rows.cnn.isna().any():
        raise ValueError("missing predictions for evaluation triggers")
    rows["constant"] = constant
    rows["trigger"] = 0
    rows["weight"] = _weights(rows)
    rows.to_csv(output / "labeled_windows.csv", index=False)

    def errors(subset):
        if subset.empty:
            return {}
        target = subset.reference_offset_ns.to_numpy(dtype=np.int64)
        return {name: weighted_mae_ms(subset[name].to_numpy(dtype=np.int64) * MS - target,
                                      subset.weight)
                for name in ("trigger", "constant", *METHODS)}

    return dict(window_mae_ms=errors(rows), usable_mae_ms=errors(rows[rows.usable]),
                common_onset_mae_ms=errors(rows[rows.usable & (rows.status == "onset")]),
                windows=len(rows), cnn_abstentions=int((~rows.usable).sum()),
                classical_abstentions=int((rows.status != "onset").sum()))


def _continuous_test(keys, intervals, marks, proposals, output, methods=METHODS):
    y = [sorted(t for t in marks[key] if low <= t <= high)
         for key, (low, high) in zip(keys, intervals, strict=True)]
    metrics, errors, hits = {}, [], {}
    for method in methods:
        picks = [[r["utc_ns"] for r in proposals if r["method"] == method
                  and r["trace_id"] == key[1] and r["guarded"]] for key in keys]
        metrics[method] = score(y, picks)
        hits[method] = set()
        for key, times, found in zip(keys, y, picks, strict=True):
            for t, i in zip(times, match(times, found), strict=True):
                if i >= 0:
                    hits[method].add((key[1], t))
                errors.append([method, key[1], t, found[i] - t if i >= 0 else ""])
    with (output / "errors.csv").open("w", newline="") as f:
        csv.writer(f).writerows([["method", "trace_id", "saved_ns", "error_ns"], *errors])
    a, b = hits["classical"], hits["cnn"]
    return dict(continuous=metrics, common=len(a & b), gained=len(b - a), lost=len(a - b),
                trace_order=[k[1] for k in keys])


def evaluate_fold(manifest, markers, train_group, test_group, output, *, seed=11,
                  epochs=30, provisional=False, synthetic=False):
    """Fit a fresh model, then compare timing and full-recording proposals."""
    if train_group == test_group:
        raise ValueError("training and evaluation groups must be distinct")
    start = time.monotonic()
    torch.set_num_threads(1)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    x, index = load_dataset(manifest, markers, provisional=provisional)
    labeled = index.reference_offset_ns.notna()
    train = index[labeled & (index.group == train_group)]
    test = index[labeled & (index.group == test_group)]
    if train.empty or test.empty:
        raise ValueError("both groups need labeled windows")
    x_train = x[train.index]
    targets = train.reference_offset_ns.to_numpy(dtype=np.int64)
    weights = _weights(train)
    constant, correction = _baselines(x_train, targets, weights)
    model, history = fit(x_train, targets, weights, seed=seed, epochs=epochs)
    save_picker(model, output / "model", kind="synthetic" if synthetic else "evaluation", seed=seed)
    restored = load_picker(output / "model", allow_demo=synthetic)
    groups, sources = _load_sources(manifest)
    roles = groups[test_group]
    keys = [roles[r] for r in ("original", "calibration") if r in roles]
    traces = [sources[k] for k in keys]
    traces, offsets = _trim_shared(*traces) if len(keys) == 2 else (traces, [0])
    guesses, proposals, intervals = _replay(traces, offsets, keys, restored.model,
                                             correction, output)
    marks = _load_marks(markers, sources, provisional)
    report = dict(train=train_group, test=test_group, seed=seed, epochs=epochs, history=history,
                  train_windows=len(train), constant_ms=constant, correction_ms=correction,
                  model_id=restored.version, provisional=provisional, synthetic=synthetic)
    report.update(_window_test(test, guesses, constant, output))
    report.update(_continuous_test(keys, intervals, marks, proposals, output))
    mae, scores = report["window_mae_ms"], report["continuous"]
    report["timing_pass"] = all(mae["cnn"] < value for k, value in mae.items() if k != "cnn")
    report["continuous_pass"] = (eligible(scores["cnn"], scores["classical"])
                                 and scores["cnn"]["loss"] < scores["corrected"]["loss"])
    report["seconds"] = time.monotonic() - start
    _json(output / "metrics.json", report)
    return report


def run_experiment(manifest, markers, groups, output, *, provisional=False, synthetic=False):
    """Use two whole acquisitions. Never select a checkpoint from test results."""
    if len(groups) != 2 or len(set(groups)) != 2:
        raise ValueError("provide two distinct acquisition groups")
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    reports = {}
    for seed in SEEDS:
        reports[seed] = []
        for i, train in enumerate(groups):
            test = groups[1-i]
            name = f"seed{seed}_fold{i+1}"
            report = evaluate_fold(manifest, markers, train, test, output / name,
                                   seed=seed, provisional=provisional, synthetic=synthetic)
            reports[seed].append(report)
            print(name, test, report["window_mae_ms"], report["continuous"]["cnn"],
                  report["timing_pass"], report["continuous_pass"], flush=True)
    passes = [all(r["timing_pass"] and r["continuous_pass"] for r in reports[s]) for s in SEEDS]
    qualify = passes[0] and any(passes[1:])
    _json(output / "metrics.json", dict(folds=reports, seeds_pass=passes, qualify=qualify))
    return qualify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    path = parser.parse_args().config
    config = json.loads(path.read_text())
    for key in ("manifest", "markers", "output"):
        config[key] = path.parent / config[key]
    run_experiment(**config)


if __name__ == "__main__":
    main()
