"""Experimental first-motion timing on trigger-centered 1 kHz waveforms."""

from collections.abc import Sequence
from dataclasses import replace

import torch
from torch import Tensor, nn

from .hammer_onset_experiment import corroborated_offsets, local_aic_offset
from .hammer_picker import Proposal


class FirstMotionCNN(nn.Module):
    """Predict the first receiver's arrival on the central 401 samples.

    Input is (batch, 1, 801) or a synchronized (batch, 2, 801) pair. Swap the
    receiver order for the partner prediction. Logit i represents sample i+200
    in the input, i.e. i-200 ms from the trigger. Enable the extra null class
    only for folds with explicitly reviewed no-onset examples.
    """

    def __init__(self, paired: bool = False, allow_null: bool = False):
        super().__init__()
        self.receivers = 2 if paired else 1
        layers: list[nn.Module] = []
        for dilation in (1, 2, 4, 8, 16, 32):
            channels = 1 if dilation == 1 else 16
            layers.append(nn.Conv1d(channels, 16, 9, dilation=dilation, padding="same"))
            layers.append(nn.ReLU())
        self.encoder = nn.Sequential(*layers)
        self.time_head = nn.Conv1d(16 * self.receivers, 1, 1)
        self.null_head = nn.Linear(16 * self.receivers, 1) if allow_null else None

    def forward(self, raw: Tensor) -> Tensor:
        """Return unnormalized logits, with the optional null at index 401."""
        if raw.ndim != 3 or raw.shape[1:] != (self.receivers, 801):
            raise ValueError(f"expected (batch, {self.receivers}, 801) waveforms")
        centered = raw - raw[..., :200].mean(dim=-1, keepdim=True)
        peak = centered.abs().amax(dim=-1, keepdim=True)
        scaled = centered / torch.where(peak > 0, peak, 1.0)

        # Encode each trace with identical weights and retain aligned sample times.
        encoded = self.encoder(scaled.reshape(-1, 1, 801))
        features = encoded.reshape(raw.size(0), 16 * self.receivers, 801)[:, :, 200:601]
        logits = self.time_head(features).squeeze(1)
        if self.null_head is not None:
            null = self.null_head(features.mean(dim=-1))
            logits = torch.cat((logits, null), dim=1)
        return logits


def interval_loss(logits: Tensor, lo: Tensor, hi: Tensor) -> Tensor:
    """Return each row's negative log probability of the inclusive [lo, hi].

    Supply one integer index per bound per row. Point labels use lo == hi.
    Only [401, 401] denotes reviewed absence in a model with a null head.
    Callers select eligible labels and apply per-event weights before reduction.
    """
    if logits.ndim != 2 or logits.size(1) not in (401, 402):
        raise ValueError("expected (batch, 401) or (batch, 402) logits")
    if lo.shape != logits.shape[:1] or hi.shape != lo.shape:
        raise ValueError("expected one interval per row")
    if lo.dtype not in (torch.int32, torch.int64) or hi.dtype not in (torch.int32, torch.int64):
        raise ValueError("interval bounds must be integer indices")
    if ((lo < 0) | (hi < lo) | (hi >= logits.size(1)) | ((hi == 401) & (lo != hi))).any():
        raise ValueError("expected an inclusive interval in 0..400 or a standalone null")
    indices = torch.arange(logits.size(1), device=logits.device)
    inside = (indices >= lo[:, None]) & (indices <= hi[:, None])
    log_prob = logits.log_softmax(dim=1)
    return -torch.logsumexp(log_prob.masked_fill(~inside, -torch.inf), dim=1)


