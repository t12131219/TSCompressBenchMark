"""Select measured operating points for comparisons at a common target."""

import numpy as np
import pandas as pd
from scipy.interpolate import PchipInterpolator

_GROUP_COLS = ("dataset_id", "column", "selection")


def _filter_valid(df: pd.DataFrame, *, require_timing: bool = False) -> pd.DataFrame:
    """Exclude failed, corrupted, bound-violating, misaligned, or invalid-timing rows when columns exist."""
    mask = pd.Series(True, index=df.index)
    if "status" in df:
        mask &= df["status"].astype(str).isin({"ok", "passed"})
    if "integrity_status" in df:
        mask &= df["integrity_status"].isna() | df["integrity_status"].astype(str).eq("ok")
    if "bound_met" in df:
        mask &= df["bound_met"].isna() | df["bound_met"].astype(str).str.lower().isin({"true", "1", "1.0"})
    if "sample_alignment" in df:
        mask &= df["sample_alignment"].isna() | ~df["sample_alignment"].astype(str).eq("different_sample_count")
    if require_timing:
        if "timing_valid" in df:
            mask &= df["timing_valid"].isna() | df["timing_valid"].astype(str).str.lower().isin({"true", "1", "1.0"})
        if "decode_ns_median" in df:
            dec = pd.to_numeric(df["decode_ns_median"], errors="coerce")
            mask &= dec.isna() | (dec > 0)
    return df.loc[mask]


def _slice(df, target, tolerance, metric, group_cols):
    if not np.isfinite(target) or target < 0 or not np.isfinite(tolerance) or tolerance < 0:
        raise ValueError("target and tolerance must be finite and nonnegative")
    df = _filter_valid(df)
    values = df[metric].to_numpy(dtype=float, na_value=np.nan)
    radius = target * tolerance
    eligible = np.flatnonzero(np.isfinite(values) & (values >= max(0, target - radius))
                              & (values <= target + radius))
    ranked = eligible[np.argsort(np.abs(values[eligible] - target), kind="stable")]
    unique = ~df.iloc[ranked].duplicated(subset=list(group_cols)).to_numpy() if group_cols else slice(0, 1)
    return df.iloc[np.sort(ranked[unique])].copy()


def slice_iso_cr(df: pd.DataFrame, target_cr: float, *, tol_ratio: float = 0.15,
                 group_cols=_GROUP_COLS) -> pd.DataFrame:
    """Keep the closest payload compression ratio in each group within the relative tolerance."""
    if target_cr <= 0:
        raise ValueError("target_cr must be positive")
    return _slice(df, target_cr, tol_ratio, "compression_ratio_payload", group_cols)


def slice_iso_normalized_error(df: pd.DataFrame, target_value: float, *, metric: str = "eps_over_riqd",
                               tol_ratio: float = 0.25, group_cols=_GROUP_COLS) -> pd.DataFrame:
    """Keep the closest normalized error in each group; a zero target requires an exact zero."""
    if metric not in {"eps_over_riqd", "nrmse"}:
        raise ValueError("metric must be eps_over_riqd or nrmse")
    return _slice(df, target_value, tol_ratio, metric, group_cols)


def _rd_curve(rates, quality):
    rates, quality = np.asarray(rates, dtype=float), np.asarray(quality, dtype=float)
    if rates.ndim != 1 or rates.shape != quality.shape or len(rates) < 4:
        return None
    if not np.isfinite(rates).all() or not np.isfinite(quality).all() or np.any(rates <= 0):
        return None
    order = np.argsort(rates)
    rates, quality = np.log(rates[order]), quality[order]
    if np.any(np.diff(rates) <= 0) or np.any(np.diff(quality) <= 0):
        return None
    return rates, quality


def _bd_delta(ref_rates, ref_psnr, test_rates, test_psnr, *, rate):
    ref = _rd_curve(ref_rates, ref_psnr)
    test = _rd_curve(test_rates, test_psnr)
    if ref is None or test is None:
        return None
    (x, y), (u, v) = (ref[::-1], test[::-1]) if rate else (ref, test)
    lo, hi = max(x[0], u[0]), min(x[-1], u[-1])
    if hi <= lo or any(np.count_nonzero((axis >= lo) & (axis <= hi)) < 4 for axis in (x, u)):
        return None
    reference = PchipInterpolator(x, y).integrate(lo, hi)
    candidate = PchipInterpolator(u, v).integrate(lo, hi)
    return float((candidate - reference) / (hi - lo))


def compute_bd_rate(ref_rates, ref_psnr, test_rates, test_psnr):
    """Return the candidate's average rate change (%) at equal PSNR."""
    delta = _bd_delta(ref_rates, ref_psnr, test_rates, test_psnr, rate=True)
    return float(100 * np.expm1(delta)) if delta is not None else None


def compute_bd_psnr(ref_rates, ref_psnr, test_rates, test_psnr):
    """Return the candidate's average PSNR change at equal rate."""
    return _bd_delta(ref_rates, ref_psnr, test_rates, test_psnr, rate=False)


def compute_au_rd(rates, errors):
    """Integrate log10(error) over measured rate; zero errors have no log."""
    rates, errors = np.asarray(rates, dtype=float), np.asarray(errors, dtype=float)
    if rates.ndim != 1 or rates.shape != errors.shape:
        raise ValueError("rates and errors must be one-dimensional arrays of equal length")
    if len(rates) < 2 or not np.isfinite(rates).all() or not np.isfinite(errors).all() or np.any(errors <= 0):
        return None
    order = rates.argsort()
    return float(np.trapz(np.log10(errors[order]), rates[order]))


