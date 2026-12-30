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
    assert json.loads((out / "records.json").read_text()) == json.loads(json.dumps(record))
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


def test_min_measurement_window_caps_at_1000_repetitions(tmp_path, monkeypatch):
    from types import SimpleNamespace

    # A fixed clock exercises the repetition limit independently of the extension deadline.
    monkeypatch.setattr(execute, "time", SimpleNamespace(perf_counter_ns=lambda: 0))
    encode, decode = execute.elf_encode, execute.elf_decode

    def tiny_encode(*args, **kwargs):
        frame, lengths, _, _ = encode(*args, **kwargs)
        return frame, lengths, 1, 1

    def tiny_decode(*args, **kwargs):
        restored, _, _ = decode(*args, **kwargs)
        return restored, 1, 1

    monkeypatch.setattr(execute, "elf_encode", tiny_encode)
    monkeypatch.setattr(execute, "elf_decode", tiny_decode)
    source = _source(tmp_path, np.arange(32, dtype=np.float64), "tiny_cap")
    record = _run(tmp_path, {"selection": 1, "repetitions": 2, "min_encode_ms": 100, "min_decode_ms": 100,
                             "input": source, "execution": {"warmup": 0}}, "capped")
    for direction in ("encode", "decode"):
        assert record[f"{direction}_repetitions"] == 1000
        assert record[f"{direction}_ns_total"] == 1000
        assert record[f"{direction}_target_met"] is False
        assert record[f"{direction}_stop_reason"] == "max_repetitions"


def test_asymmetric_codec_reuses_verified_frame_and_exports_timing(tmp_path, monkeypatch):
    from analysis.pipeline import export_wide_table, process_run_directory

    encode, decode = execute.elf_encode, execute.elf_decode
    encoded_frames, decoded_frames = [], []

    def slow_encode(*args, **kwargs):
        frame, lengths, _, _ = encode(*args, **kwargs)
        encoded_frames.append(frame)
        return frame, lengths, 43_900_000_000, 43_900_000_000

    def fast_decode(*args, **kwargs):
        decoded_frames.append(args[3])
        restored, _, _ = decode(*args, **kwargs)
        return restored, 102_000, 102_000

    monkeypatch.setattr(execute, "elf_encode", slow_encode)
    monkeypatch.setattr(execute, "elf_decode", fast_decode)
    values = np.arange(32, dtype=np.float64)
    config = {"selection": 1, "repetitions": 5, "min_encode_ms": 100, "min_decode_ms": 100,
              "input": _source(tmp_path, values), "execution": {"warmup": 2}}
    record = _run(tmp_path, config, "asymmetric")
    expected = {"encode_repetitions": 5, "decode_repetitions": 981,
                "encode_ns_total": 219_500_000_000, "decode_ns_total": 981 * 102_000,
                "encode_target_met": True, "decode_target_met": True,
                "encode_stop_reason": "target_met", "decode_stop_reason": "target_met"}
    assert len(encoded_frames) == 7 and len(decoded_frames) == 983
    assert all(decoded_frames[i] is frame for i, frame in enumerate(encoded_frames))
    assert all(frame is encoded_frames[-1] for frame in decoded_frames[7:])
    assert record["cold_start_encode_ns"] == record["encode_ns_median"] == 43_900_000_000
    assert record["cold_start_decode_ns"] == record["decode_ns_median"] == 102_000
    stages = {s["name"]: s for s in record["performance"]["stages"]}
    assert len(stages["codec_encode"]["samples"]) == 5
    assert len(stages["codec_decode"]["samples"]) == 981
    assert record["performance"]["repetitions"][-1]["memory"].keys() == {"decode"}

    row = process_run_directory(tmp_path / "asymmetric", values, skip_features=True)
    csv_path, json_path = tmp_path / "wide.csv", tmp_path / "wide.json"
    export_wide_table([row], csv_path, json_path)
    for result in (record, record["performance"], summarize_tier4_from_record(record), row,
                   json.loads(json_path.read_text())[0]):
        assert {key: result[key] for key in expected} == expected
    assert expected.keys() <= set(csv_path.read_text().splitlines()[0].split(","))
    assert row["discarded_input_rows"] == 0 and row["input_coverage_ratio"] == 1.0


