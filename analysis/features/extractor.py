"""Extract feature rows from time-series arrays and files."""

import hashlib
import json
from pathlib import Path

import numpy as np
from scipy import linalg
from scipy.special import rel_entr, xlogy

from ._complexity import byte_features, complexity_features, quantile_symbols, template_entropy
from ._dependence import column_correlations, dependence_features, stationarity_features, unit_columns
from ._drift import drift_features
from tscb.inputs.published_dataset import UnpublishedDataset, resolve_published

from ._fields import spatial_features, temporal_tensor_features
from ._io import read_columns, read_published_columns, write_rows
from ._representation import TIMESTAMP_KEYS, floating_features, integer_features, repetition_features, timestamp_features
from ._shape import block_dct_features, frequency_features, mean_neighbor_deviation, smoothness, trend_features
from .catalog import MULTIVARIATE_KEYS, PASSTHROUGH_COLUMNS, SERIES_METADATA_COLUMNS, UNIVARIATE_KEYS
from .metadata_catalog import get_dataset_metadata, publication_metadata, series_metadata


_LOCAL_SCALED = {
    "diff_mean": 1, "diff_std": 1, "diff2_std": 1, "mnd": 1, "mld": 1, "msd": 1,
    "second_diff_abs_mean": 1, "local_var_mean": 2,
}

_GLOBAL_SCALED = {"dct_max": 1, "dct_std": 1, "piecewise_linear_mse": 2, "spike": 4}


def _native(value):
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (float, np.floating)):
        number = float(value)
        return number if np.isfinite(number) else None
    return value


def _block_mask(n, ratio, size, seed):
    if size < 1:
        raise ValueError("block_size must be positive")
    if ratio is not None and not 0 < ratio <= 1:
        raise ValueError("block_sample_ratio must be in (0, 1]")
    if ratio is None or ratio == 1 or n <= 2 * size:
        return np.ones(n, dtype=bool)
    blocks = (n + size - 1) // size
    selected = np.zeros(blocks, dtype=bool)
    indices = np.random.default_rng(seed).choice(blocks, int(np.ceil(blocks * ratio)), replace=False)
    selected[indices] = True
    return np.repeat(selected, size)[:n]


def _runs(values, mask):
    boundaries = np.flatnonzero(np.diff(mask, prepend=False, append=False))
    return [values[start:end] for start, end in boundaries.reshape(-1, 2)]


def _working_runs(runs, values):
    lo, hi = np.longdouble(values.min()), np.longdouble(values.max())
    # Preserve small changes around a large common offset, including integer inputs.
    origin = lo if 0 < lo and lo > hi - lo else hi if hi < 0 and -hi > hi - lo else np.longdouble(0)
    magnitude = max(abs(lo - origin), abs(hi - origin))
    scale = np.ldexp(np.longdouble(1), int(np.frexp(magnitude)[1]) - 1) if magnitude else np.longdouble(1)
    return [np.asarray((r.astype(np.longdouble) - origin) / scale, dtype=float) for r in runs], scale, origin


def _distribution(raw, values, scale, origin):
    mean = raw.astype(np.longdouble).mean()
    centered = values - values.mean()
    n = len(values)
    std = values.std()
    spread = std * scale * np.sqrt(n / (n - 1)) if n > 1 else np.longdouble(0)
    q1, median, q3 = np.percentile(values, [25, 50, 75])
    iqr = np.longdouble(q3 - q1) * scale
    skewness = kurtosis = 0.0
    if std:
        z = centered / std
        skewness = np.mean(z**3) * np.sqrt(n * (n - 1)) / (n - 2) if n > 2 else None
        kurtosis = ((n * n - 1) * np.mean(z**4) - 3 * (n - 1)**2) / ((n - 2) * (n - 3)) if n > 3 else None
    iqr_std = iqr / spread if spread else None
    gmean = None
    if raw.min() > 0:
        gmean = np.exp(np.log(raw.astype(np.longdouble)).mean())
    return dict(mean=mean, variance=spread**2, std=spread, skewness=skewness, kurtosis=kurtosis,
                cv=spread / (abs(mean) + 1e-12),
                min=raw.min(), max=raw.max(), range=np.longdouble(raw.max()) - np.longdouble(raw.min()),
                median=median * scale + origin, iqr=iqr,
                riqd=iqr / (abs(mean) + 1e-12) if abs(mean) > 1e-12 else iqr_std,
                iqr_std=iqr_std, mad=np.mean(abs(values - median)) * scale, gmean_or_hmean=gmean)