def _frontier_mask(points):
    return np.array([not np.any((points >= p).all(axis=1) & (points > p).any(axis=1))
                     for p in points], dtype=bool)


def pareto_frontier_3d(frame, metrics=("compression_ratio_payload", "inv_nrmse", "logical_decode_bytes_per_second")):
    """Return the non-dominated row mask and the dominated fraction of finite rows.

    All three coordinates are maximized; identical rows do not dominate each
    other. Missing coordinates exclude a row from both the mask and the ratio.
    """
    valid_frame = _filter_valid(frame, require_timing=any("bytes_per_second" in m or "latency" in m for m in metrics))
    data = valid_frame.loc[:, list(metrics)].to_numpy(dtype=float, na_value=np.nan)
    if data.shape[1] != 3:
        raise ValueError("three Pareto metrics are required")
    valid = np.isfinite(data).all(axis=1)
    mask = np.zeros(len(frame), dtype=bool)
    pos = frame.index.get_indexer(valid_frame.index[valid])
    mask[pos] = _frontier_mask(data[valid])
    return pd.Series(mask, index=frame.index, name="pareto_frontier"), float(1 - mask.sum() / valid.sum()) if valid.any() else None


def pareto_hypervolume_3d(points, ref_point):
    """Return the union volume of the boxes from the reference to each point."""
    ref = np.asarray(ref_point, dtype=float)
    points = np.asarray(points, dtype=float).reshape(-1, 3) - ref
    points = points[np.isfinite(points).all(axis=1) & (points > 0).all(axis=1)]
    points = points[_frontier_mask(points)]
    previous = volume = 0.0
    for end in np.unique(points[:, 0]):
        plane = points[points[:, 0] >= end, 1:]
        plane = plane[np.argsort(-plane[:, 0])]
        height = area = 0.0
        for width, top in plane:
            if top > height:
                area += width * (top - height)
                height = top
        volume += (end - previous) * area
        previous = end
    return float(volume)


def hierarchical_aggregate(frame, value_col, byte_col="input_bytes",
                           group_cols=("split_group", "source_dataset", "domain")):
    """Average observations within groups, groups within sources, and sources within domains."""
    frame = _filter_valid(frame)
    group, source, domain = group_cols
    values = frame[value_col].to_numpy(dtype=float, na_value=np.nan)
    valid = frame[np.isfinite(values)]
    weights = valid[byte_col].to_numpy(dtype=float, na_value=np.nan)
    weighted = np.isfinite(weights) & (weights > 0)
    volume = float(np.average(valid[value_col].to_numpy(dtype=float)[weighted], weights=weights[weighted])) if weighted.any() else None
    groups = valid.groupby([domain, source, group], observed=True, dropna=False)[value_col].mean()
    sources = groups.groupby(level=[domain, source], observed=True, dropna=False).mean()
    domains = sources.groupby(level=domain, observed=True, dropna=False).mean()
    result = {"split_group_mean": float(groups.mean()) if len(groups) else None,
              "source_mean": float(sources.mean()) if len(sources) else None,
              "domain_macro_mean": float(domains.mean()) if len(domains) else None,
              "volume_weighted_mean": volume, "n_split_groups": len(groups),
              "n_sources": len(sources), "n_domains": len(domains)}
    if value_col == "compression_ratio_payload":
        pos = valid[valid[value_col].astype(float) > 0]
        if not pos.empty:
            log_vals = np.log(pos[value_col].to_numpy(dtype=float))
            result["geometric_mean_cr"] = float(np.exp(log_vals.mean()))
            if "payload_bytes" in pos:
                ib = pd.to_numeric(pos[byte_col], errors="coerce")
                pb = pd.to_numeric(pos["payload_bytes"], errors="coerce")
                okb = ib.gt(0) & pb.gt(0)
                if okb.any():
                    result["volume_weighted_cr"] = float(ib[okb].sum() / pb[okb].sum())
        else:
            result["geometric_mean_cr"] = None
    return result


def matched_set_summary(frame: pd.DataFrame, variant_col: str, value_col: str,
                        match_cols=("selection", "dataset_id")) -> dict:
    """Compare variants strictly on their common matched (match_cols) intersection."""
    valid = _filter_valid(frame).copy()
    valid[value_col] = pd.to_numeric(valid[value_col], errors="coerce").replace([np.inf, -np.inf], np.nan)
    valid = valid.dropna(subset=[variant_col, value_col, *match_cols])
    if valid.empty:
        return {"common_keys": 0, "variants": {}}
    key_sets = [set(map(tuple, g[list(match_cols)].to_numpy())) for _, g in valid.groupby(variant_col, observed=True)]
    common = set.intersection(*key_sets) if key_sets else set()
    if not common:
        return {"common_keys": 0, "variants": {}}
    keep = valid[list(match_cols)].apply(tuple, axis=1).isin(common)
    matched = valid.loc[keep]
    stats = {}
    for variant, g in matched.groupby(variant_col, observed=True):
        vals = g[value_col].to_numpy(dtype=float)
        pos = vals[vals > 0]
        stats[str(variant)] = {
            "n": int(len(vals)),
            "median": float(np.median(vals)),
            "geometric_mean": float(np.exp(np.log(pos).mean())) if len(pos) else None,
        }
    return {"common_keys": len(common), "variants": stats}
