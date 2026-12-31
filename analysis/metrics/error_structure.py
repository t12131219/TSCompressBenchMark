"""Samplewise errors and their temporal and distributional structure."""

from pathlib import Path

import numpy as np
from scipy.signal import find_peaks, welch
from scipy.special import rel_entr
from scipy.stats import ks_2samp, wasserstein_distance

from analysis.features._complexity import histogram_edges
from analysis.features._drift import _window_divergences


def _pairs(x, x_hat, valid_mask=None):
    x, x_hat = np.asarray(x), np.asarray(x_hat)
    if x.ndim != 1 or x.shape != x_hat.shape:
        raise ValueError("x and x_hat must be one-dimensional arrays of equal length")
    valid = np.isfinite(x) & np.isfinite(x_hat)
    if valid_mask is not None:
        mask = np.asarray(valid_mask, dtype=bool)
        if mask.shape != x.shape:
            raise ValueError("valid_mask must contain one flag per original value")
        valid &= mask
    # Subtract before narrowing large integer values to float64.
    work_dtype = np.longdouble if x.dtype.kind in "iu" or x_hat.dtype.kind in "iu" else np.float64
    return (x.astype(work_dtype, copy=False), x_hat.astype(work_dtype, copy=False),
            valid)


def compute_tier1_extras(x, x_hat, *, epsilon_used=None, valid_mask=None) -> dict:
    """Measure x_hat - x over valid finite pairs; an omitted bound yields no exceedance rate."""
    if epsilon_used is not None and (not np.isfinite(epsilon_used) or epsilon_used < 0):
        raise ValueError("epsilon_used must be finite and nonnegative")
    raw, hat = np.asarray(x), np.asarray(x_hat)
    if raw.ndim != 1 or raw.shape != hat.shape:
        raise ValueError("x and x_hat must be one-dimensional arrays of equal length")
    result = dict.fromkeys(("mae", "mse", "max_abs_error", "rmse", "out_of_bound_ratio"))
    result["epsilon_used"] = None if epsilon_used is None else float(epsilon_used)
    if raw.dtype == hat.dtype and np.array_equal(raw, hat):
        has_valid = len(raw) > 0
        if has_valid and (raw.dtype.kind == "f" or valid_mask is not None):
            valid = np.isfinite(raw) if raw.dtype.kind == "f" else np.ones(len(raw), dtype=bool)
            if valid_mask is not None:
                mask = np.asarray(valid_mask, dtype=bool)
                if mask.shape != raw.shape:
                    raise ValueError("valid_mask must contain one flag per original value")
                valid &= mask
            has_valid = bool(np.any(valid))
        if has_valid:
            result.update(mae=0.0, mse=0.0, max_abs_error=0.0, rmse=0.0)
            if epsilon_used is not None:
                result["out_of_bound_ratio"] = 0.0
        return result
    x, x_hat, valid = _pairs(raw, hat, valid_mask)
    if np.any(valid):
        absolute = np.abs(x_hat[valid] - x[valid])
        mse = np.mean(absolute**2)
        result.update(mae=float(absolute.mean()), mse=float(mse),
                      max_abs_error=float(absolute.max()), rmse=float(np.sqrt(mse)))
        if epsilon_used is not None:
            result["out_of_bound_ratio"] = float(np.mean(absolute > epsilon_used))
    return result


