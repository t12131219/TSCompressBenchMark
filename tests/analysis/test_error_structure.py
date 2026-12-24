import numpy as np
import pandas as pd
import pytest

from analysis import instrumentation
from analysis.instrumentation import tier4
from analysis.metrics import (compute_tier1_extras, compute_tier2_error_structure,
                              load_error_sequence, save_error_sequence, slice_iso_cr,
                              slice_iso_normalized_error)


def test_tier1_error_bound_and_sequence(tmp_path):
    x = np.array([0, 1, 2, 3], dtype=np.float32)
    e = np.array([0, -1, 2, 1], dtype=np.float32)
    result = compute_tier1_extras(x, x + e, epsilon_used=1)
    assert result == {"mae": 1, "mse": 1.5, "max_abs_error": 2, "rmse": np.sqrt(1.5),
                      "epsilon_used": 1, "out_of_bound_ratio": 0.25}
    assert compute_tier1_extras(x, x)["out_of_bound_ratio"] is None
    path = tmp_path / "errors.npy"
    save_error_sequence(path, e)
    restored = load_error_sequence(path)
    np.testing.assert_array_equal(restored, e)
    assert restored.dtype == e.dtype
    with pytest.raises(ValueError, match="equal length"):
        compute_tier1_extras(x, x[:-1])


def test_error_moments_and_moving_average():
    x = np.array([1., 2., 3., 4.])
    error = np.array([-2., -1., 0., 3.])
    result = compute_tier2_error_structure(x, x + error, block_window=2, trend_window=3,
                                           acf_lags=(1, 4))
    assert result["error_bias"] == 0
    assert result["error_var"] == pytest.approx(14 / 3)
    assert result["data_error_cov"] == pytest.approx(8 / 3)
    assert result["spatial_corr_alpha"] is None
    assert result["spatial_corr_alpha_2"] == pytest.approx(27 / 14)
    assert result["error_acf_1"] == pytest.approx(2 / 14)
    assert result["error_acf_4"] is None
    trend = np.array([-1.5, -1, 2 / 3, 1.5])
    assert result["trend_rmse"] == pytest.approx(np.sqrt(np.mean(trend**2)))
    assert result["remainder_rmse"] == pytest.approx(np.sqrt(np.mean((error - trend)**2)))
    assert [result[f"error_q{q}"] for q in ("05", "50", "95")] == pytest.approx(np.quantile(error, [.05, .50, .95]))
    assert result["error_skew"] == pytest.approx(np.mean((error / np.sqrt(3.5))**3))
    assert result["error_kurt"] == pytest.approx(np.mean((error / np.sqrt(3.5))**4) - 3)


