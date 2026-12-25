import json
from pathlib import Path
import subprocess

import numpy as np
import pandas as pd
import pytest

from analysis.experiments import query_benchmark, run_corpus
from analysis.instrumentation import perf_stat
from analysis.instrumentation.native_counters import run_instrumented_case
from analysis.instrumentation.tier3 import PredictiveExporter
from analysis.instrumentation.tier4 import summarize_tier4_from_record
from analysis.metrics import (compute_au_rd, compute_bd_psnr, compute_bd_rate, compute_tier2_error_structure,
                              hierarchical_aggregate, pareto_frontier_3d, pareto_hypervolume_3d)
from tscb.runner import execute


ROOT = Path(__file__).resolve().parents[2]


def _source(tmp_path, values, name="signal"):
    path = tmp_path / f"{name}.npy"
    np.save(path, values)
    source = {"format": "npy", "path": str(path), "dtype": values.dtype.name}
    if values.ndim == 2:
        source["columns"] = [f"value_{i + 1}" for i in range(values.shape[1])]
    return {"source": source}


def _run(tmp_path, config, name):
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(config))
    out = tmp_path / name
    record = execute.run(ROOT, path, out)
    assert json.loads((out / "records.json").read_text()) == record
    return record


@pytest.mark.parametrize("warmup", [None, 0, 2])
def test_timing_cache_memory_and_logical_throughput(tmp_path, monkeypatch, warmup):
    flushed = []
    original = execute._flush_cache

    def flush(scratch):
        flushed.append(len(scratch))
        original(scratch)

    monkeypatch.setattr(execute, "_flush_cache", flush)
    x = np.arange(96, dtype=np.float64)
    timing = {"cache_regime": "cold_cache", "llc_bytes": 1024}
    if warmup is not None:
        timing["warmup"] = warmup
    record = _run(tmp_path, {"selection": 73, "repetitions": 3, "input": _source(tmp_path, x),
                             "execution": timing}, "timed")
    count = 1 if warmup is None else warmup
    assert record["execution"]["warmup"] == count
    assert flushed == [2048] * (2 * (3 + count))
    samples = record["performance"]["repetitions"]
    assert len(samples) == 3
    assert record["logical_value_bytes"] == x.nbytes
    for direction, total in [("encode", "encode_window_ns"), ("decode", "decode_frame_ns")]:
        values = [sample[f"{direction}_ns"] for sample in samples]
        for q in (5, 50, 95, 99):
            assert record[f"{direction}_ns_p{q:02}"] == pytest.approx(np.percentile(values, q))
        assert record[f"{direction}_ns_p50"] == record[f"{direction}_ns_median"]
        assert record[f"{direction}_ns_iqr"] == pytest.approx(np.percentile(values, 75) - np.percentile(values, 25))
        assert record[f"{direction}_ns_cv"] == pytest.approx(np.std(values) / np.mean(values))
        assert (record[f"cold_start_{direction}_ns"] is not None) == bool(count)
        assert record[f"logical_{direction}_bytes_per_second"] == pytest.approx(x.nbytes * 1e9 / np.median(values))
        assert record[f"e2e_{direction}_bytes_per_second"] == pytest.approx(x.nbytes * 1e9 / np.median([s[total] for s in samples]))
        memory = samples[0]["memory"][direction]
        assert memory["before"]["ru_maxrss_bytes"] > 0
        assert memory["after"]["VmHWM"] >= memory["after"]["VmRSS"]
    tier4 = summarize_tier4_from_record(record)
    assert tier4["cache_regime"] == "cold_cache"
    assert tier4["os_peak_rss_bytes"] == record["os_peak_rss_bytes"] > 0
    assert tier4["os_rss_delta_bytes"] is not None
    assert tier4["c_heap_delta_bytes"] == record["c_heap_delta_bytes"]
    assert tier4["bits_per_value"] == 8 * record["payload_bytes"] / len(x)
    assert tier4["log2_cr"] == pytest.approx(np.log2(record["compression_ratio_payload"]))


