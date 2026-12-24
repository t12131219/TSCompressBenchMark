"""Autocorrelation, unit-root tests and rescaled-range estimates."""

import numpy as np
from scipy.linalg import solve_toeplitz
from scipy.special import ndtr


def _acf(runs, max_lag):
    n = sum(map(len, runs))
    if n < 2 or max_lag < 1:
        return np.empty(0)
    mean = sum(r.sum() for r in runs) / n
    sums = np.zeros(max_lag + 1)
    pairs = np.zeros(max_lag + 1, dtype=int)
    for run in runs:
        r = run - mean
        k = min(len(r) - 1, max_lag)
        sums[0] += np.sum(r*r)
        sums[1:k + 1] += [np.sum(r[:-lag] * r[lag:]) for lag in range(1, k + 1)]
        pairs[:k + 1] += len(r) - np.arange(k + 1)
    result = sums[1:] / sums[0] if sums[0] else np.zeros(max_lag)
    result[pairs[1:] == 0] = np.nan
    return result


def _seasonal_acf(runs, period):
    n = sum(map(len, runs))
    mean = sum(r.sum() for r in runs) / n
    centered = [r - mean for r in runs]
    energy = sum(np.sum(r * r) for r in centered)
    eligible = [r for r in centered if len(r) > period]
    if eligible:
        return sum(np.sum(r[:-period] * r[period:]) for r in eligible) / energy if energy else 0.0
    return None


def _adf(x):
    """Intercept-only ADF with a sample-size-based lag and MacKinnon (1994) p-value."""
    n = len(x)
    if n < 8 or np.ptp(x) == 0:
        return None
    lag = min(int((n / 100) ** 0.25 * 4), (n - 4) // 3, 12)
    delta = np.diff(x)
    windows = np.lib.stride_tricks.sliding_window_view(delta, lag + 1)
    y = windows[:, -1]
    design = np.column_stack((np.ones(len(y)), x[lag:-1], windows[:, :-1]))
    q, r = np.linalg.qr(design, mode="reduced")
    if np.linalg.matrix_rank(r) < r.shape[1]:
        return None
    beta = np.linalg.solve(r, np.einsum("ij,i->j", q, y))
    error = y - np.einsum("ij,j->i", design, beta)
    variance = np.sum(error**2) / (len(y) - len(beta))
    se = np.sqrt(variance) * np.linalg.norm(np.linalg.inv(r)[1])
    if se == 0:
        return None
    t = beta[1] / se
    if t < -18.83:
        return 0.0
    if t > 2.74:
        return 1.0
    coeff = (2.1659, 1.4412, 0.038269) if t <= -1.61 else (1.7339, 0.93202, -0.12745, -0.010368)
    return ndtr(np.polynomial.polynomial.polyval(t, coeff))


def _kpss(x):
    """Level-stationarity KPSS with a Bartlett long-run variance estimate."""
    n = len(x)
    if n < 8 or np.ptp(x) == 0:
        return None
    residual = x - x.mean()
    bandwidth = min(n - 1, 12, int(np.ceil(12 * (n / 100) ** 0.25)))
    cov = np.r_[np.sum(residual*residual), [np.sum(residual[:-k] * residual[k:])
                                           for k in range(1, bandwidth + 1)]] / n
    long_var = cov[0] + 2 * np.sum(cov[1:] * (1 - np.arange(1, bandwidth + 1) / (bandwidth + 1)))
    if long_var <= 0:
        return None
    statistic = np.sum(np.cumsum(residual) ** 2) / (n**2 * long_var)
    return np.interp(statistic, (0.347, 0.463, 0.574, 0.739), (0.10, 0.05, 0.025, 0.01))


def _hurst(runs):
    sizes, ranges = [], []
    largest = max(map(len, runs))
    for size in (2**k for k in range(3, largest.bit_length() - 1)):
        ratios = []
        for r in runs:
            if len(r) >= size:
                windows = r[:len(r) // size * size].reshape(-1, size)
                centered = windows - windows.mean(axis=1, keepdims=True)
                std = centered.std(axis=1)
                spread = np.ptp(np.cumsum(centered, axis=1), axis=1)
                ratios.extend(spread[std > 0] / std[std > 0])
        if ratios:
            sizes.append(size)
            ranges.append(np.mean(ratios))
    if len(sizes) >= 2:
        return np.polyfit(np.log(sizes), np.log(ranges), 1)[0]
    return None


def dependence_features(runs, diffs, diff2s, global_run, period):
    longest = max(runs, key=len)
    acf = _acf(runs, min(10, len(longest) - 1))
    result = {f"acf_{k}" if k > 1 else "acf1": acf[k - 1] if len(acf) >= k else None
              for k in (1, 2, 5, 10)}
    if len(acf):
        pacf = solve_toeplitz(np.r_[1, acf[:4]], acf[:5])[-1] if len(acf) >= 5 else None
        n = sum(map(len, runs))
        q_lags = np.arange(1, min(10, len(acf)) + 1)
        pair_counts = sum(np.maximum(len(r) - q_lags, 0) for r in runs)
        result.update(acf_abs_sum=np.abs(acf).sum(), pacf_k=pacf,
                      ljung_box_q=n * (n + 2) * np.sum(acf[:len(q_lags)] ** 2 / pair_counts))
    for name, differences in (("diff1_acf1", diffs), ("diff2_acf1", diff2s)):
        if any(len(r) >= 2 for r in differences):
            result[name] = _acf(differences, 1)[0]
    if period is not None:
        seasonal = [global_run[period:] - global_run[:-period]] if len(global_run) > period else []
        result["seas_acf1"] = _seasonal_acf([global_run], period)
        if any(len(r) >= 2 for r in seasonal):
            result["sediff_acf1"] = _acf(seasonal, 1)[0]
    result.update(stationarity_features(global_run))
    return result


def stationarity_features(x):
    return dict(adf_pvalue=_adf(x), kpss_pvalue=_kpss(x), hurst=_hurst([x]))


def unit_columns(x):
    centered = x - x.mean(axis=0)
    norm = np.sqrt(np.sum(centered**2, axis=0))
    nonconstant = (np.ptp(x, axis=0) > 0) & (norm > 0)
    return np.divide(centered, norm, out=centered, where=nonconstant), nonconstant


def column_correlations(columns, valid):
    n, width = columns.shape
    if n < 2 or width < 2:
        return np.empty(0)
    if valid.all():
        z, nonconstant = unit_columns(columns)
        z = z[:, nonconstant]
        return np.clip((z.T @ z)[np.triu_indices(z.shape[1], 1)], -1, 1)
    correlations = []
    for i, j in zip(*np.triu_indices(width, 1)):
        mask = valid[:, i] & valid[:, j]
        if mask.sum() >= 2:
            z, nonconstant = unit_columns(np.column_stack((columns[mask, i], columns[mask, j])))
            if nonconstant.all():
                correlations.append(np.clip(z[:, 0] @ z[:, 1], -1, 1))
    return np.array(correlations)
