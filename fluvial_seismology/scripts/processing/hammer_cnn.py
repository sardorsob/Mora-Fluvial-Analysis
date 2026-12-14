"""Small CPU timing model. Detection, rejection and pairing remain classical."""

from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import random
import time

import numpy as np
import pandas as pd
import torch
from safetensors.torch import load_file, save_file
from torch import nn

from . import hammer_picker as hp
from .hammer_pairs import NS_PER_SAMPLE as MS, _associate, _read_source, _trim_shared
from .hammer_routing import retime, route
from .hammer_windows import extract_windows


class TimingCNN(nn.Module):
    """One logit per possible offset in the central ±200 ms."""

    def __init__(self):
        super().__init__()
        self.layers = nn.Sequential(
            nn.Conv1d(1, 8, 51, padding=25), nn.ReLU(),
            nn.Conv1d(8, 8, 51, padding=25), nn.ReLU(),
            nn.Conv1d(8, 8, 51, padding=25), nn.ReLU(),
            nn.Conv1d(8, 8, 51, padding=25), nn.ReLU(),
            nn.Conv1d(8, 1, 1),
        )

    def forward(self, x):
        if x.ndim != 3 or x.shape[1:] != (1, 801):
            raise ValueError("expected (batch, 1, 801) at 1 kHz")
        return self.layers(x)[:, 0, 200:601]


def normalize(windows):
    """Scale each window independently. A flat window maps to zeros."""
    x = torch.as_tensor(windows, dtype=torch.float32)
    if x.ndim != 3 or x.shape[1:] != (1, 801) or not torch.isfinite(x).all():
        raise ValueError("expected finite (batch, 1, 801) waveforms")
    centered = x - x.median(dim=-1, keepdim=True).values
    scale = centered.abs().amax(dim=-1, keepdim=True)
    return centered / torch.where(scale > 0, scale, 1.0)


def nearest_ms(offset_ns):
    """Round integer ns to the nearest sample. Exact half ties go earlier."""
    return (offset_ns + 499_999) // MS


def train_step(model, x, y, weights, optimizer):
    optimizer.zero_grad()
    scores = model(x)
    losses = nn.functional.cross_entropy(scores, y, reduction="none")
    loss = (losses * weights).mean()
    if not torch.isfinite(loss):
        raise FloatingPointError("nonfinite training loss")
    loss.backward()
    optimizer.step()
    return loss.item()


def fit(windows, offsets_ns, weights, *, seed=11, epochs=30):
    """Fit one CPU model. The caller supplies only the training group."""
    start = time.monotonic()
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    x = normalize(windows)
    offsets = np.asarray(offsets_ns)
    if (not len(x) or epochs < 1 or offsets.shape != (len(x),)
            or offsets.dtype.kind != "i" or np.any((offsets < -200*MS) | (offsets > 200*MS))):
        raise ValueError("expected one signed integer offset within ±200 ms per training window")
    if not x.abs().amax(dim=-1).all():
        raise ValueError("flat training window")
    y = torch.tensor(nearest_ms(offsets) + 200, dtype=torch.long)
    w = torch.as_tensor(weights, dtype=torch.float32)
    if w.shape != y.shape or not torch.isfinite(w).all() or (w <= 0).any():
        raise ValueError("expected a positive finite weight per training window")
    w = w / w.mean()
    model = TimingCNN()
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
    history = []
    for _ in range(epochs):
        total = 0.0
        for batch in torch.randperm(len(x)).split(32):
            total += len(batch) * train_step(model, x[batch], y[batch], w[batch], optimizer)
            if time.monotonic() - start > 600:
                raise TimeoutError("CPU training exceeded 10 minutes")
        history.append(total / len(x))
    return model.eval(), history


@torch.inference_mode()
def predict_offsets(model, windows):
    """Map rows to integer milliseconds, abstaining on flat waveforms."""
    result = []
    for start in range(0, len(windows), 32):
        x = normalize(windows[start:start + 32])
        scores = model(x)
        if not torch.isfinite(scores).all():
            raise FloatingPointError("nonfinite timing score")
        offsets = scores.argmax(dim=1) - 200
        result.extend(int(o) if wave.any() else None for o, wave in zip(offsets, x))
    return result


CONTRACT = {
    "architecture": "hammer-conv1d-v1", "sample_rate_hz": 1000,
    "samples": 801, "radius_ms": 200, "guard_ms": 3000,
    "offset": "arrival_minus_trigger", "normalization": "median_then_absolute_peak",
    "picker": asdict(hp.Config()),
}
KINDS = ("synthetic", "evaluation", "exploratory")