def test_timing_defaults_and_invalid_options(tmp_path):
    source = _source(tmp_path, np.arange(32, dtype=np.float64))
    config = {"selection": 1, "repetitions": 1, "input": source}
    record = _run(tmp_path, config, "hot")
    assert record["execution"]["cache_regime"] == "hot_cache"
    assert record["cold_start_encode_ns"] > 0
    assert record["encode_ns_cv"] is record["decode_ns_cv"] is None
    for option, value in [("warmup", -1), ("cache_regime", "cold"), ("llc_bytes", 0), ("other", 1)]:
        with pytest.raises(ValueError, match="execution"):
            _run(tmp_path, {**config, "execution": {option: value}}, "invalid")


def test_relative_range_cli_and_absolute_compatibility(tmp_path):
    paths = [Path(_source(tmp_path, np.arange(96, dtype=np.float64) * scale, name)["source"]["path"])
             for scale, name in [(0.25, "small"), (1000, "large")]]
    common = ["--datasets", *map(str, paths), "--selections", "31", "1", "--repetitions", "1"]
    rel = run_corpus.main(common + ["--rel-error-bounds", "0.001", "0.01", "--rel-error-basis", "range",
                                    "--output-dir", str(tmp_path / "relative")])
    assert set(rel.status) == {"ok"}, rel.get("error")
    lossy = rel[rel.selection == "31"]
    assert set(lossy.error_bound_mode) == {"rel_range"}
    np.testing.assert_allclose(lossy.error_bound_requested, lossy["range"] * lossy.error_bound_rel_target)
    np.testing.assert_allclose(lossy.eps_over_range, lossy.error_bound_rel_target)
    assert set(rel[rel.selection == "1"].error_bound_mode) == {"lossless"}
    absolute = run_corpus.main(common + ["--error-bounds", "0.0625", "--output-dir", str(tmp_path / "absolute")])
    rows = absolute[absolute.selection == "31"]
    assert set(rows.error_bound_mode) == {"abs"}
    assert set(rows.error_bound_requested) == {0.0625}
    assert rows.error_bound_rel_target.isna().all()


def test_resume_refreshes_rows_without_v2_metrics(tmp_path):
    case = {"selection": 1, "repetitions": 1,
            "input": _source(tmp_path, np.arange(32, dtype=np.float64))}
    out = tmp_path / "corpus"
    original, = run_corpus.run_corpus([case], out).itertuples()
    path = Path(original.run_dir).parent / "row.json"
    saved = json.loads(path.read_text())
    del saved["row"]["logical_value_bytes"]
    path.write_text(json.dumps(saved))
    refreshed, = run_corpus.run_corpus([case], out).itertuples()
    assert refreshed.run_dir != original.run_dir
    assert refreshed.logical_value_bytes == original.logical_value_bytes


def test_relative_riqd_and_std_fallback(tmp_path):
    cases = [{"selection": 31, "input": _source(tmp_path, values, name), "repetitions": 1}
             for values, name in ((np.arange(1, 65, dtype=np.float64), "ramp"),
                                  (np.r_[np.zeros(63), 8.], "sparse"), (np.full(64, 8.), "constant"))]
    rows = run_corpus.run_corpus(cases, tmp_path / "riqd", rel_error_bounds=[0.01], rel_error_basis="riqd")
    ramp, sparse, constant = rows.itertuples()
    assert ramp.status == sparse.status == "ok", rows.get("error")
    assert ramp.error_bound_mode == sparse.error_bound_mode == "rel_riqd"
    assert ramp.error_bound_requested == pytest.approx(0.01 * ramp.riqd)
    assert ramp.eps_over_riqd == pytest.approx(0.01)
    assert sparse.error_bound_rel_scale == "std"
    assert sparse.error_bound_requested == pytest.approx(0.01 * sparse.std)
    assert pd.isna(sparse.eps_over_riqd)
    assert constant.status == "skipped"