def fit_first_motion(
    windows: Tensor,
    lo: Tensor,
    hi: Tensor,
    weights: Tensor,
    *,
    seed: int = 11,
    epochs: int = 15,
    allow_null: bool = False,
) -> tuple[FirstMotionCNN, list[float]]:
    """Fit a CPU timer on one training fold of trigger-centered windows.

    Pass 881 samples per channel so that each 801-sample crop can shift by
    up to 40 ms. Bounds index the unshifted central 401 samples (200 is the
    trigger). Pass equal bounds for a point. Only explicit reviewed absence
    may use 401. Exclude unresolved events and intervals wider than 10 ms.
    The caller groups recordings before augmentation and supplies positive
    weights that sum to the same amount per event across repeated windows.
    """
    import numpy as np

    if windows.ndim != 3 or windows.shape[1] not in (1, 2) or windows.shape[2] != 881:
        raise ValueError("expected (batch, 1 or 2, 881) raw samples")
    n = len(windows)
    if not n or epochs < 1 or not all(x.device.type == "cpu" for x in (windows, lo, hi, weights)):
        raise ValueError("use nonempty CPU tensors and positive epochs")
    if not torch.isfinite(windows).all() or not (windows[:, 0].amax(1) > windows[:, 0].amin(1)).all():
        raise ValueError("expected finite windows with a nonflat target trace")
    if weights.shape != (n,) or not torch.isfinite(weights).all() or (weights <= 0).any():
        raise ValueError("supply one finite positive weight per window")
    # Check the original bounds before any augmentation can shift a label into range.
    interval_loss(torch.zeros(n, 402 if allow_null else 401), lo, hi)
    absent = lo == 401
    if allow_null and (not absent.any() or absent.all()):
        raise ValueError("null training needs both reviewed absences and visible arrivals")
    if ((hi - lo) > 10).any():
        raise ValueError("exclude intervals wider than 10 ms from precise timing")
    raw = windows.detach().float()
    # Normalize once, before rounding event weights to the model dtype.
    weight = weights.detach().double()
    weight = (weight / weight.mean()).float()
    rng = np.random.default_rng(seed)
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(seed)
        model = FirstMotionCNN(paired=raw.size(1) == 2, allow_null=allow_null)
    optimizer = torch.optim.Adam(model.parameters(), lr=0.001)
    history = []
    for _ in range(epochs):
        # A reviewed absence covers only the original search region.
        left = torch.where(absent, 0, (hi - 400).clamp_min(-40))
        right = torch.where(absent, 0, lo.clamp_max(40))
        shift = torch.from_numpy(rng.integers(left.numpy(), right.numpy() + 1))
        indices = (shift + 40)[:, None, None] + torch.arange(801)
        x = raw.gather(2, indices.expand(-1, raw.size(1), -1))
        total = 0.0
        for batch in np.array_split(rng.permutation(n), (n + 31) // 32):
            optimizer.zero_grad()
            scores = model(x[batch])
            losses = interval_loss(scores, (lo - shift)[batch], (hi - shift)[batch])
            loss = (losses * weight[batch]).sum()
            if not torch.isfinite(loss):
                raise FloatingPointError("nonfinite first-motion loss")
            (loss / len(batch)).backward()
            optimizer.step()
            total += loss.item()
        history.append(total / n)
    return model.eval(), history


@torch.inference_mode()
def retime_hybrid(
    proposals: Sequence[Proposal],
    windows: Tensor,
    models: Sequence[nn.Module],
    *,
    timer: str = "cnn",
) -> list[Proposal]:
    """Experimentally retime aligned proposals before spacing, preserving order.

    Supply one trigger-centered 801-sample window per proposal, target trace
    first. Average model probabilities. Keep the classical time unless at least
    half the mass is within 5 ms of the mode and local AIC corroborates it.
    The AIC control uses the same selection and changes only the final timer.
    """
    if not models or timer not in ("cnn", "aic"):
        raise ValueError("supply trained models and select 'cnn' or 'aic'")
    if (windows.ndim != 3 or windows.size(0) != len(proposals)
            or windows.size(1) not in (1, 2) or windows.size(2) != 801):
        raise ValueError("expected one 801-sample window per proposal")
    if not proposals:
        return []

    distributions = []
    for model in models:
        logits = model(windows)
        if logits.shape not in ((len(proposals), 401), (len(proposals), 402)):
            raise ValueError("expected 401 time scores and an optional null score per window")
        if not torch.isfinite(logits).all():
            raise ValueError("nonfinite model scores")
        distributions.append(logits.softmax(dim=1))
    probs = torch.stack(distributions).mean(dim=0).cpu()
    result = list(proposals)
    for i, (p, prob) in enumerate(zip(proposals, probs, strict=True)):
        mode = int(prob.argmax())
        if mode == 401 or prob[max(0, mode - 5):min(401, mode + 6)].sum() < 0.5:
            continue
        aic = local_aic_offset(windows[i, 0].cpu().numpy())
        offsets = corroborated_offsets(p, mode - 200, aic)
        if offsets is not None:
            offset = offsets[0] if timer == "cnn" else offsets[1]
            result[i] = replace(p, sample=p.trigger + offset)
    return result