def save_picker(model, directory, *, kind="synthetic", seed=11):
    """Write a new local directory without executable model objects."""
    if kind not in KINDS:
        raise ValueError("unsupported bundle kind")
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=False)
    path = folder / "weights.safetensors"
    save_file(model.state_dict(), str(path))
    metadata = dict(CONTRACT, kind=kind, seed=seed, torch_version=str(torch.__version__),
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    (folder / "config.json").write_text(json.dumps(metadata, indent=2) + "\n")


def load_picker(directory=None, *, allow_demo=False):
    """Load a trusted local bundle, or use the classical algorithm alone."""
    if directory is None:
        return Picker(None, "classical")
    folder = Path(directory)
    meta = json.loads((folder / "config.json").read_text())
    if any(meta.get(k) != v for k, v in CONTRACT.items()) or meta.get("kind") not in KINDS:
        raise ValueError("incompatible picker bundle")
    if meta["kind"] == "synthetic" and not allow_demo:
        raise ValueError("synthetic demo weights require allow_demo=True")
    path = folder / "weights.safetensors"
    if hashlib.sha256(path.read_bytes()).hexdigest() != meta["sha256"]:
        raise ValueError("weights checksum mismatch")
    model = TimingCNN()
    model.load_state_dict(load_file(str(path)), strict=True)
    return Picker(model.eval(), meta["kind"] + "-" + meta["sha256"][:12])


def adjusted_offset(proposal, correction_ms):
    offset = proposal.sample - proposal.trigger
    if proposal.status == "onset":
        return min(200, max(-200, offset + correction_ms))
    return offset


def select_times(proposals, offsets, method, correction_ms=0, *, unresolved_only=False):
    """Retime eligible triggers, then apply spacing before the scoring guard."""
    if unresolved_only:
        retimed = [retime(p, offsets.get(p.trigger)) for p in proposals]
        return hp.suppress(retimed, hp.Config())

    retimed = []
    for p in proposals:
        shift = p.sample - p.trigger
        if p.trigger in offsets and p.status not in ("edge", "flat_reference"):
            if method == "cnn" and offsets[p.trigger] is not None:
                shift = offsets[p.trigger]
            elif method == "corrected":
                shift = adjusted_offset(p, correction_ms)
        retimed.append(hp.Proposal(p.trigger + shift, p.trigger, p.status, p.contrast))
    return hp.suppress(retimed, hp.Config())


def candidates(trace, model):
    """Generate all windows without markers. Retain the classical rejection gate."""
    cfg = hp.Config()
    triggers = hp.triggers(trace, cfg)
    centers, x = extract_windows(trace, triggers)
    offsets = predict_offsets(model, x) if model is not None else [None] * len(centers)
    proposals = [p for i in triggers if (p := hp.refine(trace.data, i, cfg)) is not None]
    return proposals, dict(zip(centers.tolist(), offsets, strict=True))


def _records(trace, role, digest, offset, proposals, offsets, method, version, *, unresolved_only):
    start = trace.stats.starttime.ns
    raw = {p.trigger: p for p in proposals}
    rows = []
    for p in select_times(proposals, offsets, method, unresolved_only=unresolved_only):
        trigger_ns = start + p.trigger * MS
        shift = offsets.get(p.trigger)
        reason = ""
        if method == "cnn":
            if p.trigger not in offsets:
                reason = "outside_guard"
            elif p.status in ("edge", "flat_reference"):
                reason = p.status
            elif shift is None:
                reason = "flat_window"
            elif unresolved_only and not route(p, shift):
                reason = "onset_kept"
        rows.append(dict(
            role=role, trace_id=trace.id, source_sha256=digest,
            source_sample_index=offset + p.sample, utc_ns=start + p.sample * MS,
            trigger_ns=trigger_ns, classical_ns=start + raw[p.trigger].sample * MS,
            cnn_ns=None if shift is None else trigger_ns + shift * MS,
            refinement_status=p.status, method="classical" if reason else method,
            model_id=version, fallback_reason=reason, pair_status="not_requested",
            pair_id=None, lag_ns=None,
        ))
    return rows


class Picker:
    """Local offline predictions. Each output time is a proposal for review."""

    def __init__(self, model, version):
        self.model = model
        self.version = version

    def predict(self, original, calibration=None, max_delay_ms=None, *, unresolved_only=False):
        """Return review proposals, optionally applying CNN timing only to unresolved picks."""
        if unresolved_only and self.model is None:
            raise ValueError("unresolved_only requires a loaded model")
        if max_delay_ms is not None and (
            calibration is None or not math.isfinite(max_delay_ms) or max_delay_ms <= 0
        ):
            raise ValueError("pairing requires two recordings and a positive finite delay")
        first, digest = _read_source(Path(original))
        traces, hashes, offsets = [first], [digest], [0]
        if calibration is not None:
            second, other_digest = _read_source(Path(calibration))
            traces, offsets = _trim_shared(first, second)
            hashes.append(other_digest)
        groups = []
        method = "classical" if self.model is None else "cnn"
        for i, trace in enumerate(traces):
            if len(trace) < 6001:
                raise ValueError("need a sample inside both 3 s guards")
            proposals, shifts = candidates(trace, self.model)
            groups.append(_records(
                trace, ("original", "calibration")[i], hashes[i], offsets[i], proposals,
                shifts, method, self.version, unresolved_only=unresolved_only,
            ))
        if max_delay_ms is not None:
            _associate(*groups, math.floor(max_delay_ms) * MS)

        fields = ("role", "trace_id", "source_sha256", "source_sample_index", "utc_ns",
                  "trigger_ns", "classical_ns", "cnn_ns", "refinement_status", "method",
                  "model_id", "fallback_reason", "pair_status", "pair_id", "lag_ns")
        # Avoid a float intermediate when one receiver lacks a paired timestamp.
        rows = [r for group in groups for r in group]
        columns = {k: [r[k] for r in rows] for k in fields}
        for name in (*fields[3:8], "pair_id", "lag_ns"):
            columns[name] = pd.array(columns[name], dtype="Int64")
        return pd.DataFrame(columns)