def _sampling_audit(valid, selected, ratio, block_size, seed):
    selected_valid = valid & selected
    runs = np.flatnonzero(np.diff(selected_valid, prepend=False, append=False)).reshape(-1, 2)
    return dict(n_valid=int(valid.sum()), n_selected_valid=int(selected_valid.sum()),
                longest_selected_run=int((runs[:, 1] - runs[:, 0]).max(initial=0)),
                block_size=block_size, sample_seed=seed, requested_sample_ratio=1.0 if ratio is None else ratio,
                actual_sample_ratio=float(selected.mean()) if len(selected) else None)


def _rescale(result, scale, powers):
    for name, power in powers.items():
        if result[name] is not None:
            result[name] = np.longdouble(result[name]) * scale**power


def _extract(x, valid, selected, metadata, sample_ratio):
    result = dict.fromkeys(UNIVARIATE_KEYS)
    result.update({name: (metadata or {}).get(name) for name in SERIES_METADATA_COLUMNS + TIMESTAMP_KEYS})
    result.update(length=len(x), dtype_flag=x.dtype.name,
                  missing_ratio=1 - np.count_nonzero(valid) / len(x) if len(x) else None)
    rate = result['sampling_rate']
    if result['sampling_interval'] is None and rate is not None and np.isfinite(rate) and rate > 0:
        result['sampling_interval'] = 1 / rate

    raw_runs = _runs(x, valid & selected)
    runs, diffs, diff2s = [], [], []
    if raw_runs:
        raw = np.concatenate(raw_runs) if len(raw_runs) > 1 else np.ascontiguousarray(raw_runs[0])
        runs, scale, origin = _working_runs(raw_runs, raw)
        values = np.concatenate(runs) if len(runs) > 1 else runs[0]
        raw_diffs = [np.diff(r.astype(np.longdouble)) for r in raw_runs if len(r) > 1]
        diffs = [np.asarray(d / scale, dtype=float) for d in raw_diffs]
        diff2s = [np.asarray(np.diff(d) / scale, dtype=float) for d in raw_diffs if len(d) > 1]
        result.update(_distribution(raw, values, scale, origin))
        result.update(complexity_features(raw, raw_runs, diffs, diff2s))
        result.update(byte_features(raw))
        result.update(repetition_features(raw, raw_runs))
        result['longest_repeat_proxy'] = max(result['longest_repeat_proxy'], result['rle_max_len'] - 1)
        if raw.dtype.kind == 'f':
            result.update(floating_features(raw, raw_runs))
        else:
            result.update(integer_features(raw, raw_runs))
        result.update(smoothness(runs, diff2s, float(result['iqr'] / scale), values.std()))
        result.update(block_dct_features(runs, float(origin / scale)))
        _rescale(result, scale, _LOCAL_SCALED)

    if not valid.any():
        return {name: _native(value) for name, value in result.items()}
    # The global track ignores omitted blocks, but never crosses missing values.
    limit = len(x) if sample_ratio is None else max(65536, int(np.ceil(len(x) * sample_ratio)))
    if len(runs) == 1 and selected.all() and len(runs[0]) <= limit:
        global_run, global_scale, global_origin = runs[0], scale, origin
    else:
        window = max(_runs(x, valid), key=len)
        start = max(0, (len(window) - limit) // 2)
        window = window[start:start + limit]
        (global_run,), global_scale, global_origin = _working_runs([window], window)
    frequency, residual, t, period = frequency_features(global_run, float(global_origin / global_scale))
    result.update(frequency)
    result.update(trend_features(global_run, runs, diffs, residual, t, period))
    result.update(dependence_features(runs, diffs, diff2s, global_run, period) if runs
                  else stationarity_features(global_run))
    result.update(template_entropy(global_run))
    result.update(drift_features(global_run))
    _rescale(result, global_scale, _GLOBAL_SCALED)
    return {name: _native(value) for name, value in result.items()}


def _numeric(x, dtype):
    dtype = np.dtype(dtype).newbyteorder("=")
    if dtype.kind not in "iuf" or (dtype.kind == "f" and dtype.itemsize not in (2, 4, 8)):
        raise ValueError("dtype must be an integer or float16, float32 or float64")
    return np.asarray(x, dtype=dtype)


def _cast_valid(raw, dtype, valid):
    if valid.all():
        values = _numeric(raw, dtype)
        return values, np.isfinite(values)
    converted = _numeric(raw[valid], dtype)
    values = np.zeros(len(raw), dtype=converted.dtype)
    values[valid] = converted
    return values, valid & np.isfinite(values)


def extract_univariate_features(
    x: np.ndarray, *, dtype: str = "float64", block_sample_ratio: float | None = None,
    block_size: int = 512, seed: int = 42, metadata: dict | None = None,
    valid_mask: np.ndarray | None = None, times: np.ndarray | None = None,
) -> dict[str, float | str | bool | None]:
    """Extract one row, returning None when a feature is undefined.

    Length and missing ratio describe the original input. Local features use
    sampled blocks without bridging omitted or missing rows. Global features
    use the longest valid run, restricted to a central window when sampling.
    The FFT uses at most 65,536 observations. ``top3_periods`` is a JSON array
    of periods in samples. ``times``, if supplied, uses the original row order.
    By default the input dtype is preserved.
    """
    x = np.asarray(x)
    if x.ndim != 1 or x.dtype.kind not in "iuf":
        raise ValueError("x must be one-dimensional")
    selected = _block_mask(len(x), block_sample_ratio, block_size, seed)
    valid = np.isfinite(x)
    if valid_mask is not None:
        mask = np.asarray(valid_mask, dtype=bool)
        if mask.shape != x.shape:
            raise ValueError("valid_mask must contain one flag per original value")
        valid &= mask
    values, valid = _cast_valid(x, x.dtype if dtype == "float64" else dtype, valid)
    if times is not None:
        times = np.asarray(times)
        if times.shape != x.shape:
            raise ValueError("times must contain one timestamp per original value")
        metadata = {**(metadata or {}), **timestamp_features(times)}
    return _extract(values, valid, selected, metadata, block_sample_ratio)


def _mi_pairs(width):
    if width <= 64:
        return np.triu_indices(width, 1)
    total = width * (width - 1) // 2
    ranks = np.random.default_rng(42).choice(total, min(total, 512), replace=False)
    i = np.arange(width, dtype=np.int64)
    starts = i * (2 * width - i - 1) // 2
    left = np.searchsorted(starts, ranks, side='right') - 1
    return left, left + 1 + ranks - starts[left]


def _mutual_information(columns, valid):
    start = max(0, (len(columns) - 1024) // 2)
    x, valid = columns[start:start + 1024], valid[start:start + 1024]
    symbols = np.zeros(x.shape, dtype=int)
    for j in range(x.shape[1]):
        mask = valid[:, j]
        if mask.any():
            symbols[mask, j] = quantile_symbols(x[mask, j], 16)
    mutual_info = []
    for i, j in zip(*_mi_pairs(x.shape[1])):
        paired = valid[:, i] & valid[:, j]
        n = paired.sum()
        if n >= 2:
            codes = 16 * symbols[paired, i] + symbols[paired, j]
            counts = np.bincount(codes, minlength=256).reshape(16, 16)
            p = counts / n
            a, b = counts.sum(axis=1), counts.sum(axis=0)
            correction = (np.count_nonzero(counts) - np.count_nonzero(a) - np.count_nonzero(b) + 1) / (2 * n)
            mi = rel_entr(p, np.outer(a / n, b / n)).sum()
            mutual_info.append(max(0., (mi - correction) / np.log(2)))
    return np.mean(mutual_info) if mutual_info else np.nan


def _multivariate(raw_columns, valid):
    result = dict.fromkeys(MULTIVARIATE_KEYS, float("nan"))
    active = np.flatnonzero(valid.any(axis=1))
    if not len(active):
        return result
    valid = valid[active]
    width = valid.shape[1]
    columns = np.zeros(valid.shape)
    adjacent = np.diff(active) == 1
    diff_valid = adjacent[:, None] & valid[:-1] & valid[1:]
    differences = np.zeros(diff_valid.shape)
    mnd, relative_mnd = [], []
    for j in range(width):
        mask = valid[:, j]
        raw = raw_columns[j][active[mask]]
        if not len(raw):
            continue
        (values,), scale, _ = _working_runs([raw], raw)
        columns[mask, j] = values
        delta = np.diff(raw.astype(np.longdouble)) / scale
        joined = diff_valid[np.flatnonzero(mask)[:-1], j]
        differences[diff_valid[:, j], j] = delta[joined]
        if len(joined) >= 2:
            second = np.diff(delta)[joined[:-1] & joined[1:]]
            avg = mean_neighbor_deviation([second])
            if avg is not None:
                mnd.append(avg * scale)
                q1, q3 = np.percentile(values, [25, 75])
                if q3 > q1:
                    relative_mnd.append(avg / (q3 - q1))
    if mnd:
        result['mv_mnd_mean'] = float(np.mean(mnd))
    if relative_mnd:
        result['mv_rel_mnd_mean'] = float(np.mean(relative_mnd))

    complete = columns[valid.all(axis=1)]
    if len(complete) >= 2:
        z, nonconstant = unit_columns(complete)
        z = z[:, nonconstant]
        if z.size:
            gram = z.T @ z if z.shape[0] >= z.shape[1] else z @ z.T
            eigenvalues = np.maximum(linalg.eigvalsh(gram)[::-1], 0)
            p = eigenvalues / eigenvalues.sum()
            result.update(pca_pc1_ratio=p[0], pca_k95_ratio=(np.searchsorted(p.cumsum(), .95) + 1) / width,
                          effective_rank=np.exp(-xlogy(p, p).sum()))

    corr = column_correlations(columns, valid)
    diff_corr = column_correlations(differences[adjacent], diff_valid[adjacent])
    if len(corr):
        result.update(col_corr_mean=corr.mean(), col_corr_max=corr.max(), col_corr_min=corr.min(),
                      col_abs_corr_mean=np.abs(corr).mean())
    if len(diff_corr):
        result['diff_col_corr_mean'] = np.abs(diff_corr).mean()
    result['col_mi_mean_proxy'] = _mutual_information(columns, valid)
    return result


def extract_multivariate_features(X: np.ndarray) -> dict[str, float]:
    """Summarize column dependence; undefined statistics are NaN.

    Pearson correlations use pairwise finite rows, PCA uses standardized
    complete rows, and mutual information uses bias-corrected quantile bins.
    """
    X = np.asarray(X)
    if X.ndim != 2:
        raise ValueError("X must be two-dimensional")
    return _multivariate(X.T, np.isfinite(X))


def feature_snapshot_hash(features: dict) -> str:
    """Hash a feature row as canonical UTF-8 JSON, independent of key order."""
    canonical = json.dumps({key: _native(value) for key, value in features.items()},
                           sort_keys=True, ensure_ascii=False, allow_nan=False,
                           separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _field_tables(dataset):
    x = np.load(dataset.dataset_path, mmap_mode="r", allow_pickle=False, max_header_size=65536)
    row = {"file": dataset.dataset_path.name, **publication_metadata(dataset),
           "logical_start": 0, "read_rows": len(x), "n_elements": x.size}
    if dataset.layout == "3d_temporal_tensor":
        time_steps, n_sensors, n_features = x.shape
        features = temporal_tensor_features(x)
        return {"temporal_tensor": {**row, "time_steps": time_steps,
                                    "n_sensors": n_sensors, "n_features": n_features,
                                    **{key: _native(value) for key, value in features.items()}}}
    features = spatial_features(x.reshape(dataset.field_shape), dataset.axis_order)
    return {"spatial": {**row, **{key: _native(value) for key, value in features.items()}}}


def extract_from_file(
    path: Path, *, dtype: str | None = None, block_sample_ratio: float | None = None,
    block_size: int = 512, seed: int = 42, metadata: dict | None = None,
    columns: list[str] | None = None, max_rows: int | None = None, skip_rows: int = 0,
    output_path: Path | None = None, multivariate_output_path: Path | None = None,
    published=None,
) -> dict:
    """Extract time-series rows or a field/tensor summary according to the published layout.

    Both time-series tables use the same sampled rows. Sampling counts in the
    multivariate table use complete rows; actual sample ratio counts selected
    positions before filtering for validity.
    """
    path = Path(path)
    if published is None:
        try:
            published = resolve_published(path)
        except UnpublishedDataset:
            pass
    if published is not None:
        if published.layout in {"scientific_field", "3d_temporal_tensor"}:
            if skip_rows or max_rows is not None or block_sample_ratio is not None or columns is not None:
                raise ValueError("field and tensor summaries require the complete input")
            return {"univariate": [], "multivariate": None, **_field_tables(published)}
        if published.layout not in {"structured_tv", "1d_values", "2d_values"}:
            raise ValueError(f"unsupported published layout: {published.layout}")
        data, inferred_metadata = read_published_columns(published, max_rows, skip_rows)
        description = publication_metadata(published)
        joint = published.layout == "2d_values"
    else:
        data, inferred_metadata = read_columns(path, max_rows, skip_rows)
        description = {}
        joint = True
    names = list(data) if columns is None else columns
    if not names:
        raise ValueError("At least one feature column is required")
    joint = joint and len(names) > 1
    read_rows = len(data[names[0]][0])
    selected = _block_mask(read_rows, block_sample_ratio, block_size, seed)
    description.update(file=path.name, logical_start=skip_rows, read_rows=read_rows)
    rows, arrays, masks = [], [], []
    for name in names:
        raw, valid = data[name]
        values, valid = _cast_valid(raw, dtype or raw.dtype, valid)
        if metadata is None:
            base = series_metadata(published.entry) if published is not None else get_dataset_metadata(str(path), name)
            column_metadata = {**base, **inferred_metadata}
        else:
            column_metadata = {**{k: description[k] for k in PASSTHROUGH_COLUMNS if k in description},
                               **inferred_metadata, **metadata}
        rows.append({**description, "column": name, **_extract(values, valid, selected, column_metadata, block_sample_ratio),
                     **_sampling_audit(valid, selected, block_sample_ratio, block_size, seed)})
        if joint:
            arrays.append(values)
            masks.append(valid)
    multivariate = None
    if joint:
        valid = np.column_stack(masks)
        features = _multivariate(arrays, valid & selected[:, None])
        multivariate = {**description, "ordered_columns": list(names),
                        **{key: _native(v) for key, v in features.items()},
                        **_sampling_audit(valid.all(axis=1), selected, block_sample_ratio, block_size, seed)}
    if output_path is not None:
        write_rows(Path(output_path), rows)
    if multivariate_output_path is not None:
        write_rows(Path(multivariate_output_path), [multivariate] if multivariate is not None else [])
    return {"univariate": rows, "multivariate": multivariate}