def test_alpha_for_iid_and_errors_constant_within_blocks():
    rng = np.random.default_rng(42)
    x = np.zeros(8192)
    iid = compute_tier2_error_structure(x, rng.normal(size=len(x)))
    blockwise = compute_tier2_error_structure(x, np.repeat(rng.normal(size=len(x) // 16), 16))
    constant = compute_tier2_error_structure(x, x + 2)
    assert iid["spatial_corr_alpha"] == pytest.approx(1, abs=0.15)
    assert blockwise["spatial_corr_alpha"] == pytest.approx(16 * 8191 / 8176)
    assert blockwise["error_acf_1"] > .9
    assert constant["error_bias"] == constant["trend_rmse"] == 2
    assert constant["error_var"] == constant["spatial_corr_alpha"] == constant["remainder_rmse"] == 0


def test_kl_shift_and_shared_histogram():
    x = np.tile([0., 1.], 128)
    step = np.repeat([0., 1.], 128)
    exact = compute_tier2_error_structure(x, x)
    drift = compute_tier2_error_structure(x, step)
    short_window = compute_tier2_error_structure(x, step, kl_window=8, kl_bins=5)
    translated = compute_tier2_error_structure(x, x + 20)
    assert exact["delta_max_kl_shift"] == exact["kl_divergence"] == 0
    assert drift["delta_max_kl_shift"] > 2
    assert drift["kl_divergence"] == 0
    assert short_window["delta_max_kl_shift"] != pytest.approx(drift["delta_max_kl_shift"])
    assert translated["delta_max_kl_shift"] == 0
    assert translated["kl_divergence"] > 0


def test_missing_pairs_do_not_join_adjacent_errors():
    x = np.array([0., np.nan, 0., np.inf])
    reconstructed = np.array([1., 9., -1., np.inf])
    assert compute_tier1_extras(x, reconstructed)["mae"] == 1
    result = compute_tier2_error_structure(x, reconstructed, block_window=2, trend_window=3)
    assert result["error_acf_1"] is None
    assert result["spatial_corr_alpha"] is None
    assert result["trend_rmse"] == 1
    assert result["remainder_rmse"] == 0
    integers = np.array([2**63, 2**63 + 1], dtype=np.uint64)
    assert compute_tier1_extras(integers, integers[::-1])["mae"] == 1


def test_tier3_generic_blocks():
    x = np.arange(5, dtype=np.float32)
    result = instrumentation.compute_generic_block_metrics(x, x + [0, 0, 2, -2, 2], [2, 3], [4, 3])
    assert result["block_count"] == 2
    assert result["block_size_q50"] == 2.5
    assert result["block_cr_min"] == 2
    assert result["block_cr_max"] == 4
    assert result["block_max_abs_error_mean"] == 1
    assert result["block_rmse_q50"] == 1
    with pytest.raises(ValueError, match="entire sequence"):
        instrumentation.compute_generic_block_metrics(x, x, [2], [4])


def test_tier4_summary_and_cold_steady(monkeypatch):
    record = {"encode_ns_median": 85, "decode_cpu_ns_median": 30, "time_mode": "tv",
              "compression_ratio_payload": 2, "execution": {"native_threads": 4, "backend": "avx2"},
              "performance": {"stages": [{"allocated_bytes": 64, "samples": [{"allocated_bytes": 96}]},
                                         {"allocated_bytes": None, "temporary_peak_bytes": 40}]}}
    result = tier4.summarize_tier4_from_record(record)
    assert result["encode_ns_median"] == 85
    assert result["decode_cpu_ns_median"] == 30
    assert result["compression_ratio_payload"] == 2
    assert result["allocated_bytes_peak"] == 96
    assert result["temporary_peak_bytes"] == 40
    assert (result["native_threads"], result["backend"], result["time_mode"]) == (4, "avx2", "tv")
    assert result["decode_bytes_per_second"] is None
    times = iter([0, 100, 102, 112, 114, 134, 200, 240])
    monkeypatch.setattr(tier4, "perf_counter_ns", lambda: next(times))
    called = []
    assert tier4.measure_cold_vs_steady(called.append, iter("abc")) == {
        "block_count": 3, "cold_ns": 100, "steady_ns_mean": 15}
    assert called == list("abc")
    assert tier4.measure_cold_vs_steady(called.append, ["d"])["steady_ns_mean"] is None
    assert tier4.measure_cold_vs_steady(called.append, [])["cold_ns"] is None


def test_slices_choose_closest_candidate_per_group():
    df = pd.DataFrame({"dataset_id": ["a"] * 6 + ["b"], "column": ["v"] * 7,
                       "selection": [1, 1, 1, 2, 2, 3, 1],
                       "compression_ratio_payload": [9, 11, 12, 8, 10, None, 11.5],
                       "eps_over_riqd": [None, .21, .3, .15, .19, 0, .2],
                       "nrmse": [.05, .06, .11, .11, None, 0, .059]}, index=[5, 5, 8, 2, 2, 0, 1])
    assert list(slice_iso_cr(df, 10)["compression_ratio_payload"]) == [9, 10, 11.5]
    assert list(slice_iso_normalized_error(df, .2)["eps_over_riqd"]) == [.21, .19, .2]
    assert list(slice_iso_normalized_error(df, .06, metric="nrmse")["nrmse"]) == [.06, .059]
    assert list(slice_iso_normalized_error(df, 0)["selection"]) == [3]
    assert slice_iso_cr(df, 100).empty
    assert list(slice_iso_cr(df, 10, group_cols=("selection",))["dataset_id"]) == ["a", "a"]
    with pytest.raises(ValueError, match="nrmse"):
        slice_iso_normalized_error(df, .06, metric="mse")


def test_explicit_mask_excludes_integer_sentinel_and_interrupts_adjacency():
    x = np.array([10, -32768, 20], dtype=np.int16)
    x_hat = np.array([11, 0, 23], dtype=np.int16)
    mask = np.array([True, False, True])
    tier1 = compute_tier1_extras(x, x_hat, epsilon_used=2, valid_mask=mask)
    assert tier1["rmse"] == pytest.approx(np.sqrt(5))
    assert tier1["max_abs_error"] == 3
    assert tier1["out_of_bound_ratio"] == 0.5
    tier2 = compute_tier2_error_structure(x, x_hat, valid_mask=mask, trend_window=3)
    assert tier2["error_bias"] == 2
    assert tier2["error_var"] == 2
    assert tier2["error_acf_1"] is None
    assert tier2["remainder_rmse"] == 0
    assert compute_tier1_extras(x, x_hat, valid_mask=np.zeros_like(mask))["rmse"] is None
