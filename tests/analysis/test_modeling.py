import json
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from analysis.modeling import (analyze_ablation_results, analyze_riqd_clusters,
                               compute_feature_algorithm_correlation, recommend_best_selection,
                               train_cr_predictor, train_k_predictor, generate_modeling_report)


@pytest.fixture
def corpus():
    return pd.DataFrame([{"dataset_id": f"d{i}", "split_group": f"g{i}", "split": "train", "column": "value", "selection": s, "family": f,
                          "riqd": float(i + 1), "std": i + 1., "range": 4. * (i + 1), "epsilon_used": 0.1,
                          "rmse": 0.2 * (i + 1), "max_abs_error": 0.3,
                          "compression_ratio_payload": i + (5 if s == "2" else 1)}
                         for i in range(6) for s, f in [("1", "a"), ("2", "b")]])


def test_correlation(corpus):
    result = compute_feature_algorithm_correlation(corpus, ["riqd", "max_abs_error"])
    assert result.loc[result.feature == "riqd", "correlation"].tolist() == [1., 1.]
    assert result.loc[result.feature == "max_abs_error", "correlation"].isna().all()


def test_clusters(corpus):
    result = analyze_riqd_clusters(corpus)
    assert len(result) == 4
    assert np.allclose(result.nrmse_mean, 0.05)
    assert np.allclose(result.nrmse_std_mean, 0.2)
    assert result.eps_over_riqd_mean.notna().all()


def test_predictor(corpus):
    corpus.loc[0, "riqd"] = np.nan
    result = train_cr_predictor(corpus, ["riqd"], n_estimators=20)
    assert result.metrics["cv_strategy"] == "GroupKFold"
    assert set(result.feature_importance.feature) == {"riqd", "selection", "family"}
    ranked = recommend_best_selection({"riqd": 3}, result, ["1", "2"])
    assert ranked[0][0] == "2"
    with pytest.raises(ValueError):
        recommend_best_selection({"riqd": 3}, result, ["unknown"])
    assert train_cr_predictor(corpus.drop(columns="dataset_id"), ["riqd"], n_estimators=5).metrics["cv_strategy"] == "GroupKFold"


def test_ablation():
    df = pd.DataFrame({"ablation_feature": ["acf1"] * 3, "selection": ["1"] * 3,
                       "family": ["a"] * 3, "ablation_value": [0, 1, 2],
                       "compression_ratio_payload": [1, 2, 3], "rmse": [3, 2, 1]})
    result = analyze_ablation_results(df).set_index("target")
    assert result.loc["rmse", "spearman_correlation"] == -1
    assert result.loc["rmse", "effect_range"] == 2


def test_report_cli(corpus, tmp_path):
    ablation = corpus.assign(ablation_feature="variance", ablation_value=corpus.riqd)
    corpus.to_csv(tmp_path / "corpus.csv", index=False)
    ablation.to_csv(tmp_path / "ablation.csv", index=False)
    output = tmp_path / "report"
    subprocess.run([sys.executable, "-m", "analysis.modeling.report_summary", "--corpus", str(tmp_path / "corpus.csv"),
                    "--ablation", str(tmp_path / "ablation.csv"), "--output-dir", str(output)], check=True)
    assert len(list(output.iterdir())) == 7
    assert json.loads((output / "predictor_metrics.json").read_text())["cv_strategy"] == "GroupKFold"
    paths = generate_modeling_report(corpus, output_dir=tmp_path / "other")
    iso_cr = pd.read_csv(paths["iso_cr_slice.csv"])
    assert iso_cr.compression_ratio_payload.tolist() == [5, 6, 5, 6]
    iso_nrmse = pd.read_csv(paths["iso_nrmse_slice.csv"])
    assert len(iso_nrmse) == len(corpus)
    assert iso_nrmse.nrmse.to_numpy() == pytest.approx([0.05] * len(corpus))


def test_report_omits_unavailable_and_empty_slices(corpus, tmp_path):
    corpus = corpus.drop(columns="range")
    corpus["compression_ratio_payload"] = [1., 10.] * 6
    paths = generate_modeling_report(corpus, output_dir=tmp_path)
    assert set(paths) == {"correlation_matrix.csv", "riqd_normalized_summary.csv", "predictor_metrics.json",
                          "feature_importance.csv"}


