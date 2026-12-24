"""CPU classifier for waveform windows from two aligned 1 kHz receivers."""

from pathlib import Path

import numpy as np
import torch
from safetensors import safe_open
from safetensors.torch import save
from torch import nn

RADIUS = 400
SAMPLES = 2 * RADIUS + 1
BATCH_SIZE = 64
ARCHITECTURE = "hammer-pair-conv1d-v1"


def _features(x):
    # Work in float64 so centering and squaring stay finite for float32 inputs.
    raw = x.to(dtype=torch.float64)
    centered = raw - raw[..., :200].mean(dim=-1, keepdim=True)
    peak = centered.abs().amax(dim=-1, keepdim=True)
    normalized = centered / torch.where(peak > 0, peak, 1.0)
    noise = centered[..., :200].square().mean(dim=-1).sqrt()
    signal = centered[..., 300:660].square().mean(dim=-1).sqrt()
    floor = (peak.squeeze(-1) * 1e-6).clamp_min(1e-12)
    return normalized.to(dtype=torch.float32), (signal / torch.maximum(noise, floor)).float()


class PairCNN(nn.Module):
    """Return one logit per raw float32 waveform pair of shape (2, 801)."""

    def __init__(self):
        super().__init__()
        self.features = nn.Sequential(
            nn.Conv1d(2, 12, 15, stride=2, padding=7), nn.ReLU(), nn.MaxPool1d(2),
            nn.Conv1d(12, 20, 9, stride=2, padding=4), nn.ReLU(), nn.MaxPool1d(2),
            nn.Conv1d(20, 32, 7, stride=2, padding=3), nn.ReLU(), nn.MaxPool1d(2),
            nn.AdaptiveAvgPool1d(4),
            nn.Flatten(start_dim=1),
        )
        self.head = nn.Sequential(nn.Linear(32 * 4 + 2, 32), nn.ReLU(), nn.Linear(32, 1))

    def forward(self, x):
        if (
            x.ndim != 3 or x.shape[1:] != (2, SAMPLES)
            or x.dtype != torch.float32 or not torch.isfinite(x).all()
        ):
            raise ValueError("expected finite float32 waveforms of shape (batch, 2, 801)")
        waveform, ratios = _features(x)
        return self.head(torch.cat((self.features(waveform), ratios.log1p()), dim=1)).squeeze(-1)


def _waveforms(windows):
    values = np.asarray(windows)
    if (
        values.ndim != 3 or values.shape[1:] != (2, SAMPLES)
        or values.dtype.kind not in "fiu" or np.ma.is_masked(windows)
    ):
        raise ValueError("expected unmasked numerical waveforms of shape (batch, 2, 801)")
    with np.errstate(over="ignore", invalid="ignore"):
        values = np.array(values, dtype=np.float32, order="C", copy=True)
    if not np.isfinite(values).all():
        raise ValueError("expected finite float32 waveform samples")
    return torch.from_numpy(values)


@torch.inference_mode()
def strength(windows):
    """Return the geometric mean of the two central-to-background RMS ratios."""
    x = _waveforms(windows)
    parts = []
    for batch in x.split(BATCH_SIZE):
        _, ratios = _features(batch)
        parts.append(ratios.prod(dim=1).sqrt())
    return torch.cat(parts).numpy()


def fit(windows, labels, *, seed=11, epochs=15):
    """Fit a CPU pair classifier using only the supplied labeled examples."""
    x = _waveforms(windows)
    y = np.asarray(labels)
    if (
        y.shape != (len(x),) or y.dtype.kind not in "biuf" or np.ma.is_masked(labels)
        or not np.isin(y, (0, 1)).all() or len(np.unique(y)) != 2
    ):
        raise ValueError("expected one binary label per window and examples from both classes")
    if not isinstance(epochs, (int, np.integer)) or isinstance(epochs, bool) or epochs < 1:
        raise ValueError("epochs must be a positive integer")
    targets = torch.from_numpy(np.array(y, dtype=np.float32, copy=True))
    positives = int(y.sum())
    criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor((len(x) - positives) / positives))
    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(seed)
        model = PairCNN()
    generator = torch.Generator().manual_seed(seed)
    optimizer = torch.optim.Adam(model.parameters(), lr=.001)
    history = []
    for _ in range(epochs):
        total = 0.0
        for indices in torch.randperm(len(x), generator=generator).split(BATCH_SIZE):
            batch = x[indices]
            swaps = torch.rand(len(batch), generator=generator) < .5
            batch[swaps] = batch[swaps].flip(1)
            optimizer.zero_grad()
            loss = criterion(model(batch), targets[indices])
            if not torch.isfinite(loss):
                raise FloatingPointError("nonfinite pair classifier loss")
            loss.backward()
            optimizer.step()
            total += len(indices) * loss.item()
        history.append(total / len(x))
    return model.eval(), history


@torch.inference_mode()
def predict_scores(model, windows):
    """Average sigmoid scores for the two possible receiver orders."""
    x = _waveforms(windows)
    scores = [(model(batch).sigmoid() + model(batch.flip(1)).sigmoid()) / 2
              for batch in x.split(BATCH_SIZE)]
    result = torch.cat(scores)
    if not torch.isfinite(result).all():
        raise FloatingPointError("nonfinite pair classifier score")
    return result.numpy()


def save_model(model, path):
    """Write a new local safetensors file with an architecture identifier."""
    payload = save(model.state_dict(), metadata={"architecture": ARCHITECTURE})
    with Path(path).open("xb") as stream:
        stream.write(payload)


def load_model(path):
    """Load a CPU classifier from its safetensors file."""
    with safe_open(path, framework="pt", device="cpu") as weights:
        if (weights.metadata() or {}).get("architecture") != ARCHITECTURE:
            raise ValueError("incompatible pair classifier architecture")
        state = {name: weights.get_tensor(name) for name in weights.keys()}
    model = PairCNN()
    model.load_state_dict(state, strict=True)
    return model.eval()


def score_traces(model, original, calibration, centers):
    """Score full windows centered on integer samples of two aligned traces."""
    if (
        original.id == calibration.id or original.stats.starttime.ns != calibration.stats.starttime.ns
        or len(original) != len(calibration)
        or any(t.stats.sampling_rate != 1000 for t in (original, calibration))
    ):
        raise ValueError("expected distinct traces on the same aligned 1 kHz sample grid")
    for trace in (original, calibration):
        if np.ma.is_masked(trace.data) or not np.isfinite(trace.data).all():
            raise ValueError("expected continuous, finite traces")
    indices = np.asarray(centers)
    if (
        indices.ndim != 1 or np.ma.is_masked(centers)
        or (indices.size and indices.dtype.kind not in "iu")
    ):
        raise ValueError("expected integer center sample indices")
    if np.any(indices < RADIUS) or np.any(indices >= len(original) - RADIUS):
        raise ValueError("center needs at least 400 waveform samples on either side")
    if not indices.size:
        return np.empty(0, dtype=np.float32)
    scores = []
    for batch in np.array_split(indices, (len(indices) + BATCH_SIZE - 1) // BATCH_SIZE):
        samples = batch.astype(np.intp)[:, None] + np.arange(-RADIUS, RADIUS + 1)
        windows = np.stack((original.data[samples], calibration.data[samples]), axis=1)
        scores.append(predict_scores(model, windows))
    return np.concatenate(scores)