def test_encode_extension_retains_the_verified_delivery_and_has_its_own_deadline(tmp_path, monkeypatch):
    from types import SimpleNamespace

    clock = 0
    encode, decode = execute.elf_encode, execute.elf_decode
    encoded_frames, decoded_frames = [], []

    def encode_and_advance(*args, **kwargs):
        nonlocal clock
        frame, lengths, _, _ = encode(*args, **kwargs)
        encoded_frames.append(frame)
        clock += 3_000_000_000
        return frame, lengths, 1, 1

    def decode_and_measure(*args, **kwargs):
        decoded_frames.append(args[3])
        restored, _, _ = decode(*args, **kwargs)
        return restored, 40_000_000, 40_000_000

    monkeypatch.setattr(execute, "time", SimpleNamespace(perf_counter_ns=lambda: clock))
    monkeypatch.setattr(execute, "elf_encode", encode_and_advance)
    monkeypatch.setattr(execute, "elf_decode", decode_and_measure)
    config = {"selection": 1, "repetitions": 1, "min_encode_ms": 100, "min_decode_ms": 100,
              "input": _source(tmp_path, np.arange(32, dtype=np.float64)), "execution": {"warmup": 0}}
    record = _run(tmp_path, config, "deadline")
    assert record["encode_repetitions"] == len(encoded_frames) == 2
    assert record["encode_stop_reason"] == "extension_cap"
    assert record["encode_target_met"] is False
    assert record["decode_repetitions"] == len(decoded_frames) == 3
    assert record["decode_stop_reason"] == "target_met"
    assert all(frame is encoded_frames[0] for frame in decoded_frames)
    assert (tmp_path / "deadline" / "frame.bin").read_bytes() == encoded_frames[0]


def test_table_timing_keeps_unequal_group_samples(tmp_path, monkeypatch):
    encode, decode = execute.elf_encode, execute.elf_decode
    calls = {}

    def measured_encode(*args, **kwargs):
        frame, lengths, _, _ = encode(*args, **kwargs)
        first_value = np.frombuffer(args[3], dtype="<f8")[0]
        calls[frame] = [first_value, 0]
        return frame, lengths, 100_000_000, 100_000_000

    def measured_decode(*args, **kwargs):
        first_value, count = calls[args[3]]
        calls[args[3]][1] += 1
        restored, _, _ = decode(*args, **kwargs)
        elapsed = 100_000_000 if first_value == 0 else (0 if count == 0 else 50_000_000)
        return restored, elapsed, elapsed

    monkeypatch.setattr(execute, "elf_encode", measured_encode)
    monkeypatch.setattr(execute, "elf_decode", measured_decode)
    x = np.arange(32, dtype=np.float64)
    record = _run(tmp_path, {"selection": 1, "repetitions": 2, "min_decode_ms": 100,
                             "input": _source(tmp_path, np.column_stack((x, x + 100))),
                             "execution": {"warmup": 0}, "delivery": {"columns": "separate"}}, "table")
    assert record["execution"]["timing_scope"] == "sum_of_group_times"
    assert record["decode_group_repetitions_min"] == 2
    assert record["decode_group_repetitions_max"] == 4
    assert [g["decode_repetitions"] for g in record["column_groups"]] == [2, 4]
    assert record["decode_ns_total"] == 300_000_000
    assert record["decode_ns_p50"] == 125_000_000
    assert record["decode_target_met"] is True


def test_default_llc_uses_only_the_first_affinity_core(tmp_path, monkeypatch):
    for cpu, size in ((0, "11M"), (1, "11M"), (8, "12M"), (9, "12M")):
        cache = tmp_path / f"cpu{cpu}" / "cache"
        for index, level, capacity in ((3, "2", "1M"), (4, "3", size)):
            entry = cache / f"index{index}"
            entry.mkdir(parents=True)
            (entry / "level").write_text(level)
            (entry / "size").write_text(capacity)
            (entry / "shared_cpu_list").write_text("0-1" if cpu < 8 else "8-9")
    monkeypatch.setattr(execute.sys, "platform", "linux")
    monkeypatch.setattr(execute.os, "sched_getaffinity", lambda _: {8, 9})
    monkeypatch.setattr(execute, "Path", lambda path: tmp_path / Path(path).relative_to("/sys/devices/system/cpu"))
    assert execute._default_llc_bytes() == 12 * 1024 * 1024
    monkeypatch.setattr(execute.os, "sched_getaffinity", lambda _: set())
    assert execute._default_llc_bytes() == 11 * 1024 * 1024
    monkeypatch.setattr(execute.os, "sched_getaffinity", lambda _: {10})
    assert execute._default_llc_bytes() == 16 * 1024 * 1024