def test_predictor_conditions_on_requested_error_bound():
    data = pd.DataFrame({"split_group": np.repeat(["a", "b", "c"], 4), "split": "train", "selection": "31",
                         "error_bound_requested": ["0.01", "0.01", "0.1", "0.1"] * 3,
                         "compression_ratio_payload": [2., 2., 9., 9.] * 3})
    predictor = train_cr_predictor(data, [], n_estimators=10)
    assert predictor.feature_cols == ["error_bound_requested"]
    factors = [recommend_best_selection({"error_bound_requested": bound}, predictor, ["31"])[0][1]
               for bound in (0.01, 0.1)]
    assert factors == pytest.approx([2, 9])
    assert not train_cr_predictor(data.assign(error_bound_requested=None), [], n_estimators=2).feature_cols


@pytest.mark.parametrize("target", ["k_99", "tier3_retained_coefficients"])
def test_k_predictor(corpus, target):
    corpus["k_99"] = 2 * corpus.riqd
    corpus["tier3_retained_coefficients"] = 3 * corpus.riqd
    options = {} if target == "k_99" else {"target_col": target}
    predictor = train_k_predictor(corpus, n_estimators=10, **options)
    assert predictor.target_col == target
    assert target not in predictor.feature_cols
    assert predictor.metrics["cv_strategy"] == "GroupKFold"
    scores = predictor.model.predict(corpus[predictor.feature_cols + predictor.categorical_cols])
    assert 0 < scores.min() < scores.max() <= corpus[target].max()



@pytest.mark.parametrize("use_validation", [False, True])
def test_permutation_importance_uses_only_held_out_rows(monkeypatch, corpus, use_validation):
    from analysis.modeling import predictor as modeling

    data = corpus.copy()
    data.loc[data.split_group == "g5", "split"] = "test"
    if use_validation:
        data.loc[data.split_group == "g4", "split"] = "validation"
    fitted_rows = {}
    calls = []
    original_fit = modeling.Pipeline.fit
    original_importance = modeling.permutation_importance

    def fit(model, X, y, **options):
        fitted_rows[model] = set(X.index)
        return original_fit(model, X, y, **options)

    def importance(model, X, y, *, sample_weight, **options):
        assert fitted_rows[model].isdisjoint(X.index)
        seen = data.loc[list(fitted_rows[model]), "split_group"]
        assert set(seen).isdisjoint(data.loc[X.index, "split_group"])
        assert set(data.loc[X.index, "split"]) == {"validation" if use_validation else "train"}
        np.testing.assert_allclose(sample_weight, 0.5)
        calls.append(set(X.index))
        return original_importance(model, X, y, sample_weight=sample_weight, **options)

    monkeypatch.setattr(modeling.Pipeline, "fit", fit)
    monkeypatch.setattr(modeling, "permutation_importance", importance)
    result = train_cr_predictor(data, ["riqd"], n_estimators=3)
    assert result.importance_source == ("validation" if use_validation else "oof")
    assert result.importance_source != "train"
    eligible = data.index[data.split == ("validation" if use_validation else "train")]
    assert set.union(*calls) == set(eligible) == set(result.predictions.index)
    assert len(calls) == (1 if use_validation else result.metrics["cv_folds"])
    assert result.metrics["regret_top3"] == 0
    assert ("validation_mae" in result.metrics) == use_validation


def test_noise_feature_importance_is_near_zero():
    rng = np.random.default_rng(61)
    data = pd.DataFrame(rng.standard_normal((1600, 4)), columns=["x", "y", "z", "bits_per_value"])
    data = data.assign(bits_per_value=data.bits_per_value + 10, split="train",
                       split_group=np.repeat(np.arange(80), 20))
    result = train_cr_predictor(data, ["x", "y", "z"], n_estimators=32, random_state=3)
    assert result.importance_source == "oof"
    assert result.feature_importance.importance_mean.abs().max() < 0.07
    assert result.model.score(data[result.feature_cols], data.bits_per_value) > 0.7