def _moving_average(values, window):
    index = np.arange(len(values))
    left = np.maximum(0, index - window // 2)
    right = np.minimum(len(values), index + (window + 1) // 2)
    prefix = np.r_[0.0, np.cumsum(values)]
    return (prefix[right] - prefix[left]) / (right - left)


def _max_shift(values, lengths, window, bins):
    edges = histogram_edges(values, bins)
    shifts = [_window_divergences(run, edges, width)[:2]
              for run in np.split(values, np.cumsum(lengths)[:-1])
              if (width := min(window, len(run) // 4)) >= 4]
    return np.max(shifts, axis=0) if shifts else None


def _rmse(values):
    return float(np.sqrt(np.mean(values**2)))


def _similarity(x, y):
    denominator = np.linalg.norm(x) * np.linalg.norm(y)
    return float(np.clip(np.dot(x, y) / denominator, -1, 1)) if denominator else None


def _alpha(runs, width, variance):
    blocks = np.concatenate([r[:len(r) // width * width].reshape(-1, width).sum(axis=1)
                             for r in runs])
    if len(blocks) >= 2:
        return float(blocks.var(ddof=1) / (width * variance)) if variance else 0.0
    return None


def _spectral_fidelity(pairs):
    size = min(256, max((len(x) for x, _ in pairs), default=0))
    if size < 2:
        return None, None
    power = np.zeros((2, size // 2 + 1))
    for x, y in pairs:
        if len(x) >= 2:
            relative = np.asarray([x - x[0], y - y[0]], dtype=float)
            frequencies, spectra = welch(relative, nperseg=min(len(x), size), nfft=size)
            power += len(x) * spectra
    original, recovered = power
    norm = np.linalg.norm(original)
    relative = float(np.linalg.norm(original - recovered) / norm) if norm else None
    shift = (float(abs(frequencies[1 + np.argmax(original[1:])] - frequencies[1 + np.argmax(recovered[1:])]))
             if original[1:].any() and recovered[1:].any() else None)
    return relative, shift


def _moving_decomposition(values, period):
    trend = _moving_average(values, period)
    phase = np.arange(len(values)) % period
    cycle = np.bincount(phase, weights=np.asarray(values - trend, dtype=float)) / np.bincount(phase)
    return trend, (cycle - cycle.mean())[phase]


def _extrema_fidelity(pairs):
    total = matches = 0
    original_amp = recovered_amp = 0.0
    for x, y in pairs:
        for sign in (1, -1):
            peaks = find_peaks(sign * x, prominence=(None, None), wlen=65)
            recovered = find_peaks(sign * y, prominence=(None, None), wlen=65)
            _, left, right = np.intersect1d(peaks[0], recovered[0], return_indices=True)
            total += len(peaks[0])
            matches += len(left)
            original_amp += peaks[1]["prominences"][left].sum()
            recovered_amp += recovered[1]["prominences"][right].sum()
    return (matches / total if total else None,
            float(recovered_amp / original_amp) if original_amp else None)


def cross_channel_correlation_error(x, x_hat, valid_mask=None):
    """Compare correlation matrices over rows observed in every channel."""
    x, x_hat = np.asarray(x), np.asarray(x_hat)
    if x.ndim != 2 or x.shape != x_hat.shape or x.shape[1] < 2:
        return None
    valid = np.isfinite(x) & np.isfinite(x_hat)
    if valid_mask is not None:
        mask = np.asarray(valid_mask, dtype=bool)
        valid &= mask[:, None] if mask.ndim == 1 else mask
    rows = valid.all(axis=1)
    if rows.sum() < 2:
        return None
    if x.dtype == x_hat.dtype and np.array_equal(x[rows], x_hat[rows]):
        return 0.0

    def corr(values):
        work_dtype = np.longdouble if values.dtype.kind in "iu" else np.float64
        values = values[rows].astype(work_dtype, copy=False)
        centered = values - values.mean(axis=0)
        norms = np.linalg.norm(centered, axis=0)
        unit = np.divide(centered, norms, out=np.zeros_like(centered), where=norms > 0).astype(np.float64, copy=False)
        result = unit.T @ unit
        np.fill_diagonal(result, 1)
        return result

    return float(np.linalg.norm(corr(x) - corr(x_hat)) / x.shape[1])


def compute_tier2_error_structure(x, x_hat, *, valid_mask=None, block_window=16, kl_window=64,
                                 kl_bins=20, trend_window=15, acf_lags=(1, 2, 5)) -> dict:
    """Measure distortion on finite pairs, without joining runs across missing values.

    Multi-channel inputs use channel means for univariate metrics. The moving
    decomposition uses the trend window as its seasonal period. Extrema are
    matched by index and type; amplitude is measured by prominence.
    """
    if any(type(n) is not int or n < 1 for n in (block_window, kl_window, kl_bins, trend_window, *acf_lags)):
        raise ValueError("windows, bin counts and ACF lags must be positive")
    x, x_hat = np.asarray(x), np.asarray(x_hat)
    if x.ndim == 2 and x.shape == x_hat.shape and x.shape[1]:
        mask = None if valid_mask is None else np.asarray(valid_mask, dtype=bool)
        if mask is not None and mask.shape not in (x.shape, (len(x),)):
            raise ValueError("valid_mask must contain one flag per original value or row")
        channels = [compute_tier2_error_structure(x[:, i], x_hat[:, i],
                    valid_mask=mask[:, i] if mask is not None and mask.ndim == 2 else mask,
                    block_window=block_window, kl_window=kl_window, kl_bins=kl_bins,
                    trend_window=trend_window, acf_lags=acf_lags) for i in range(x.shape[1])]
        result = {key: float(np.mean(values)) if (values := [c[key] for c in channels if c[key] is not None])
                  else None for key in channels[0]}
        result["corr_matrix_fro_err"] = cross_channel_correlation_error(x, x_hat, mask)
        return result
    x, x_hat, valid = _pairs(x, x_hat, valid_mask)
    result = dict.fromkeys(("error_bias", "error_var", "data_error_cov", "spatial_corr_alpha",
                            "spatial_corr_alpha_4", "spatial_corr_alpha_16", "spatial_corr_alpha_64",
                            "delta_max_kl_shift", "delta_max_js_shift", "kl_divergence", "trend_rmse", "remainder_rmse",
                            "error_lowpass_rmse", "error_highpass_rmse", "stl_trend_rmse", "stl_seasonal_rmse",
                            "wasserstein_1", "wasserstein_1_over_iqr", "ks_stat", "psd_rel_l2_err",
                            "dominant_freq_shift", "pearson_r", "cosine_similarity", "abs_error_q99",
                            "abs_error_q999", "top1pct_peak_mae", "top1pct_peak_rmse", "local_extrema_recall",
                            "local_extrema_amp_ratio", "corr_matrix_fro_err", "error_skew", "error_kurt",
                            "error_q05", "error_q50", "error_q95", *(f"error_acf_{lag}" for lag in acf_lags)))
    if block_window not in (4, 16, 64):
        result[f"spatial_corr_alpha_{block_window}"] = None
    if not np.any(valid):
        return result
    spans = np.flatnonzero(np.diff(valid, prepend=False, append=False)).reshape(-1, 2)
    lengths = spans[:, 1] - spans[:, 0]
    boundaries = np.cumsum(lengths)[:-1]
    x, x_hat = x[valid], x_hat[valid]
    period = max(3, trend_window)
    # Fast-path for bit/value-exact lossless reconstructions: avoids multi-GB sliding
    # allocations on S4_ultralong streams and large scientific fields.
    if np.array_equal(x, x_hat):
        has_var = bool(len(x) > 1 and np.any(x != x[0]))
        has_nz = bool(np.any(x != 0))
        q1, q3 = np.quantile(x, [.25, .75])
        shifts_ok = bool(np.any(np.minimum(kl_window, lengths // 4) >= 4))
        stl_ok = bool(np.any(lengths >= 2 * period))
        has_extrema = has_var and any(
            len(find_peaks(run)[0]) or len(find_peaks(-run)[0])
            for run in np.split(x, boundaries) if len(run) >= 3
        )
        result.update(
            error_bias=0.0,
            error_var=0.0 if len(x) > 1 else None,
            data_error_cov=0.0 if len(x) > 1 else None,
            delta_max_kl_shift=0.0 if shifts_ok else None,
            delta_max_js_shift=0.0 if shifts_ok else None,
            kl_divergence=0.0,
            trend_rmse=0.0, remainder_rmse=0.0, error_lowpass_rmse=0.0, error_highpass_rmse=0.0,
            stl_trend_rmse=0.0 if stl_ok else None, stl_seasonal_rmse=0.0 if stl_ok else None,
            error_q05=0.0, error_q50=0.0, error_q95=0.0, abs_error_q99=0.0, abs_error_q999=0.0,
            wasserstein_1=0.0, wasserstein_1_over_iqr=0.0 if q3 > q1 else None, ks_stat=0.0,
            pearson_r=1.0 if has_var else None, cosine_similarity=1.0 if has_nz else None,
            psd_rel_l2_err=0.0 if has_var else None, dominant_freq_shift=0.0 if has_var else None,
            top1pct_peak_mae=0.0, top1pct_peak_rmse=0.0,
            local_extrema_recall=1.0 if has_extrema else None,
            local_extrema_amp_ratio=1.0 if has_extrema else None,
        )
        for width in {4, 16, 64, block_window}:
            result[f"spatial_corr_alpha_{width}"] = 0.0 if int(np.sum(lengths // width)) >= 2 else None
        result["spatial_corr_alpha"] = result["spatial_corr_alpha_16"]
        return result

    error = x_hat - x
    bias = error.mean()
    centered = error - bias
    variance = np.mean(centered**2)
    sample_var = centered.var(ddof=1) if len(error) > 1 else None
    runs = np.split(error, boundaries)
    centered_runs = np.split(centered, boundaries)
    pairs = list(zip(np.split(x, boundaries), np.split(x_hat, boundaries)))
    trends = np.concatenate([_moving_average(r, trend_window) for r in runs])
    q05, q50, q95 = np.quantile(error, (0.05, 0.5, 0.95))
    q99, q999 = np.quantile(abs(error), (.99, .999))
    # Cap heavy sliding-window / sort / peak-prominence routines to a deterministic
    # central 200k-point window to prevent multi-GB allocations on multi-million-point fields.
    heavy_cap = 200_000
    if len(x) > heavy_cap:
        start = (len(x) - heavy_cap) // 2
        hx, hy = x[start:start + heavy_cap], x_hat[start:start + heavy_cap]
        h_lengths = np.array([len(hx)], dtype=np.int64)
        h_pairs = [(hx, hy)]
    else:
        hx, hy, h_lengths, h_pairs = x, x_hat, lengths, pairs
    shifts = [_max_shift(v, h_lengths, kl_window, kl_bins) for v in (hx, hy)]
    kl_shift, js_shift = (map(float, abs(shifts[1] - shifts[0])) if shifts[0] is not None else (None, None))
    edges = histogram_edges(np.array([min(x.min(), x_hat.min()), max(x.max(), x_hat.max())]), kl_bins)
    p, q = (np.bincount(np.searchsorted(edges, v), minlength=len(edges) + 1) + 0.5 for v in (x, x_hat))
    denominator = np.sum(centered**2)
    z = centered / np.sqrt(variance) if variance else centered
    low, high = _rmse(trends), _rmse(error - trends)
    x_centered, y_centered = x - x.mean(), x_hat - x_hat.mean()
    q1, q3 = np.quantile(x, [.25, .75])
    # Translate before SciPy converts integers to float64.
    emd = wasserstein_distance(hx - hx[0], hy - hx[0])
    peaks = max(1, (len(x) + 99) // 100)
    deviations = abs(x - np.median(x))
    threshold = np.partition(deviations, -peaks)[-peaks]
    indices = np.flatnonzero(deviations > threshold)
    indices = np.r_[indices, np.flatnonzero(deviations == threshold)[:peaks - len(indices)]]
    psd_error, freq_shift = _spectral_fidelity(h_pairs)
    recall, amp_ratio = _extrema_fidelity(h_pairs)
    result.update(error_bias=float(bias), error_var=float(sample_var) if sample_var is not None else None,
                  data_error_cov=float(np.dot(x_centered, centered) / (len(x) - 1)) if len(x) > 1 else None,
                  delta_max_kl_shift=kl_shift, delta_max_js_shift=js_shift,
                  kl_divergence=float(rel_entr(p / p.sum(), q / q.sum()).sum()),
                  trend_rmse=low, remainder_rmse=high, error_lowpass_rmse=low, error_highpass_rmse=high,
                  error_skew=float(np.mean(z**3)) if variance else 0.0,
                  error_kurt=float(np.mean(z**4) - 3) if variance else 0.0,
                  error_q05=float(q05), error_q50=float(q50), error_q95=float(q95),
                  abs_error_q99=float(q99), abs_error_q999=float(q999),
                  wasserstein_1=float(emd), wasserstein_1_over_iqr=float(emd / (q3 - q1)) if q3 > q1 else None,
                  ks_stat=float(ks_2samp(hx, hy, method="asymp" if len(hx) > 10000 else "exact").statistic),
                  pearson_r=_similarity(x_centered, y_centered), cosine_similarity=_similarity(x, x_hat),
                  psd_rel_l2_err=psd_error, dominant_freq_shift=freq_shift,
                  top1pct_peak_mae=float(abs(error[indices]).mean()), top1pct_peak_rmse=_rmse(error[indices]),
                  local_extrema_recall=recall, local_extrema_amp_ratio=amp_ratio)
    for width in {4, 16, 64, block_window}:
        result[f"spatial_corr_alpha_{width}"] = _alpha(centered_runs, width, sample_var)
    result["spatial_corr_alpha"] = result["spatial_corr_alpha_16"]
    components = [np.subtract(_moving_decomposition(a, period), _moving_decomposition(b, period))
                  for a, b in h_pairs if len(a) >= 2 * period]
    if components:
        trend, seasonal = np.concatenate(components, axis=1)
        result.update(stl_trend_rmse=_rmse(trend), stl_seasonal_rmse=_rmse(seasonal))
    for lag in acf_lags:
        adjacent = [r for r in centered_runs if len(r) > lag]
        if adjacent:
            result[f"error_acf_{lag}"] = (float(sum(np.dot(r[lag:], r[:-lag]) for r in adjacent) / denominator)
                                          if denominator else 0.0)
    return result


def save_error_sequence(path, e):
    """Save a numeric error sequence at the supplied path in NumPy format."""
    with Path(path).open("wb") as stream:
        np.save(stream, np.asarray(e), allow_pickle=False)


def load_error_sequence(path):
    """Read a NumPy error sequence."""
    return np.load(path, allow_pickle=False)
