"""Summarize responses to controlled synthetic feature sweeps."""

import numpy as np
import pandas as pd


def analyze_ablation_results(ablation_df: pd.DataFrame, *,
                             target_cols: tuple[str, ...] = ("compression_ratio_payload", "rmse")) -> pd.DataFrame:
    """Summarize each target over each knob, selection, and family."""
    data = ablation_df.copy()
    if "ablation_knob" not in data:
        data = data.rename(columns={"ablation_feature": "ablation_knob"})
    groups = ["ablation_knob", "selection"]
    groups += [col for col in ("family", "family_group") if col in data]
    rows = []
    for key, subset in data.groupby(groups, dropna=False):
        for target in target_cols:
            x = pd.to_numeric(subset["ablation_value"], errors="coerce").replace([np.inf, -np.inf], np.nan)
            y = pd.to_numeric(subset[target], errors="coerce").replace([np.inf, -np.inf], np.nan)
            pairs = pd.concat([x.rename("x"), y.rename("y")], axis=1).dropna()
            low = pairs.y.min()
            high = pairs.y.max()
            corr = pairs.x.corr(pairs.y, method="spearman") if len(pairs) >= 2 and pairs.x.nunique() > 1 and pairs.y.nunique() > 1 else np.nan
            rows.append({**dict(zip(groups, key)), "target": target, "spearman_correlation": corr,
                         "min": low, "max": high, "effect_range": high - low,
                         "relative_change": (high - low) / abs(low) if abs(low) >= 1e-12 else None, "n": len(pairs)})
    return pd.DataFrame(rows, columns=groups + ["target", "spearman_correlation", "min", "max", "effect_range", "relative_change", "n"])
