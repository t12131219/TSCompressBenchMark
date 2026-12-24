"""Trend, smoothness and transform-domain features."""

import json

import numpy as np
from scipy.fft import dct, rfft
from scipy.interpolate import CubicSpline
from scipy.ndimage import uniform_filter1d
from scipy.signal import find_peaks
from ._complexity import _entropy

try:
    import pywt
except ImportError:
    pywt = None


def linear_residual(x):
    centered = x - x.mean()
    if len(x) < 2:
        return centered, np.zeros(len(x))
    t = np.linspace(-1, 1, len(x))
    return centered - t * (np.sum(t * centered) / np.sum(t**2)), t


def _strength(residual, component):
    total = np.var(residual + component)
    return np.clip(1 - np.var(residual) / total, 0, 1) if total else 0.0


def frequency_features(x, offset):
    residual, t = linear_residual(x)
    start = max(0, (len(x) - 65536) // 2)
    window = residual[start:start + 65536]
    power = abs(rfft(window)) ** 2
    power[0] = 0
    periods = []
    dominant = None
    total = power.sum()
    has_spectrum = total > np.finfo(float).eps**2 * np.sum((x - x.mean())**2) * len(x)
    if has_spectrum:
        peaks = find_peaks(np.r_[power, 0])[0]
        peaks = peaks[power[peaks] > power.max() * 1e-12]
        strongest = peaks[np.argsort(-power[peaks], kind="stable")[:3]]
        if len(strongest):
            periods = len(window) / strongest
            dominant = strongest[0] / len(window)
    levels = x[start:start + len(window)]
    spectrum = np.abs(rfft(levels - levels.mean())[1:])**2
    spectral_entropy = _entropy(spectrum) if spectrum.sum() else None

    coeff = dct(x, norm="ortho")
    coeff[0] += offset * np.sqrt(len(x))
    energy = np.sort(coeff**2)[::-1].cumsum()
    result = dict(top3_periods=json.dumps(list(periods)), dominant_freq=dominant,
                  spectral_entropy=spectral_entropy, dct_max=np.max(np.abs(coeff)), dct_std=coeff.std())
    if energy[-1] > 0:
        result['ec_k'] = energy[min(9, len(x) - 1)] / energy[-1]
        for name, fraction in (('k_95', .95), ('k_99', .99), ('k_999', .999)):
            result[name] = np.searchsorted(energy, fraction * energy[-1]) + 1
            result[f'{name}_ratio'] = result[name] / len(x)
        result['wavelet_lowfreq_energy_ratio'] = _wavelet_ratio(x + offset)
    period = int(round(periods[0])) if len(periods) else None
    return result, residual, t, period


def _wavelet_ratio(x):
    if np.ptp(x) == 0:
        return 1.0
    if pywt is not None and len(x) >= 8:
        wavelet = pywt.Wavelet("db4")
        level = min(4, pywt.dwt_max_level(len(x), wavelet.dec_len))
        energies = [np.sum(c*c) for c in pywt.wavedec(x, wavelet, level=level)]
        return energies[0] / sum(energies)
    pairs = x[:len(x) // 2 * 2].reshape(-1, 2).sum(axis=1)
    low = np.sum(pairs**2) / 2 + (x[-1]**2 if len(x) % 2 else 0)
    return np.clip(low / np.sum(x*x), 0, 1)


def block_dct_features(runs, offset):
    ratios = []
    for run in runs:
        full = len(run) // 64 * 64
        blocks = (run[:full].reshape(-1, 64), run[None, full:])
        for block in blocks:
            if block.size:
                coeff = dct(block, norm="ortho")
                size = block.shape[1]
                coeff[:, 0] += offset * np.sqrt(size)
                energy = np.sort(coeff**2, axis=1)[:, ::-1].cumsum(axis=1)
                total = energy[:, -1]
                ratios.extend((np.count_nonzero(energy < .99 * total[:, None], axis=1) + (total > 0)) / size)
    return dict(block_dct_k99_ratio_mean=np.mean(ratios), block_dct_k99_ratio_p95=np.percentile(ratios, 95))


def trend_features(x, runs, diffs, residual, t, period):
    centered = x - x.mean()
    period = period if period is not None and 2 <= period <= len(x) // 2 else None
    trend = uniform_filter1d(centered, period or min(31, len(x)))
    if period and period % 2 == 0:
        trend = (trend + np.r_[trend[1:], trend[-1]]) / 2
    detrended = centered - trend
    seasonal = np.zeros_like(x)
    if period:
        phases = np.arange(len(x)) % period
        phase_mean = np.bincount(phases, detrended) / np.bincount(phases)
        seasonal = phase_mean[phases]
    remainder = detrended - seasonal
    quadratic = t*t - np.mean(t*t)
    unexplained = np.mean(residual*residual)
    gain = 0.
    if np.any(quadratic) and unexplained > np.finfo(float).eps * np.var(x):
        gain = np.mean(quadratic * residual)**2 / (np.mean(quadratic*quadratic) * unexplained)
    size = len(x)
    spike = np.var((remainder - remainder.mean())**2) * (size / ((size - 1)*(size - 2)))**2 if size > 2 else None
    turns = sum(np.count_nonzero((d[:-1] * d[1:]) < 0) for d in diffs)
    triplets = sum(max(len(r) - 2, 0) for r in runs)
    pairs = sum(map(len, diffs))
    mean = sum(r.sum() for r in runs) / sum(map(len, runs)) if runs else 0.0
    crossings = sum(np.count_nonzero((r[:-1] - mean) * (r[1:] - mean) < 0) for r in runs)
    extremes = points = 0
    for r in runs:
        if len(r) >= 3:
            z = r - r.mean()
            w = min(31, len(r))
            mu = uniform_filter1d(z, w)
            sd = np.sqrt(np.maximum(0., uniform_filter1d(z*z, w) - mu*mu))
            extremes += np.count_nonzero(np.abs(z - mu) > 1.96 * sd)
            points += len(z)
    return dict(seasonal_strength=_strength(remainder, seasonal),
                trend_strength=_strength(remainder, trend),
                linearity_r2=_strength(residual, centered - residual), curvature_gain=np.clip(gain, 0., 1.), spike=spike,
                turning_points_ratio=turns / triplets if triplets else None,
                peak_trough_ratio=extremes / points if points else None,
                zero_crossing_rate=crossings / pairs if pairs else None)


def _mean_absolute(arrays):
    count = sum(map(len, arrays))
    return sum(np.abs(a).sum() for a in arrays) / count if count else None


def mean_neighbor_deviation(second_diffs):
    value = _mean_absolute(second_diffs)
    return value / 2 if value is not None else None


def smoothness(runs, diff2s, iqr, std):
    errors, variances = [], []
    blocks = flat = 0
    threshold = 0.15 * (iqr or std)
    for run in runs:
        n = len(run)
        if n >= 3:
            t = np.arange(n)
            prediction = CubicSpline(t[::2], run[::2])(t[1::2])
            errors.append(run[1::2] - prediction)
        if n >= 2:
            z = run - run.mean()
            width = min(32, n)
            interior = slice(width // 2, n - (width - 1) // 2)
            local_mean = uniform_filter1d(z, width)[interior]
            second_moment = uniform_filter1d(z*z, width)[interior]
            variances.append(np.maximum(0, second_moment - local_mean**2))
        full = n // 32 * 32
        if full:
            spread = np.ptp(run[:full].reshape(-1, 32), axis=1)
            flat += np.count_nonzero(spread < threshold if threshold else spread == 0)
            blocks += full // 32
        if full < n:
            spread = np.ptp(run[full:])
            flat += spread < threshold if threshold else spread == 0
            blocks += 1
    second = _mean_absolute(diff2s)
    local_variance = _mean_absolute(variances)
    return dict(mnd=second / 2 if second is not None else None, mld=second,
                mnd_over_iqr=second / (2 * iqr) if second is not None and iqr else None,
                msd=_mean_absolute(errors), second_diff_abs_mean=second,
                local_var_mean=local_variance, const_block_ratio=flat / blocks,
                local_var_ratio=local_variance / std**2 if local_variance is not None and std else None)