@pytest.mark.parametrize("weight_mode,expected", [
    ("inverse_split_group", [1 / 50] * 50 + [1, 1]),
    ("inverse_source", [1 / 50] * 50 + [0.5, 0.5]),
    ("uniform", [1] * 52),
])
def test_predictor_weights_training_and_oof_metrics(monkeypatch, weight_mode, expected):
    from sklearn.ensemble import RandomForestRegressor
    from sklearn.metrics import r2_score

    data = pd.DataFrame({"split_group": ["large"] * 50 + ["small1", "small2"], "split": "train", "x": 0.,
                         "source_dir": ["A"] * 50 + ["B", "B"], "bits_per_value": [10.] * 50 + [1., 2.]})
    fits = []
    original = RandomForestRegressor.fit

    def fit(model, X, y, sample_weight=None):
        fits.append(np.asarray(sample_weight))
        return original(model, X, y, sample_weight=sample_weight)

    monkeypatch.setattr(RandomForestRegressor, "fit", fit)
    options = {} if weight_mode == "inverse_split_group" else {"weight_mode": weight_mode}
    result = train_cr_predictor(data, ["x"], n_estimators=8, **options)
    assert result.metrics["weight_mode"] == weight_mode
    np.testing.assert_allclose(fits[-1], expected)
    assert len(fits) == 4 and all(weights is not None for weights in fits)
    if weight_mode == "inverse_source":
        # Each source present in a training fold gets weight 1, including a
        # source represented by only one of its two groups in that fold.
        assert sorted(weights.sum() for weights in fits[:-1]) == pytest.approx([1, 2, 2])
    y, pred = data.bits_per_value, result.predictions.prediction
    assert result.metrics["mae"] == pytest.approx(np.average(abs(y - pred), weights=expected))
    assert result.metrics["rmse"] == pytest.approx(np.sqrt(np.average((y - pred)**2, weights=expected)))
    assert result.metrics["r2"] == pytest.approx(r2_score(y, pred, sample_weight=expected))


def test_predictor_targets_and_feature_hygiene(corpus):
    data = corpus.assign(dtype="float32", mnd=1., mld=1., second_diff_abs_mean=1.,
                         eps_over_riqd=.01, eps_over_range=.001, is_lossless=False, error_bound_requested=2.)
    data["bits_per_value"] = 32 / data.compression_ratio_payload
    data.loc[0, "bits_per_value"] = np.nan
    columns = ["mnd", "mld", "second_diff_abs_mean", "error_bound_requested", "compression_ratio_payload"]
    predictor = train_cr_predictor(data, columns, n_estimators=5)
    assert predictor.target_col == "bits_per_value"
    assert predictor.predictions.loc[0, "bits_per_value"] == 32
    assert set(predictor.feature_cols) == {"mnd", "eps_over_riqd", "eps_over_range", "is_lossless"}
    ranked = recommend_best_selection({}, predictor, ["1", "2"])
    assert ranked[0][0] == "2" and ranked[0][1] < ranked[1][1]
    derived = train_cr_predictor(data.drop(columns="bits_per_value"), columns, n_estimators=3)
    np.testing.assert_allclose(derived.predictions.bits_per_value, data.bits_per_value.fillna(32))
    for target in ("compression_ratio_payload", "log2_cr"):
        result = train_cr_predictor(data, columns + ["bits_per_value"], target=target, n_estimators=3)
        expected = np.log2(data.compression_ratio_payload) if target == "log2_cr" else data.compression_ratio_payload
        np.testing.assert_allclose(result.predictions[target], expected)
        assert "bits_per_value" not in result.feature_cols
        assert "compression_ratio_payload" not in result.feature_cols