def test_multiscale_sample_alpha_and_tail_metrics():
    x = np.arange(192, dtype=float)
    e = np.repeat(np.arange(12, dtype=float), 16)
    result = compute_tier2_error_structure(x, x + e)
    for width in (4, 16, 64):
        expected = np.var(e.reshape(-1, width).sum(axis=1), ddof=1) / (width * e.var(ddof=1))
        assert result[f"spatial_corr_alpha_{width}"] == pytest.approx(expected)
    assert result["spatial_corr_alpha"] == result["spatial_corr_alpha_16"]
    assert result["abs_error_q99"] == result["abs_error_q999"] == 11
    short = compute_tier2_error_structure(x[:7], x[:7])
    assert short["spatial_corr_alpha_4"] is None and short["stl_trend_rmse"] is None
    valid = np.tile(np.r_[np.ones(3, dtype=bool), False], 48)
    assert compute_tier2_error_structure(x, x + e, valid_mask=valid)["spatial_corr_alpha_4"] is None


def test_distribution_frequency_and_peak_fidelity():
    t = np.arange(256) / 256
    x = np.sin(2 * np.pi * 8 * t)
    result = compute_tier2_error_structure(x, 2 * x)
    assert result["psd_rel_l2_err"] == pytest.approx(3)
    assert result["dominant_freq_shift"] == 0
    assert result["pearson_r"] == pytest.approx(1)
    assert result["cosine_similarity"] == pytest.approx(1)
    assert result["local_extrema_recall"] == 1
    assert result["local_extrema_amp_ratio"] == pytest.approx(2)
    assert result["stl_trend_rmse"] > 0 and result["stl_seasonal_rmse"] > 0
    assert result["trend_rmse"] == result["error_lowpass_rmse"]
    assert result["remainder_rmse"] == result["error_highpass_rmse"]
    shifted = compute_tier2_error_structure(x, np.sin(2 * np.pi * 16 * t))
    assert shifted["dominant_freq_shift"] == pytest.approx(8 / 256)
    assert shifted["pearson_r"] == pytest.approx(0, abs=1e-14)
    peak = np.zeros(100)
    peak[30] = 20
    peak[60] = -3
    rebuilt = peak.copy()
    rebuilt[30] = 0
    result = compute_tier2_error_structure(peak, rebuilt)
    assert result["wasserstein_1"] == pytest.approx(.2)
    assert result["ks_stat"] == pytest.approx(.01)
    assert result["wasserstein_1_over_iqr"] is None
    assert result["top1pct_peak_mae"] == result["top1pct_peak_rmse"] == 20
    assert result["local_extrema_recall"] == .5
    shifted_ramp = compute_tier2_error_structure(np.arange(5), np.arange(5) + 2)
    assert shifted_ramp["wasserstein_1_over_iqr"] == 1


def test_multichannel_correlation_error():
    x = np.arange(32, dtype=float)
    source = np.column_stack((x, x))
    rebuilt = np.column_stack((x, -x))
    assert compute_tier2_error_structure(source, source)["corr_matrix_fro_err"] == 0
    assert compute_tier2_error_structure(source, rebuilt)["corr_matrix_fro_err"] == pytest.approx(np.sqrt(2))
    assert compute_tier2_error_structure(x, -x)["corr_matrix_fro_err"] is None


