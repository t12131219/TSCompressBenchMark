"""Modeling and statistical summaries of experiment results."""

from .causal_ablation import analyze_ablation_results
from .correlation import analyze_riqd_clusters, compute_feature_algorithm_correlation
from .predictor import CRPredictorResult, compute_selection_regret, recommend_best_selection, train_cr_predictor, train_k_predictor


def generate_modeling_report(*args, **kwargs):
    """Write modeling report files."""
    from .report_summary import generate_modeling_report as generate
    return generate(*args, **kwargs)


__all__ = ["analyze_ablation_results", "analyze_riqd_clusters", "compute_feature_algorithm_correlation",
           "CRPredictorResult", "compute_selection_regret", "recommend_best_selection", "train_cr_predictor", "train_k_predictor", "generate_modeling_report"]