def test_selection_regret_exactness_and_distinct_codecs():
    from analysis.modeling import compute_selection_regret

    data = pd.DataFrame({"dataset_id": ["a"] * 5 + ["b"] * 4,
                         "codec": list("ABBCDABCD"),
                         "cost": [1., 2., 4., 3., 4., 2., 4., 6., 8.]})
    oracle = data.assign(pred=data.cost)
    assert compute_selection_regret(oracle, "pred", "cost") == {"regret_top1": 0., "regret_top3": 0.}
    suboptimal = data.assign(pred=[5, 1, 2, 3, 4, 4, 3, 2, 1])
    assert compute_selection_regret(suboptimal, "pred", "cost") == pytest.approx(
        {"regret_top1": (1 + 3) / 2, "regret_top3": 1.})
    assert compute_selection_regret(oracle, "pred", "cost", lower_is_better=False) == {
        "regret_top1": 0., "regret_top3": 0.}
    duplicate = data.iloc[:5].assign(pred=[3, 1, 1.5, 2, 4])
    assert compute_selection_regret(duplicate, "pred", "cost")["regret_top3"] == 0.


@pytest.mark.parametrize("method", ["spearman", "pearson"])
def test_correlation_balances_split_groups_per_codec(method):
    data = pd.DataFrame({"split_group": ["a"] * 50 + ["b", "c", "c"], "codec": ["x"] * 52 + ["y"],
                         "family": "f", "feature": [0., 2.] * 25 + [2., 3., 3.],
                         "target": [2., 0.] * 25 + [2., 3., 3.]})
    options = dict(target_col="target", method=method)
    grouped, = compute_feature_algorithm_correlation(data, ["feature"], **options).itertuples()
    raw, = compute_feature_algorithm_correlation(data, ["feature"], aggregate_by_split_group=False, **options).itertuples()
    assert grouped.n == 4 and grouped.correlation == pytest.approx(1.)
    assert raw.n == 53 and raw.correlation < 0


def test_report_hierarchical_summary_and_provided_regret(tmp_path):
    data = pd.DataFrame({"split_group": ["a"] * 3 + ["b", "c", "d"], "split": "train",
                         "source_dataset": ["s1"] * 4 + ["s2", "s3"], "domain": ["d1"] * 5 + ["d2"],
                         "codec": "x", "riqd": [2., 2., 2., 8., 10., 20.],
                         "compression_ratio_payload": [2., 2., 2., 8., 10., 20.],
                         "input_bytes": [100] * 3 + [8, 10, 20], "payload_bytes": [50] * 3 + [1, 1, 1]})
    predictions = pd.DataFrame({"dataset_id": np.repeat(["a", "b", "c"], 2), "codec": ["x", "y"] * 3,
                                "split": np.repeat(["validation", "train", "test"], 2),
                                "prediction": [4, 8, 8, 4, 8, 4], "compression_ratio_payload": [8, 4] * 3})
    paths = generate_modeling_report(data, output_dir=tmp_path, predictions=predictions)
    summary = pd.read_csv(paths["hierarchical_summary.csv"]).set_index("metric")
    ratio = summary.loc["compression_ratio_payload"]
    assert ratio[["split_group_mean", "source_mean", "domain_macro_mean", "volume_weighted_mean",
                  "volume_weighted_cr"]].tolist() == pytest.approx([10., 35 / 3, 13.75, 1164 / 338, 338 / 153])
    assert ratio[["n_split_groups", "n_sources", "n_domains"]].tolist() == [4, 3, 2]
    assert "riqd" in summary.index
    metrics = json.loads(paths["predictor_metrics.json"].read_text())
    assert metrics["regret_top1"] == .5
    assert metrics["regret_top3"] == 0.


def test_lossless_indicator_from_error_bound_mode_keeps_original_model_inputs(corpus):
    data = corpus.assign(eps_over_riqd=.01, error_bound_mode=["abs", "lossless"] * 6)
    result = train_cr_predictor(data, ["riqd"], n_estimators=4)
    actual = data[result.feature_cols + result.categorical_cols]
    lossless = result.model.named_steps["preprocess"].named_transformers_["lossless"]
    np.testing.assert_array_equal(lossless.transform(actual[["error_bound_mode"]]).ravel(), [0, 1] * 6)
    np.testing.assert_array_equal(result.model.predict(actual),
                                  result.model.predict(actual.replace({"error_bound_mode": {"abs": "relative"}})))
