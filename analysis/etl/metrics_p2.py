"""Descriptive statistics for canonical inputs."""

from decimal import Decimal

import numpy as np


def valid_mask_for_values(arr, missing_rule=None):
    values = np.asarray(arr)
    valid = np.isfinite(values)
    if missing_rule:
        kind = missing_rule['kind']
        if kind == 'sentinel':
            valid &= values != missing_rule['value']
        elif kind == 'reserved-in-band-integer':
            valid &= values != int(missing_rule['value_decimal'])
    return valid


def _valid_values_mask(values, valid_mask):
    valid = valid_mask_for_values(values)
    if valid_mask is not None:
        supplied = np.asarray(valid_mask, dtype=bool)
        if supplied.shape != values.shape:
            raise ValueError('valid_mask must match the input shape')
        valid &= supplied
    return valid


def compute_beta_stats(arr, sample_limit=8192, *, valid_mask=None):
    arr = np.asarray(arr)
    values = arr.ravel()
    valid = _valid_values_mask(arr, valid_mask).ravel()
    if len(values) > sample_limit:
        indices = np.linspace(0, len(values) - 1, sample_limit, dtype=int)
        values, valid = values[indices], valid[indices]
    places = [max(0, -Decimal(str(v)).normalize().as_tuple().exponent)
              for v in values[valid]] if values.dtype.kind == 'f' else []
    return dict(beta_mean=sum(places) / len(places) if places else None,
                beta_max=max(places, default=None))


def compute_zero_run_stats(arr, *, valid_mask=None):
    arr = np.asarray(arr)
    valid = _valid_values_mask(arr, valid_mask).ravel()
    zero = valid & (arr.ravel() == 0)
    # Distinguish missing positions from both zero and nonzero runs.
    states = np.where(valid, zero, np.int8(-1))
    bounds = np.flatnonzero(np.diff(states, prepend=-2, append=-2))
    starts, lengths = bounds[:-1], np.diff(bounds)
    kinds = states[starts]
    zeros, nonzeros = lengths[kinds == 1], lengths[kinds == 0]
    n_valid = np.count_nonzero(valid)
    ratio = float(np.count_nonzero(zero) / n_valid) if n_valid else 0.0
    mean = float(zeros.mean()) if len(zeros) else 0.0
    regime = ('dense' if ratio < .2 else 'moderate_sparse' if ratio < .5
              else 'long_run' if mean >= 16 else 'short_pulse')
    return dict(zero_ratio=ratio, mean_zero_run=mean, max_zero_run=int(zeros.max(initial=0)),
                nonzero_run_mean=float(nonzeros.mean()) if len(nonzeros) else 0.0,
                zero_run_regime=regime)


def compute_multivariate_pc1(mat_2d, sample_rows=32768, *, valid_mask=None):
    mat = np.asarray(mat_2d)
    start = max(0, (len(mat) - sample_rows) // 2)
    window = slice(start, start + sample_rows)
    x = mat[window]
    valid = _valid_values_mask(x, None if valid_mask is None else np.asarray(valid_mask)[window])
    result = dict(pc1_var_ratio=None, mean_abs_col_corr=None, coupling_regime=None)
    if len(x) < 2:
        return result
    keep = []
    for j in range(x.shape[1]):
        observed = x[valid[:, j], j]
        if len(observed) > 1 and observed.min() != observed.max():
            keep.append(j)
    if len(keep) < 2:
        return result
    valid_rows = valid[:, keep].all(axis=1)
    x = x[np.ix_(valid_rows, keep)].astype(np.longdouble)
    if len(x) < 2:
        return result
    # A column may also become constant in the subset of complete rows.
    x = x[:, np.any(x != x[0], axis=0)]
    if x.shape[1] < 2:
        return result
    x -= x.mean(axis=0)
    norm = np.sqrt(np.sum(x * x, axis=0))
    x = np.asarray(x / norm, dtype=np.float64)
    correlation = x.T @ x
    singular = np.linalg.svd(correlation, compute_uv=False)
    ratio = float(singular[0] / np.trace(correlation))
    corr = correlation[np.triu_indices(x.shape[1], 1)]
    mean_corr = float(np.abs(corr).mean())
    if not (np.isfinite(ratio) and np.isfinite(mean_corr)):
        return result
    return dict(pc1_var_ratio=ratio, mean_abs_col_corr=mean_corr,
                coupling_regime=('strong_coupling' if ratio > .70 else
                                 'weak_coupling' if ratio < .35 else 'moderate_coupling'))


def compute_acf1(arr, sample_limit=65536, *, valid_mask=None):
    arr = np.asarray(arr)
    x = arr.ravel()[:sample_limit].astype(np.longdouble)
    valid = _valid_values_mask(arr, valid_mask).ravel()[:sample_limit]
    pairs = valid[:-1] & valid[1:]
    if not pairs.any():
        return None
    x -= x[valid].mean()
    variance = np.sum(x[valid] ** 2)
    if not variance or not np.isfinite(variance):
        return None
    val = float(np.sum(x[:-1][pairs] * x[1:][pairs]) / variance)
    return val if np.isfinite(val) else None


def classify_size_tier(n_rows):
    tiers = ('S0_tiny', 'S1_short', 'S2_medium', 'S3_long', 'S4_ultralong')
    return tiers[sum(n_rows >= edge for edge in (1000, 10000, 100000, 1000000))]


def infer_exact_int_dtype(arr_or_min, max_val=None):
    if max_val is None:
        arr = np.asarray(arr_or_min)
        lo, hi = (int(arr.min()), int(arr.max())) if arr.size else (0, 0)
    else:
        lo, hi = int(arr_or_min), int(max_val)
    for width in (8, 16, 32, 64):
        dt = np.dtype(f'{"int" if lo < 0 else "uint"}{width}')
        bounds = np.iinfo(dt)
        if bounds.min <= lo <= hi <= bounds.max:
            return dt
    raise OverflowError(f'integer range [{lo}, {hi}] does not fit a native dtype')
