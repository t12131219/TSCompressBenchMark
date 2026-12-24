from dataclasses import replace

import numpy as np
import pytest

from analysis.downstream import (
    AnomalyDataSpec, CompressedDataBundle, DownstreamTaskSpec, ForecastingDataSpec,
    TaskRegistry, build_default_registry, compute_tfe, find_kneedle_elbow,
)


@pytest.fixture
def bundle():
    return CompressedDataBundle("dataset", "value", slice(None), "T+V", [1, 2, 3], [1, 2, 3], timestamps=[0, 1, 2])


SCHEMAS = {
    "forecasting": {"TE", "TFE", "MSE", "MAE", "eps_over_riqd"},
    "anomaly_detection": {"precision", "recall", "f1", "pa_f1", "vus_pr", "delta_f1"},
    "qoi": {"mu_z_drift", "sigma_z_inflation", "alpha_scaling_factor"},
    "classification": {"accuracy_delta", "f1_delta"},
    "query": {"count_err", "sum_err", "max_err", "query_latency_ns"},
    "calculus": {"derivative_rmse", "integral_err"},
}


@pytest.mark.parametrize("category", SCHEMAS)
def test_registry_and_dry_run(category, bundle):
    registry = build_default_registry()
    evaluator = registry.get(category)
    assert registry.list(category) == [evaluator]
    result = evaluator.evaluate(bundle, DownstreamTaskSpec(category, category))
    assert result.status == "reserved_dry_run"
    assert result.task_name == category
    assert result.metrics == dict.fromkeys(SCHEMAS[category])
    assert result.artifacts == {}
    with pytest.raises(NotImplementedError):
        evaluator.evaluate(bundle, DownstreamTaskSpec(category, category), dry_run=False)
    with pytest.raises(ValueError):
        evaluator.evaluate(bundle, DownstreamTaskSpec(category, category, retrain_allowed=True))


def test_registry_duplicates_and_unknown():
    registry = TaskRegistry()
    evaluator = build_default_registry().get("forecasting")
    registry.register(evaluator)
    with pytest.raises(ValueError):
        registry.register(evaluator)
    with pytest.raises(KeyError):
        registry.get("unknown")
    assert len(build_default_registry().list()) == 6
    assert registry.list("query") == []


def test_bundle_and_spec_validation(bundle):
    evaluator = build_default_registry().get("forecasting")
    spec = DownstreamTaskSpec("forecasting", "forecasting")
    for invalid in (replace(bundle, reconstructed_values=[1, 2]),
                    replace(bundle, timestamps=[1]), replace(bundle, time_mode="invalid"),
                    replace(bundle, original_values=[], reconstructed_values=[])):
        with pytest.raises(ValueError):
            evaluator.evaluate(invalid, spec)
    with pytest.raises(ValueError):
        evaluator.evaluate(bundle, DownstreamTaskSpec("forecasting", "query"))
    with pytest.raises(ValueError):
        evaluator.evaluate(bundle, replace(spec, horizon=0))


def test_data_specs():
    assert ForecastingDataSpec(12, 3).stride == 1
    assert AnomalyDataSpec(12).label_type == "point"
    with pytest.raises(ValueError):
        ForecastingDataSpec(0, 3)
    with pytest.raises(ValueError):
        AnomalyDataSpec(3, label_type="unknown")
    with pytest.raises(ValueError):
        AnomalyDataSpec(3, contamination=0)


def test_compute_tfe():
    assert compute_tfe(2, 3) == pytest.approx(0.5)
    assert compute_tfe(2, 1) == pytest.approx(-0.5)
    with pytest.raises(ValueError):
        compute_tfe(0, 1)
    with pytest.raises(ValueError):
        compute_tfe(1, np.nan)


def test_elbow():
    result = find_kneedle_elbow([1, 2, 3, 4, 5], [0, 0.05, 0.1, 0.5, 1])
    assert result["index"] == 2
    assert result["cr"] == 3
    assert result["tfe"] == pytest.approx(0.1)
    assert result["distance"] == pytest.approx(0.4 / np.sqrt(2))
    assert find_kneedle_elbow([1, 2, 3], [0, 1, 2])["index"] is None
    for x, y in (([1, 2], [1, 2]), ([1, 1, 3], [0, 1, 2]), ([1, 2, 3], [0, np.nan, 2])):
        with pytest.raises(ValueError):
            find_kneedle_elbow(x, y)
