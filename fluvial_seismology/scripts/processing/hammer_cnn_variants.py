"""Experimental timing models for guarded 801-sample hammer windows."""

import random
import time

import numpy as np
import torch
from torch import nn

from .hammer_cnn import MS, TimingCNN, nearest_ms, normalize, predict_offsets, train_step


class MultiscaleTimingCNN(nn.Module):
    """Fuse short and dilated residual features at the original 1 kHz rate."""

    def __init__(self):
        super().__init__()
        self.stem = nn.Conv1d(1, 8, 9, padding=4)
        self.context = nn.ModuleList(
            nn.Conv1d(8, 8, 5, padding=2 * dilation, dilation=dilation)
            for dilation in (1, 4, 16, 64)
        )
        self.head = nn.Conv1d(16, 1, 1)

    def forward(self, x):
        if x.ndim != 3 or x.shape[1:] != (1, 801):
            raise ValueError("expected (batch, 1, 801) at 1 kHz")
        short = self.stem(x).relu()
        context = short
        for layer in self.context:
            context = (context + layer(context)).relu()
        # Radius 4 + 2 * (1 + 4 + 16 + 64) = 174. Every output is at
        # least 200 samples from the window edge and uses only native samples.
        return self.head(torch.cat((short, context), dim=1))[:, 0, 200:601]


def _normalize_background(windows):
    # Use float64 for the background statistics and subtraction in raw counts.
    x = torch.as_tensor(windows, dtype=torch.float64)
    if x.ndim != 3 or x.shape[1:] != (1, 801) or not torch.isfinite(x).all():
        raise ValueError("expected finite (batch, 1, 801) waveforms")
    background = x[..., :80]
    center = torch.quantile(background, 0.5, dim=-1, keepdim=True)
    mad = torch.quantile((background - center).abs(), 0.5, dim=-1, keepdim=True)
    return ((x - center) / mad.clamp_min(1.0)).clamp(-32.0, 32.0).float()


@torch.inference_mode()
def predict_variant(model, windows, *, variant):
    """Return signed millisecond offsets and abstain on flat windows."""
    if variant in ("interval", "multiscale"):
        return predict_offsets(model, windows)
    if variant != "background":
        raise ValueError(f"unknown timing variant {variant!r}")

    result = []
    for start in range(0, len(windows), 32):
        x = _normalize_background(windows[start:start + 32])
        scores = model(x)
        if not torch.isfinite(scores).all():
            raise FloatingPointError("nonfinite timing score")
        offsets = scores.argmax(dim=1) - 200
        result.extend(int(o) if wave.any() else None for o, wave in zip(offsets, x))
    return result


def make_model(variant):
    """Initialize the architecture for a fit or strict state-dict readback."""
    if variant in ("background", "interval"):
        return TimingCNN()
    if variant == "multiscale":
        return MultiscaleTimingCNN()
    raise ValueError(f"unknown timing variant {variant!r}")


def _interval_targets(interval_bounds, point_ms):
    bounds = np.asarray(interval_bounds)
    if (
        bounds.shape != (len(point_ms), 2) or bounds.dtype.kind not in "iu"
        or np.any((bounds < -200) | (bounds > 200))
        or np.any((bounds[:, 0] > point_ms) | (point_ms > bounds[:, 1]))
    ):
        raise ValueError("expected integer interval bounds within ±200 ms containing the rounded point")
    return torch.as_tensor(bounds.astype(np.int64) + 200)


def _interval_step(model, x, bounds, weights, optimizer):
    optimizer.zero_grad()
    log_probs = model(x).log_softmax(dim=1)
    bins = torch.arange(log_probs.shape[1], device=log_probs.device)
    outside = (bins < bounds[:, :1]) | (bins > bounds[:, 1:])
    losses = -log_probs.masked_fill(outside, -torch.inf).logsumexp(dim=1)
    loss = (losses * weights).mean()
    if not torch.isfinite(loss):
        raise FloatingPointError("nonfinite training loss")
    loss.backward()
    optimizer.step()
    return loss.item()


def fit_variant(windows, offsets_ns, weights, *, variant, seed, epochs=30, interval_bounds=None):
    """Fit one CPU timing arm on the caller's training group.

    For the interval arm, supply inclusive bounds in signed integer milliseconds
    from the trigger. Each bound pair contains the point rounded to its nearest
    sample. Use the same signed millisecond offset twice for point labels.
    """
    start = time.monotonic()
    if variant != "interval" and interval_bounds is not None:
        raise ValueError("interval bounds are only accepted by the interval variant")
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    model = make_model(variant)
    x = _normalize_background(windows) if variant == "background" else normalize(windows)
    offsets = np.asarray(offsets_ns)
    if (
        not len(x) or epochs < 1 or offsets.shape != (len(x),)
        or offsets.dtype.kind != "i" or np.any((offsets < -200 * MS) | (offsets > 200 * MS))
    ):
        raise ValueError("expected one signed integer offset within ±200 ms per training window")
    if not x.abs().amax(dim=-1).all():
        raise ValueError("flat training window")
    point_ms = nearest_ms(offsets.astype(np.int64))
    use_intervals = variant == "interval"
    y = _interval_targets(interval_bounds, point_ms) if use_intervals else torch.as_tensor(point_ms + 200)
    w = torch.as_tensor(weights, dtype=torch.float32)
    if w.shape != (len(x),) or not torch.isfinite(w).all() or (w <= 0).any():
        raise ValueError("expected a positive finite weight per training window")
    w = w / w.mean()

    step = _interval_step if use_intervals else train_step
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
    history = []
    for _ in range(epochs):
        total = 0.0
        for batch in torch.randperm(len(x)).split(32):
            total += len(batch) * step(model, x[batch], y[batch], w[batch], optimizer)
            if time.monotonic() - start > 600:
                raise TimeoutError("CPU training exceeded 10 minutes")
        history.append(total / len(x))
    return model.eval(), history
