"""Downstream task contracts and reserved evaluators."""

from .base import CompressedDataBundle, DownstreamEvaluator, DownstreamTaskResult, DownstreamTaskSpec, TaskRegistry
from .forecasting_tfb import ForecastingDataSpec, ForecastingModelAdapter, TFBForecastingEvaluator, compute_tfe, find_kneedle_elbow
from .anomaly_tab import AnomalyDataSpec, AnomalyDetectorAdapter, TABAnomalyEvaluator
from .extended_tasks import (ClassificationEvaluator, NativeQueryEvaluator, NumericalCalculusEvaluator,
                             QoIAggregationEvaluator, build_default_registry)

__all__ = [
    "CompressedDataBundle", "DownstreamEvaluator", "DownstreamTaskResult", "DownstreamTaskSpec", "TaskRegistry",
    "ForecastingDataSpec", "ForecastingModelAdapter", "TFBForecastingEvaluator", "compute_tfe", "find_kneedle_elbow",
    "AnomalyDataSpec", "AnomalyDetectorAdapter", "TABAnomalyEvaluator", "ClassificationEvaluator",
    "NativeQueryEvaluator", "NumericalCalculusEvaluator", "QoIAggregationEvaluator", "build_default_registry",
]