def test_rd_curves_and_three_dimensional_pareto():
    rates = np.geomspace(1, 16, 5)
    psnr = np.arange(30., 35.)
    assert compute_bd_rate(rates, psnr, rates * .8, psnr) == pytest.approx(-20)
    assert compute_bd_psnr(rates, psnr, rates[::-1], (psnr + 2)[::-1]) == pytest.approx(2)
    assert compute_bd_rate(rates, psnr, rates, psnr + 10) is None
    assert compute_bd_psnr(rates, psnr, rates * 3, psnr) is None
    assert compute_bd_psnr(rates, psnr, rates, [5, 1, 2, 3, 4]) is None
    assert compute_au_rd([3, 1, 2], [.001, .1, .01]) == pytest.approx(-4)
    assert compute_au_rd([1, 2], [0.1, 0]) is None
    points = [(1, 2, 2), (2, 1, 2), (2, 2, 1), (1, 1, 1), (1, 2, 2), (np.nan, 2, 1)]
    columns = ("cr", "inv_nrmse", "throughput")
    mask, ratio = pareto_frontier_3d(pd.DataFrame(points, columns=columns), metrics=columns)
    assert list(mask) == [True, True, True, False, True, False]
    assert ratio == pytest.approx(.2)
    assert pareto_hypervolume_3d(points, (0, 0, 0)) == 7
    assert pareto_hypervolume_3d([(2, 3, 4), (9, 0, 9)], (1, 1, 1)) == 6
    assert pareto_hypervolume_3d([], (1, 1, 1)) == 0


def test_hierarchical_aggregation():
    frame = pd.DataFrame({"split_group": ["a", "a", "a", "b", "a", "a", "unmeasured"],
                          "source_dataset": ["s1"] * 4 + ["s2", "s3", "s4"],
                          "domain": ["d1"] * 5 + ["d2", "d3"],
                          "input_bytes": [100, 100, 100, 1, 1, 1, 100],
                          "score": [0., 0., 0., 8., 10., 20., np.nan]})
    result = hierarchical_aggregate(frame, "score")
    assert result == pytest.approx({"split_group_mean": 9.5, "source_mean": 34 / 3,
                                    "domain_macro_mean": 13.5, "volume_weighted_mean": 38 / 303,
                                    "n_split_groups": 4, "n_sources": 3, "n_domains": 2})


def test_perf_parser_and_unavailable(monkeypatch):
    text = "\n".join(f"{value};;{key};1000;100.0;;" for key, value in zip(perf_stat.EVENTS,
                          (200, 500, 80, 4, "<not supported>", 10), strict=True))
    result = perf_stat.parse_perf_stat(text, 2000)
    assert result["status"] == "ok"
    assert result["ipc"] == 2.5
    assert result["branch_miss_rate"] == .05
    assert result["llc_miss_per_byte"] == .005
    assert result["counters"]["LLC-loads"] is None

    def blocked(args, **kwargs):
        assert args[:3] == ["taskset", "-c", "4"]
        return subprocess.CompletedProcess(args, 255, "", "No permission to enable cycles event.")

    monkeypatch.setattr(perf_stat.subprocess, "run", blocked)
    assert perf_stat.run_perf_stat(["true"], cpu=4)["status"] == "unavailable"

    def missing(*args, **kwargs):
        raise FileNotFoundError("perf")

    monkeypatch.setattr(perf_stat.subprocess, "run", missing)
    assert perf_stat.run_perf_stat(["true"])["status"] == "unavailable"


def test_query_workload_against_saved_frame(tmp_path):
    n = 1000
    config = {"selection": 1, "input": _source(tmp_path, np.arange(n, dtype=np.float64)), "repetitions": 1}
    _run(tmp_path, config, "encoded")
    path = tmp_path / "query_workloads.json"
    workload = {"dataset_id": "signal", "representation": "v", "row_count": n, "point_indices": [3, 999],
                "range_windows": {q: [{"start": 2, "stop": 2 + int(float(q) * n)}]
                                  for q in query_benchmark.SELECTIVITIES}}
    path.write_text(json.dumps({"seed": 42, "workloads": [workload]}))
    rows = query_benchmark.run_query_benchmark(path, query_benchmark.frame_queries(tmp_path / "encoded"),
                                               dataset_id="signal", representation="v")
    assert [r["selectivity"] for r in rows] == [None, .001, .01, .1]
    assert [r["decompression_amplification"] for r in rows] == [1000, 1000, 100, 10]
    assert [r["n_queries"] for r in rows] == [2, 1, 1, 1]
    assert all(r["query_latency_ns_p99"] >= r["query_latency_ns_p50"] > 0 for r in rows)


