"""Export modeling summaries for corpus and ablation experiments."""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from analysis.metrics.alignment import hierarchical_aggregate, slice_iso_cr, slice_iso_normalized_error

from .causal_ablation import analyze_ablation_results
from .correlation import (_normalized_error, analyze_riqd_clusters, compute_feature_algorithm_correlation,
                          default_features, drop_smoothness_duplicates)
from .predictor import _numbers, _prediction_regret, _target_values, train_cr_predictor


def _hierarchical_summary(frame):
    values = frame.copy()
    source = values.get("source_dataset", values.get("source_dir"))
    if source is None or not {"split_group", "domain"} <= set(values):
        return pd.DataFrame()
    values["source_dataset"] = source.replace("", np.nan)
    if "source_dir" in values:
        values["source_dataset"] = values["source_dataset"].fillna(values["source_dir"].replace("", np.nan))
    values = values.dropna(subset=["split_group", "source_dataset", "domain"])
    if values.empty:
        return pd.DataFrame()
    codec = next(col for col in ("codec", "selection", "family", "family_group") if col in values)
    measured = ("bits_per_value", "compression_ratio_payload", "nrmse", "nrmse_std", "max_abs_error",
                "eps_over_riqd", "eps_over_range", "bd_rate", "bd_psnr", "pareto_hypervolume")
    metrics = list(dict.fromkeys([*measured, *drop_smoothness_duplicates(default_features(values))]))
    values["input_bytes"] = _numbers(values, "input_bytes")
    values["payload_bytes"] = _numbers(values, "payload_bytes")
    levels = ["split_group", "source_dataset", "domain", "input_bytes"]
    rows = []
    for label, subset in values.groupby(codec, observed=True, dropna=False):
        for metric in metrics:
            stat = hierarchical_aggregate(subset[levels].assign(**{metric: _numbers(subset, metric)}), metric)
            if not stat["n_split_groups"]:
                continue
            row = {codec: label, "metric": metric, **stat}
            if metric == "compression_ratio_payload":
                paired = subset["input_bytes"].gt(0) & subset["payload_bytes"].gt(0) & subset[metric].notna()
                if paired.any():
                    row["volume_weighted_cr"] = subset.loc[paired, "input_bytes"].sum() / subset.loc[paired, "payload_bytes"].sum()
            rows.append(row)
    return pd.DataFrame(rows)


def _provided_regret(predictions, pred_col, target):
    if "prediction_source" in predictions:
        predictions = predictions.loc[predictions["prediction_source"].isin({"oof", "validation"})]
        if "split" in predictions:
            oof = predictions["prediction_source"].eq("oof") & predictions["split"].isin({"train", "oof"})
            validation = predictions["prediction_source"].eq("validation") & predictions["split"].eq("validation")
            predictions = predictions.loc[oof | validation]
    elif "split" in predictions:
        predictions = predictions.loc[predictions["split"].isin({"oof", "validation"})]
    mode = "inverse_split_group" if "split_group" in predictions else "uniform"
    return _prediction_regret(predictions.assign(**{target: _target_values(predictions, target)}), pred_col, target, mode)


def generate_modeling_report(corpus_df: pd.DataFrame, *, ablation_df: pd.DataFrame | None = None,
                             output_dir: Path, predictions: pd.DataFrame | None = None,
                             prediction_col: str = "prediction", prediction_target: str | None = None) -> dict[str, Path]:
    """Write corpus summaries and regret from OOF or explicit validation predictions.

    A supplied prediction frame may label held-out rows with ``prediction_source``
    or ``split``. An unlabeled prediction frame must already contain only held-out rows.
    """
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    group = next(col for col in ("family", "family_group", "codec", "selection") if col in corpus_df)
    predictor = train_cr_predictor(corpus_df)
    data = corpus_df.assign(**{target: _target_values(corpus_df, target)
                               for target in ("bits_per_value", "compression_ratio_payload")})
    correlations = compute_feature_algorithm_correlation(data, group_col=group, target_col=predictor.target_col)
    paths = {name: output_dir / name for name in ("correlation_matrix.csv", "predictor_metrics.json", "feature_importance.csv")}
    correlations.to_csv(paths["correlation_matrix.csv"], index=False)
    if "riqd" in data and group in {"family", "family_group"}:
        path = output_dir / "riqd_normalized_summary.csv"
        analyze_riqd_clusters(data).to_csv(path, index=False)
        paths[path.name] = path
    metrics = predictor.metrics.copy()
    if predictions is not None:
        target = prediction_target or predictor.target_col
        metrics.update(_provided_regret(predictions, prediction_col, target), regret_target=target)
    paths["predictor_metrics.json"].write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    predictor.feature_importance.to_csv(paths["feature_importance.csv"], index=False)
    cr = data["compression_ratio_payload"]
    nrmse = _normalized_error(data, "nrmse", "range")
    operating_points = corpus_df.assign(compression_ratio_payload=cr, nrmse=nrmse)
    summary = _hierarchical_summary(data.assign(nrmse=nrmse, nrmse_std=_normalized_error(data, "nrmse_std", "std")))
    if not summary.empty:
        path = output_dir / "hierarchical_summary.csv"
        summary.to_csv(path, index=False)
        paths[path.name] = path
    candidate = "selection" if "selection" in data else "codec"
    group_cols = tuple(col for col in ("dataset_id", "column", candidate) if col in data)
    target_cr = cr[cr > 0].median() if cr.gt(0).any() else np.nan
    target_nrmse = nrmse[nrmse >= 0].median() if nrmse.ge(0).any() else np.nan
    slices = {}
    if pd.notna(target_cr):
        slices["iso_cr_slice.csv"] = slice_iso_cr(operating_points, target_cr, group_cols=group_cols)
    if pd.notna(target_nrmse):
        slices["iso_nrmse_slice.csv"] = slice_iso_normalized_error(operating_points, target_nrmse,
                                                                  metric="nrmse", group_cols=group_cols)
    for name, points in slices.items():
        if not points.empty:
            paths[name] = output_dir / name
            points.to_csv(paths[name], index=False)
    if ablation_df is not None:
        path = output_dir / "ablation_effects.csv"
        analyze_ablation_results(ablation_df).to_csv(path, index=False)
        paths[path.name] = path
    return paths


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--ablation", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    generate_modeling_report(pd.read_csv(args.corpus, low_memory=False),
                             ablation_df=pd.read_csv(args.ablation, low_memory=False) if args.ablation else None,
                             output_dir=args.output_dir)


if __name__ == "__main__":
    main()
