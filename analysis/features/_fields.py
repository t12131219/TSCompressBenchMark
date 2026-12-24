"""Spatial field and temporal tensor feature tables."""

import math

import numpy as np
from scipy.fft import dctn

from ._complexity import byte_features
from ._dependence import column_correlations


_MAX_ELEMENTS = 4_000_000


def _finite_summary(x):
    n = 0
    mean = m2 = 0.0
    lo = hi = None
    # Bound memory while keeping counts and summary statistics for the entire field.
    with np.nditer(x, flags=['external_loop', 'buffered', 'zerosize_ok'], order='K',
                   buffersize=1_048_576) as chunks:
        for chunk in chunks:
            finite = np.isfinite(chunk)
            values = chunk if finite.all() else chunk[finite]
            if not values.size:
                continue
            count = values.size
            lo = values.min() if lo is None else min(lo, values.min())
            hi = values.max() if hi is None else max(hi, values.max())
            center = values.mean(dtype=np.float64)
            change = center - mean
            m2 += values.var(dtype=np.float64) * count + change**2 * (n * count / (n + count))
            n += count
            mean += change * (count / n)
    return dict(n_finite=n, spatial_min=lo, spatial_max=hi, spatial_mean=mean if n else None,
                spatial_std=np.sqrt(m2 / n) if n else None)