def test_corad_tail_uses_only_coded_bytes_for_both_ratios(tmp_path):
    from analysis.pipeline import process_run_directory
    from tscb.runner import series

    data = np.random.default_rng(42).normal(size=(450, 2))
    source = _source(tmp_path, data)
    training = tmp_path / "training.json"
    training.write_text(json.dumps({"selection": 80, "input": {**source, "max_rows": 400}, "params": {"nonzero": 3},
                                   "training": {"tricklet": 40, "atoms": 8, "solver": 0, "max_iter": 2}}))
    model_dir = tmp_path / "model"
    series.train(ROOT, training, model_dir)
    config = {"selection": 80, "repetitions": 1, "input": {**source, "skip_rows": 400, "max_rows": 50},
              "params": {"model": str(model_dir / "model.bin"), "nonzero": 3}}
    record = _run(tmp_path, config, "tail")
    assert record["value_bytes"] == 50 * 2 * 8
    assert record["coded_rows"] == 40
    assert record["coded_value_bytes"] == 40 * 2 * 8
    assert record["compression_ratio_payload"] == 640 / record["payload_bytes"]
    assert record["compression_ratio_complete_delivery"] == 640 / record["complete_delivery_bytes"]
    assert record["discarded_input_rows"] == 10 and record["input_coverage_ratio"] == 0.8
    row = process_run_directory(tmp_path / "tail", data[400:], column="value_1", skip_features=True)
    assert row["discarded_input_rows"] == 10 and row["input_coverage_ratio"] == 0.8
    assert row["compared_values"] == 40
    assert row["bits_per_value"] == 8 * record["payload_bytes"] / 80

@pytest.mark.parametrize("values, valid, recall", [
    (np.arange(16.), None, None),
    (np.ones(16), None, None),
    (np.array([0., 1., 1., 0., 2., 1.]), None, 1.0),
    (np.array([0., 1., 2., 0., 2., 3.]), [True, True, True, False, True, True], None),
])
def test_lossless_error_shape_is_undefined_at_zero_variance(values, valid, recall):
    result = compute_tier2_error_structure(values, values.copy(), valid_mask=valid, acf_lags=(1, 2))
    assert result["error_var"] == 0.0
    for metric in ("error_skew", "error_kurt", "error_acf_1", "error_acf_2"):
        assert result[metric] is None
    assert result["local_extrema_recall"] == result["local_extrema_amp_ratio"] == recall


@pytest.mark.parametrize("profile, outer, inner, affinity, instrumented, valid", [
    ("strict-timing", 1, 1, (0,), False, True),
    ("strict-timing", 2, 1, (0,), False, False),
    ("strict-timing", 1, 2, (0,), False, False),
    ("strict-timing", 1, 1, (), False, False),
    ("strict-timing", 1, 1, (0, 1), False, False),
    ("strict-timing", 1, 1, (0,), True, False),
    ("cr-full", 2, 1, (0,), False, False),
    ("cr-full", 1, 1, (0,), False, False),
    ("quick", 1, 1, (0,), False, False),
    ("lossless", 1, 1, (0,), False, False),
])
def test_timing_valid_requires_single_core_native_exclusive_profile(
        monkeypatch, profile, outer, inner, affinity, instrumented, valid):
    from analysis import pipeline

    monkeypatch.setattr(pipeline, "is_instrumented_build", lambda _: instrumented)
    audit = pipeline._execution_audit(affinity, None, inner, outer_max_procs=outer, profile=profile)
    assert audit["timing_valid"] is valid
    assert audit["outer_max_procs"] == outer and audit["profile"] == profile


@pytest.mark.parametrize("masked, expected_error, bound_met", [(False, 8., False), (True, 0.25, True)])
def test_analysis_checks_bound_over_all_valid_columns(tmp_path, masked, expected_error, bound_met):
    from analysis.pipeline import process_run_directory

    fed = np.arange(24, dtype="<f8").reshape(8, 3)
    decoded = fed.copy()
    decoded[:, 0] += .25
    decoded[5, 2] += 8.
    record = {"selection": "31", "codec": "ZFP", "bound_met": True,
              "quality": {"integrity_status": "ok"}}
    frame = {"columns": ["one", "two", "three"], "dtype": "float64", "rows": len(fed),
             "zfp_mode": "accuracy", "zfp_parameter": .5}
    (tmp_path / "records.json").write_text(json.dumps(record))
    (tmp_path / "frame.json").write_text(json.dumps(frame))
    decoded.tofile(tmp_path / "recovered.bin")
    valid = np.ones(fed.shape, dtype=bool)
    valid[5, 2] = not masked

    row = process_run_directory(tmp_path, fed, column="one", codec_valid_mask=valid, skip_features=True)
    assert row["eval_column"] == "one"
    assert row["error_bias"] == row["max_abs_error"] == 0.25
    assert row["out_of_bound_ratio"] == 0.0
    assert row["max_abs_error_all_cols"] == expected_error
    assert row["bound_met"] is bound_met
    assert row["integrity_status"] == ("ok" if bound_met else "bound_violated")


