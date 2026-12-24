"""Reserved interfaces for scientific and analytical tasks."""

from .base import ReservedEvaluator, TaskRegistry
from .forecasting_tfb import TFBForecastingEvaluator
from .anomaly_tab import TABAnomalyEvaluator


class QoIAggregationEvaluator(ReservedEvaluator):
    task_name = category = "qoi"
    metric_names = ("mu_z_drift", "sigma_z_inflation", "alpha_scaling_factor")


class ClassificationEvaluator(ReservedEvaluator):
    task_name = category = "classification"
    metric_names = ("accuracy_delta", "f1_delta")


class NativeQueryEvaluator(ReservedEvaluator):
    task_name = category = "query"
    metric_names = ("count_err", "sum_err", "max_err", "query_latency_ns")


class NumericalCalculusEvaluator(ReservedEvaluator):
    task_name = category = "calculus"
    metric_names = ("derivative_rmse", "integral_err")


def build_default_registry() -> TaskRegistry:
    registry = TaskRegistry()
    for evaluator in (TFBForecastingEvaluator(), TABAnomalyEvaluator(), QoIAggregationEvaluator(),
                      ClassificationEvaluator(), NativeQueryEvaluator(), NumericalCalculusEvaluator()):
        registry.register(evaluator)
    return registry
