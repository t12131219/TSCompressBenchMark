"""Adjacent-window KL divergence and CUSUM binary segmentation."""

import numpy as np
from scipy.special import rel_entr

from ._complexity import histogram_edges
from ._shape import linear_residual


def _window_shift(x, edges, *, window=64):
    """Fixed-window KL (nats) and moment drift used by error metrics."""
    width = min(window, len(x) // 4)
    if width < 4:
        return None, None
    kl, _, drift = _window_divergences(x, edges, width, symmetric=False)
    return kl, drift


def _window_divergences(x, edges, width, *, symmetric=True):
    symbols = np.searchsorted(edges, x)
    kl = js = drift = 0.0
    bins = np.arange(len(edges) + 1)
    # Evaluate every split between two complete adjacent windows.
    for start in range(0, len(x) - 2 * width + 1, 8192):
        stop = min(start + 8192, len(x) - 2 * width + 1)
        end = stop + 2 * width - 1
        block = x[start:end]
        membership = symbols[start:end, None] == bins
        counts = np.vstack((np.zeros(len(bins)), membership.cumsum(axis=0)))
        left = counts[width:-width] - counts[:-2 * width]
        right = counts[2 * width:] - counts[width:-width]
        denom = width + 0.5 * len(bins)
        p, q = (left + 0.5) / denom, (right + 0.5) / denom
        kl = max(kl, rel_entr(p, q).sum(axis=1).max())
        if symmetric:
            middle = (p + q) / 2
            js = max(js, (rel_entr(p, middle) + rel_entr(q, middle)).sum(axis=1).max() / 2)

        def moments(values):
            prefix = np.r_[0.0, np.cumsum(values)]
            return (prefix[width:] - prefix[:-width]) / width

        # Center locally before taking differences of second moments.
        block = block - block.mean()
        mean = moments(block)
        variance = np.maximum(0, moments(block**2) - mean**2)
        jump = abs(mean[width:] - mean[:-width])
        spread_jump = abs(np.sqrt(variance[width:]) - np.sqrt(variance[:-width]))
        drift = max(drift, (jump + spread_jump).max())
    return kl, js, drift


def _segment(x, std):
    pending = [x]
    changes = error = peak = 0.0
    while pending:
        part = pending.pop()
        n = len(part)
        if n >= 2 and std:
            cumulative = np.cumsum(part[:-1] - part.mean())
            if part is x:
                peak = np.max(np.abs(cumulative))
            if n >= 16:
                splits = np.arange(8, n - 7)
                contrast = np.abs(cumulative[splits - 1]) * np.sqrt(n / (splits.astype(float) * (n - splits)))
                best = np.argmax(contrast)
                if contrast[best] > 4 * std:
                    index = splits[best]
                    changes += 1
                    pending.extend((part[:index], part[index:]))
                    continue
        residual, _ = linear_residual(part)
        error += np.sum(residual**2)
    return changes, error, peak


def drift_features(x):
    n = len(x)
    kl = js = drift = None
    if n >= 16:
        width = n // 2 if n < 128 else int(np.clip(n // 20, 64, 1024))
        kl, js, drift = _window_divergences(x, histogram_edges(x), width)
        kl, js = kl / np.log(2), js / np.log(2)
    centered = x - x.mean()
    energy = np.sum(centered**2)
    std = np.sqrt(energy / len(x))
    r1 = np.clip(np.sum(centered[:-1] * centered[1:]) / energy, -.95, .95) if energy else 0.0
    long_run_std = std * np.sqrt((1 + r1) / (1 - r1))
    changes, error, peak = _segment(x, long_run_std)
    return dict(max_kl_shift=kl, max_js_shift=js,
                change_point_count=int(changes) if len(x) >= 16 else None,
                change_point_density=changes / len(x) if len(x) >= 16 else None,
                piecewise_linear_mse=error / len(x),
                rolling_mean_var_drift=(drift / std if std else 0.0) if drift is not None else None,
                cusum_peak=peak / long_run_std if long_run_std else 0.0)