def _central_volume(x):
    if x.size <= _MAX_ELEMENTS:
        return x
    shape = list(x.shape)
    while math.prod(shape) > _MAX_ELEMENTS:
        axis = int(np.argmax(shape))
        shape[axis] = (shape[axis] + 1) // 2
    starts = [(size - width) // 2 for size, width in zip(x.shape, shape)]
    return x[tuple(slice(start, start + width) for start, width in zip(starts, shape))]


def _mean_abs(values):
    valid = np.isfinite(values)
    if valid.any():
        return np.mean(np.abs(values), where=valid)
    return None


def _spatial_blocks(x, iqr):
    result = dict(block4_const_ratio=None, block4_dct_top10_energy_ratio=None)
    shape = tuple(size // 4 for size in x.shape)
    if not all(shape):
        return result
    crop = x[tuple(slice(4 * size) for size in shape)]
    axes = tuple(range(0, 2*x.ndim, 2)) + tuple(range(1, 2*x.ndim, 2))
    blocks = crop.reshape(tuple(dim for size in shape for dim in (size, 4))).transpose(axes)
    blocks = blocks.reshape((-1,) + (4,) * x.ndim)
    transform_axes = tuple(range(1, x.ndim + 1))
    valid = np.isfinite(blocks).all(axis=transform_axes)
    blocks = blocks if valid.all() else blocks[valid]
    if not len(blocks):
        return result
    spread = np.ptp(blocks, axis=transform_axes)
    energy = dctn(blocks, axes=transform_axes, norm='ortho').reshape(len(blocks), -1)**2
    size = energy.shape[1]
    top = size - math.ceil(size / 10)
    total = energy.sum(axis=1)
    concentrated = np.partition(energy, top, axis=1)[:, top:].sum(axis=1)
    shares = np.divide(concentrated, total, out=np.ones_like(total), where=total > 0)
    return dict(block4_const_ratio=np.mean(spread < .15 * iqr if iqr else spread == 0),
                block4_dct_top10_energy_ratio=np.clip(shares.mean(), 0, 1))


def spatial_features(field, axis_order):
    result = _finite_summary(field)
    if field.ndim == 4:
        axis = next((i for i, name in enumerate(axis_order or ()) if name in {'time', 't'}), 0)
        index = [slice(None)] * 4
        index[axis] = field.shape[axis] // 2
        field = field[tuple(index)]
    raw = _central_volume(field)
    finite = np.isfinite(raw)
    values = raw.ravel() if finite.all() else raw[finite]
    result.update(byte_features(values, compress=False), spatial_mnd=None, spatial_mld=None,
                  axis_anisotropy=None, block4_const_ratio=None, block4_dct_top10_energy_ratio=None)
    if not values.size:
        return result

    x = np.asarray(raw, dtype=np.float64)
    with np.errstate(invalid='ignore'):
        axes = range(x.ndim)
        differences = [_mean_abs(np.diff(x, axis=axis)) for axis in axes]
        if all(value is not None for value in differences):
            smallest, largest = min(differences), max(differences)
            result['axis_anisotropy'] = largest / smallest if smallest else (1.0 if not largest else None)
        if min(x.shape) >= 2:
            residual = x
            for axis in axes:
                residual = np.diff(residual, axis=axis)
            result['spatial_mld'] = _mean_abs(residual)
        if min(x.shape) >= 3:
            center = x[(slice(1, -1),) * x.ndim]
            residual = np.zeros_like(center)
            for axis in axes:
                low = [slice(1, -1)] * x.ndim
                high = low.copy()
                low[axis], high[axis] = slice(None, -2), slice(2, None)
                residual += (center - x[tuple(low)]) + (center - x[tuple(high)])
            result['spatial_mnd'] = _mean_abs(residual / (2 * x.ndim))
    q1, q3 = np.percentile(values.astype(np.float64, copy=False), [25, 75])
    result.update(_spatial_blocks(x, q3 - q1))
    return result


def _corr_groups(x):
    # Each group compares channels of the same feature, or features of the same sensor.
    correlations = [column_correlations(group, np.isfinite(group)) for group in x]
    count = sum(map(len, correlations))
    return sum(c.sum() for c in correlations) / count if count else None


def _mean_defined(values):
    finite = np.isfinite(values)
    return np.mean(values, where=finite) if finite.any() else None


def temporal_tensor_features(x):
    result = dict(tensor_acf1_mean=None, tensor_mnd_over_iqr_mean=None, sensor_corr_mean=None,
                  feature_corr_mean=None, tensor_mean=None, tensor_std=None, tensor_iqr=None)
    if not x.size:
        return result
    if x.shape[1] > 64:
        sensors = np.sort(np.random.default_rng(42).choice(x.shape[1], 64, replace=False))
    else:
        sensors = slice(None)
    width = min(x.shape[1], 64) * x.shape[2]
    length = max(1, _MAX_ELEMENTS // width)
    start = max(0, (len(x) - length) // 2)
    x = np.asarray(x[start:start + length, sensors, :], dtype=float)
    valid = np.isfinite(x)
    if not valid.any():
        return result
    if not valid.all():
        x = np.where(valid, x, np.nan)
    q1, q3 = np.nanpercentile(x, [25, 75])
    result.update(tensor_mean=np.nanmean(x), tensor_std=np.nanstd(x), tensor_iqr=q3 - q1)
    if len(x) >= 2:
        sums = np.nansum(x, axis=0)
        count = valid.sum(axis=0)
        centered = x - np.divide(sums, count, out=np.zeros_like(sums), where=count > 0)
        energy = np.nansum(centered**2, axis=0)
        cross = np.nansum(centered[:-1] * centered[1:], axis=0)
        acf = np.divide(cross, energy, out=np.zeros_like(cross), where=energy > 0)
        result['tensor_acf1_mean'] = _mean_defined(acf[(valid[:-1] & valid[1:]).any(axis=0)])
        result['sensor_corr_mean'] = _corr_groups(x.transpose(2, 0, 1))
        result['feature_corr_mean'] = _corr_groups(x.transpose(1, 0, 2))
    if len(x) >= 3:
        channels = x[:, valid.any(axis=0)]
        q1, q3 = np.nanpercentile(channels, [25, 75], axis=0)
        residual = np.abs(np.diff(channels[:, q3 > q1], n=2, axis=0))
        count = np.isfinite(residual).sum(axis=0)
        eligible = count > 0
        if eligible.any():
            errors = np.nansum(residual[:, eligible], axis=0) / count[eligible] / 2
            result['tensor_mnd_over_iqr_mean'] = np.mean(errors / (q3 - q1)[q3 > q1][eligible])
    return result
