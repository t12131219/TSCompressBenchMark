"""Associations between series features and compression outcomes."""

import numpy as np
import pandas as pd

from analysis.features.catalog import MULTIVARIATE_KEYS, UNIVARIATE_KEYS


def default_features(df):
    """Select numeric series features from the feature catalog."""
    return [name for name in dict.fromkeys((*UNIVARIATE_KEYS, *MULTIVARIATE_KEYS))
            if name in df and pd.api.types.is_numeric_dtype(df[name])]


def drop_smoothness_duplicates(features):
    """Use MND in place of its redundant second-difference features."""
    if {"mnd", "mnd_over_iqr"}.intersection(features):
        return [feature for feature in features if feature not in {"mld", "second_diff_abs_mean"}]
    return features


def compute_feature_algorithm_correlation(df: pd.DataFrame, feature_cols: list[str] | None = None,
                                          *, target_col: str = "compression_ratio_payload",
                                          group_col: str = "family", method: str = "spearman",
                                          aggregate_by_split_group: bool = True) -> pd.DataFrame:
    """Correlate complete pairs, averaging rows within each split group and codec by default."""
    if method not in {"spearman", "pearson"}:
        raise ValueError("method must be spearman or pearson")
    features = drop_smoothness_duplicates(default_features(df)) if feature_cols is None else feature_cols
    columns = list(dict.fromkeys([*features, target_col]))
    codec = next((col for col in ("codec", "selection") if col in df), group_col)
    rows = []
    for group, subset in df.groupby(group_col, dropna=False, sort=True, observed=True):
        values = subset[columns].apply(pd.to_numeric, errors="coerce").replace([np.inf, -np.inf], np.nan)
        if aggregate_by_split_group and "split_group" in subset:
            gcols = [subset["split_group"], subset[codec]]
            if "error_bound_mode" in subset:
                gcols.append(subset["error_bound_mode"].fillna("<none>"))
            values = values.groupby(gcols, dropna=False, observed=True).mean()
        for feature in features:
            pairs = pd.DataFrame({"x": values[feature], "y": values[target_col]}).dropna()
            corr = pairs.x.corr(pairs.y, method=method) if len(pairs) >= 2 and pairs.x.nunique() > 1 and pairs.y.nunique() > 1 else np.nan
            rows.append({group_col: group, "feature": feature, "correlation": corr, "n": len(pairs)})
    return pd.DataFrame(rows, columns=[group_col, "feature", "correlation", "n"])


def _normalized_error(data, metric, denominator):
    rmse = pd.to_numeric(data.get("rmse", pd.Series(np.nan, index=data.index)), errors="coerce")
    scale = pd.to_numeric(data.get(denominator, pd.Series(np.nan, index=data.index)), errors="coerce")
    calculated = (rmse / scale.replace(0, np.nan)).mask(rmse.eq(0), 0.0)
    if metric in data:
        supplied = pd.to_numeric(data[metric], errors="coerce").replace([np.inf, -np.inf], np.nan)
        calculated = supplied.fillna(calculated)
    return calculated.replace([np.inf, -np.inf], np.nan)


def analyze_riqd_clusters(df: pd.DataFrame, *, n_clusters: int = 2) -> pd.DataFrame:
    """Group series by rIQD quantiles and summarize their compression outcomes."""
    if n_clusters < 1:
        raise ValueError("n_clusters must be positive")
    data = df.copy()
    family = "family" if "family" in data else "family_group"
    values = pd.to_numeric(data["riqd"], errors="coerce").replace([np.inf, -np.inf], np.nan)
    keys = [col for col in ("split_group", "dataset_id", "column") if col in data]
    series_values = data.assign(_riqd=values)
    if "split_group" in data:
        series_values = series_values.groupby("split_group", observed=True)["_riqd"].mean().reset_index()
    elif keys:
        series_values = series_values.drop_duplicates(keys)
    valid = series_values["_riqd"].dropna()
    if valid.empty:
        data["riqd_cluster"] = np.nan
    elif valid.nunique() == 1:
        data["riqd_cluster"] = np.where(values.notna(), 0, np.nan)
    else:
        _, bins = pd.qcut(valid, q=min(n_clusters, len(valid)), duplicates="drop", retbins=True)
        bins[0], bins[-1] = -np.inf, np.inf
        data["riqd_cluster"] = pd.cut(values, bins=bins, labels=False, include_lowest=True)
    computed_eps_riqd = pd.to_numeric(data.get("epsilon_used", np.nan), errors="coerce") / values.replace(0, np.nan)
    if "eps_over_riqd" in data:
        data["eps_over_riqd"] = pd.to_numeric(data["eps_over_riqd"], errors="coerce").fillna(computed_eps_riqd)
    else:
        data["eps_over_riqd"] = computed_eps_riqd
    data["nrmse"] = _normalized_error(data, "nrmse", "range")
    data["nrmse_std"] = _normalized_error(data, "nrmse_std", "std")
    columns = ["compression_ratio_payload", "nrmse", "nrmse_std", "max_abs_error", "eps_over_riqd"]
    for col in columns:
        data[col] = pd.to_numeric(data.get(col, pd.Series(np.nan, index=data.index)), errors="coerce").replace([np.inf, -np.inf], np.nan)
    result = data.groupby(["riqd_cluster", family], observed=True)[columns].agg(["mean", "median"])
    result.columns = [f"{name}_{stat}" for name, stat in result.columns]
    return result.reset_index()