def test_analysis_checks_bounds_for_independent_row_windows(tmp_path):
    from analysis.pipeline import process_run_directory

    fed = np.arange(16, dtype="<f8").reshape(8, 2)
    decoded = fed.copy()
    decoded[[1, 5], 1] += 0.75
    groups = [{"columns": [0, 1], "row_start": start,
               "frame": {"rows": 4, "zfp_mode": "accuracy", "zfp_parameter": bound}}
              for start, bound in ((0, 0.5), (4, 1.0))]
    record = {"selection": "31", "codec": "ZFP", "column_groups": [{}, {}]}
    frame = {"columns": ["one", "two"], "dtype": "float64", "rows": len(fed), "groups": groups}
    (tmp_path / "records.json").write_text(json.dumps(record))
    (tmp_path / "frame.json").write_text(json.dumps(frame))
    decoded.tofile(tmp_path / "recovered.bin")

    row = process_run_directory(tmp_path, fed, column="one", skip_features=True)
    assert row["max_abs_error_all_cols"] == 0.75
    assert row["bound_met"] is False


@pytest.mark.parametrize("selection", ["81", "82"])
def test_hire_relative_range_native_round_trip(tmp_path, selection):
    from analysis.pipeline import process_run_directory

    rng = np.random.default_rng(42)
    first = rng.uniform(-128, 128, 4096)
    first[:2] = [-128, 128]
    second = rng.uniform(40, 160, 4096)
    second[:2] = [40, 160]
    values = first if selection == "81" else np.column_stack((first, second))
    config = {"selection": selection, "repetitions": 1, "input": _source(tmp_path, values)}
    cases = list(run_corpus._relative_cases([(config, {})], (0.001,), "range"))
    (case, labels), = cases
    target = 0.001 * np.ptp(values)
    assert labels["error_bound_requested"] == target
    assert case["params"]["epsilon"] == labels["hire_native_epsilon"] == target / np.ptp(first)
    assert case["params"]["block_values"] == 4096

    row, = run_corpus.run_corpus(cases, tmp_path / "corpus", skip_features=True).to_dict("records")
    assert row["status"] == "ok", row.get("error")
    restored = np.fromfile(Path(row["run_dir"]) / "recovered.bin", dtype="<f8").reshape(values.shape)
    assert np.max(np.abs(values - restored)) == row["max_abs_error_all_cols"] <= target
    assert row["bound_met"] is True
    assert row["epsilon_used"] == target
    saved = process_run_directory(Path(row["run_dir"]), values, column=row["column"], skip_features=True)
    assert saved["epsilon_used"] == target
    assert saved["bound_met"] is True


@pytest.mark.parametrize("selection, params, bound_key", [
    ("91", {"mode": "ABS", "abs_error_bound": 0.25}, "sz_quality"),
    ("92", {"mode": "ABS", "abs_error_bound": 0.25}, "sz_quality"),
    ("93", {"tol": 0.25}, "mgard_quality"),
    ("94", {"tol": 0.25}, "mgard_quality"),
    ("31", {"mode": "accuracy", "parameter": 0.25}, "error_bound"),
    ("12", {"epsilon": 0.25}, "serf_quality"),
])
def test_separate_delivery_preserves_native_bounds(tmp_path, selection, params, bound_key):
    from analysis.pipeline import process_run_directory, run_and_collect

    x = np.linspace(-8, 8, 128)
    values = np.column_stack((x, np.cos(x)))
    config = {"selection": selection, "repetitions": 1, "input": _source(tmp_path, values),
              "delivery": {"columns": "separate"}, "params": params}
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(config))
    run_dir = tmp_path / "run"
    row = run_and_collect(config_path, run_dir, skip_features=True)
    record_path = run_dir / "records.json"
    record = json.loads(record_path.read_text())
    assert all(bound_key in child for child in record["column_groups"])
    assert row["epsilon_used"] is not None
    assert row["bound_met"] is True
    assert row["bound_check_status"] == "passed"

    if selection == "91":
        recovered = run_dir / "recovered.bin"
        decoded = np.fromfile(recovered, dtype="<f8").reshape(values.shape)
        del record["column_groups"][0][bound_key]
        record_path.write_text(json.dumps(record))

        def analyze():
            return process_run_directory(run_dir, values, column="value_1", skip_features=True)

        missing = analyze()
        assert missing["bound_met"] is None
        assert missing["bound_check_status"] == "missing_bound"

        decoded[1, 1] += 1
        decoded.tofile(recovered)
        violated = analyze()
        assert violated["bound_met"] is False
        assert violated["bound_check_status"] == "bound_violated"

        decoded[1, 1] = np.nan
        decoded.tofile(recovered)
        nonfinite = analyze()
        assert nonfinite["observed_retention"] < 1
        assert nonfinite["bound_met"] is False
        assert nonfinite["bound_check_status"] == "nonfinite_recovery"