@pytest.mark.parametrize("selection", [14, 15])
def test_indexed_query_frames(tmp_path, selection):
    n = 256
    params = {"point_indices": [4, 128]}
    if selection == 14:
        params["row_range"] = [10, 16]
    config = {"selection": selection, "input": _source(tmp_path, np.arange(n, dtype=np.int64)),
              "params": params, "repetitions": 1}
    record = _run(tmp_path, config, "indexed")
    tier4 = summarize_tier4_from_record(record)
    assert tier4["has_native_query"] and tier4["decompression_amplification"] == 1
    workload = {"dataset_id": "signal", "representation": "v", "row_count": n,
                "point_indices": [3, 99], "range_windows": {"0.1": [{"start": 33, "stop": 59}]}}
    query, width = query_benchmark.frame_queries(tmp_path / "indexed")(workload)
    rows = query_benchmark.benchmark_workload(workload, query, width)
    assert [row["decompression_amplification"] for row in rows] == [1, 1]


def test_records_query_and_streaming_summary():
    result = summarize_tier4_from_record({"performance": {
        "seek": [{"wall_ns": 10}],
        "native_queries": {"samples": [{"point_access": {"wall_ns": 20}, "range_access": {
            "wall_ns": 30, "actual_decompressed_bytes": 64, "target_query_bytes": 32}}]},
        "online": [{"append_ns": [5, 10], "buffering_delay_rows": 3}],
        "array": {"updates": [[3, 1]], "samples": [{"read_ranges": [{"wall_ns": 40}]}]},
        "hire_layers": [{}, {}, {}],
    }})
    assert result["has_native_query"]
    assert result["query_latency_ns_p50"] == 25
    assert result["query_latency_ns_p99"] == pytest.approx(39.7)
    assert result["decompression_amplification"] == 2
    assert result["online_append_ns_p50"] == 7.5
    assert result["online_append_ns_p99"] == pytest.approx(9.95)
    assert result["buffering_delay_rows"] == 3
    assert result["hire_layer_count"] == 3
    assert result["array_update_count"] == 1


def test_native_chimp_accumulates_blocks_and_matches_nonzero_xors(tmp_path):
    words = np.array([0x3F800000, 0x3F800000, 0x3F800001, 0x3F800021,
                      0x3F800000, 0x3F800000, 0x3F800080, 0x3F800000, 0x3F800001], dtype=np.uint32)
    values = words.view(np.float32)
    source = _source(tmp_path, values)
    config = {"selection": 5, "params": {"block_values": 4}, "input": source, "repetitions": 2}
    observed = run_instrumented_case(config, tmp_path / "instrumented")["counters"]
    assert observed["block_count"] == 3
    assert observed["total_values"] == len(values)
    assert observed["xor_zero_count"] == 2
    assert observed["xor_nonzero_count"] == 4
    exporter = PredictiveExporter()
    estimated = exporter.instrument({"recovery_exact": True}, {"rows": len(values), "block_values": 4}, b"", x=values)
    assert estimated == pytest.approx({"xor_zero_ratio": 2 / 6,
                                      "xor_leading_zeros_mean": observed["leading_zeros_sum"] / 4,
                                      "xor_trailing_zeros_mean": observed["trailing_zeros_sum"] / 4,
                                      "xor_tz_le5_ratio": .5})
    repeated = run_instrumented_case(config, tmp_path / "instrumented_again")["counters"]
    assert repeated == observed


def test_flush_cache_uses_byte_buffer_without_error():
    from tscb.runner.execute import _flush_cache
    _flush_cache(bytearray(4096))


def test_min_measurement_window_caps_at_1000_repetitions(tmp_path):
    source = _source(tmp_path, np.arange(32, dtype=np.float64), "tiny_cap")
    record = _run(tmp_path, {
        "selection": 1,
        "repetitions": 2,
        "min_encode_ms": 100,
        "min_decode_ms": 100,
        "input": source,
        "execution": {"warmup": 0},
    }, "capped")
    assert 2 <= len(record["performance"]["repetitions"]) <= 1000
