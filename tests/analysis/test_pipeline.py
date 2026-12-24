import csv
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from analysis.features import extract_univariate_features, feature_snapshot_hash
from analysis.instrumentation import REPRESENTATIVE_EXPORTERS
from analysis.modeling import analyze_riqd_clusters
from analysis.pipeline import export_wide_table, load_registry_index, process_run_directory, run_and_collect

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
DATASETS = ROOT / "datasets"


def test_registry_includes_all_selections_and_representatives():
    entries = load_registry_index()
    assert set(map(int, entries)) == {*range(1, 22), *range(28, 95)}
    assert len({entry["project"] for entry in entries.values()}) == 34
    assert {entry["family"]["group"] for entry in entries.values()} == REPRESENTATIVE_EXPORTERS.keys()
    for family, exporter in REPRESENTATIVE_EXPORTERS.items():
        assert all(entries[selection]["family"]["group"] == family for selection in exporter.selections)


def test_run_recover_and_export_joined_wide_table(tmp_path):
    examples = ["elf-f32", "zfp-accuracy-f64", "gorilla-f64"]
    rows = [run_and_collect(EXAMPLES / (name + ".json"), tmp_path / name, dataset_id=name) for name in examples]
    elf, zfp, gorilla = rows
    assert [row["selection"] for row in rows] == ["1", "31", "7"]
    assert [row["time_mode"] for row in rows] == ["V", "V", "T+V"]
    for name, row in zip(examples, rows):
        run = tmp_path / name
        recovered = run / "recovered.bin"
        record = json.loads((run / "records.json").read_text())
        assert recovered.stat().st_size == record["value_bytes"]
        assert row["length"] == row["compared_values"] == 513
        for key in ("compression_ratio_payload", "compression_ratio_complete_delivery", "encode_ns_median",
                    "decode_bytes_per_second", "time_delivery"):
            assert row[key] == record[key]
        assert (run / "recovered.bin.time.bin").exists() == (name == "gorilla-f64")
    x32 = np.loadtxt(DATASETS / "codec-input-fixtures-v2/float32-1var-clean-05mb.csv",
                     skiprows=1, max_rows=513, dtype=np.float32)
    x64 = np.loadtxt(DATASETS / "codec-input-fixtures-v2/float64-1var-clean-05mb.csv", skiprows=1, max_rows=513)
    expected_features = extract_univariate_features(x32)
    assert {key: elf[key] for key in expected_features} == expected_features
    assert elf["feature_snapshot_hash"] == feature_snapshot_hash(expected_features)
    assert elf["recovery_exact"] and elf["rmse"] == elf["kl_divergence"] == elf["spatial_corr_alpha"] == 0
    assert elf["tier3_block_count"] == 2
    assert elf["tier3_block_size_min"] == 1
    recovered_values = np.fromfile(tmp_path / "zfp-accuracy-f64/recovered.bin", dtype="<f8")
    assert zfp["epsilon_used"] == .01
    assert zfp["out_of_bound_ratio"] == 0
    assert zfp["rmse"] == pytest.approx(np.sqrt(np.mean((x64 - recovered_values)**2)))
    assert zfp["rmse"] > 0
    assert zfp["nrmse"] == pytest.approx(zfp["rmse"] / np.ptp(x64))
    assert zfp["nrmse_std"] == pytest.approx(zfp["rmse"] / zfp["std"])
    for row in (zfp, {key: val for key, val in zfp.items() if key not in {"nrmse", "nrmse_std"}}):
        cluster = analyze_riqd_clusters(pd.DataFrame([row])).iloc[0]
        assert cluster.nrmse_mean == pytest.approx(zfp["nrmse"])
        assert cluster.nrmse_std_mean == pytest.approx(zfp["nrmse_std"])
    assert elf["nrmse"] == elf["nrmse_std"] == 0
    assert zfp["eps_over_riqd"] == pytest.approx(.01 / zfp["riqd"])
    assert gorilla["native_time_mode"] == "tv"
    assert gorilla["time_axis_bytes"] == 513 * 8
    assert gorilla["sampling_rate"] == 1
    assert gorilla["is_uniform_time"]
    assert gorilla["rmse"] == 0
    timestamps = np.fromfile(tmp_path / "gorilla-f64/recovered.bin.time.bin", dtype="<i8")
    np.testing.assert_array_equal(timestamps, 1577836800000 + 1000 * np.arange(513))

    csv_path, json_path = tmp_path / "tables/wide.csv", tmp_path / "tables/wide.json"
    export_wide_table(rows, csv_path, json_path)
    assert json.loads(json_path.read_text()) == rows
    with csv_path.open(newline="") as stream:
        exported = list(csv.DictReader(stream))
    assert len(exported) == 3
    assert exported[0]["feature_snapshot_hash"] == elf["feature_snapshot_hash"]
    assert exported[1]["tier3_block_count"] == ""
    assert float(exported[1]["rmse"]) == zfp["rmse"]

    recovered = tmp_path / "elf-f32/recovered.bin"
    recovered.unlink()
    with pytest.raises(FileNotFoundError):
        process_run_directory(recovered.parent, x32, recover_if_missing=False)
    regenerated = process_run_directory(recovered.parent, x32, dataset_id="elf-f32")
    assert regenerated == elf
    assert recovered.exists()


@pytest.mark.parametrize(("example", "family", "metric", "expected"), [
    ("dct-f64", "transform", "retained_coefficients", 13),
    ("alp-f64", "numeric-coding", "coded_vectors", 2),
    ("selection-63", "piecewise", "segment_count", 7),
    ("qabba-f64", "symbol-dictionary", "symbol_count", 27),
    ("pip-f64", "point-selection", "retained_points", 17),
    ("lz4-f64", "byte-general", "block_count", 1),
])
def test_representative_native_observations(tmp_path, example, family, metric, expected):
    row = run_and_collect(EXAMPLES / (example + ".json"), tmp_path / "run")
    assert row["family"] == family
    assert row[f"tier3_{metric}"] == expected
    if example == "qabba-f64":
        assert row["sample_alignment"] == "different_sample_count"
        assert row["rmse"] is None
        assert row["tier3_symbol_entropy_bits"] > 0


def test_pipeline_module_cli(tmp_path):
    out = tmp_path / "wide.json"
    subprocess.run([sys.executable, "-m", "analysis.pipeline", "--config", str(EXAMPLES / "elf-f32.json"),
                    "--output-dir", str(tmp_path / "elf"), "--out-csv", str(out.with_suffix(".csv")),
                    "--out-json", str(out)], cwd=ROOT, check=True)
    row, = json.loads(out.read_text())
    assert row["dtype"] == "float32"
    assert row["rmse"] == 0


def test_dense_time_recovery_uses_original_timestamps(tmp_path):
    config = EXAMPLES / "mix-piece-irregular-timestamp-f64.json"
    run = tmp_path / "mix-piece"
    row = run_and_collect(config, run)
    source = np.loadtxt(DATASETS / "examples/mixsim-irregular-timestamps.csv", delimiter=",", skiprows=1)
    ticks, original = source.T
    recovered = np.fromfile(run / "recovered.bin", dtype="<f8")
    assert len(recovered) > len(original)
    aligned = recovered[ticks.astype(np.int64) - int(ticks[0])]
    assert row["compared_values"] == len(original)
    assert row["rmse"] == pytest.approx(np.sqrt(np.mean((aligned - original)**2)))
    assert not row["is_uniform_time"]
    assert process_run_directory(run, original)["rmse"] is None
    assert process_run_directory(run, original, source_timestamps=ticks) == row


def test_multicolumn_recovery_selects_one_series(tmp_path):
    run = tmp_path / "pair"
    row = run_and_collect(EXAMPLES / "actsd-f32.json", run, column="value_2")
    assert row["column"] == "value_2"
    assert row["dtype"] == "float32"
    assert row["rmse"] == 0
    values = np.fromfile(run / "recovered.bin", dtype="<f4").reshape(-1, 2)
    expected = extract_univariate_features(values[:, 1])
    assert row["feature_snapshot_hash"] == feature_snapshot_hash(expected)
    with pytest.raises(ValueError, match="select a value column"):
        process_run_directory(run, values[:, 1])


@pytest.mark.parametrize("retain_mask", [False, True])
def test_prepared_integer_sentinel_in_single_column(tmp_path, retain_mask):
    source = DATASETS / "codec-input-fixtures-v2/int16-1var-missing-05mb.npy"
    from analysis.experiments.run_corpus import build_v_case_matrix

    config, = build_v_case_matrix([11], [source], max_rows=513)
    config["input"]["retain_missing_mask"] = retain_mask
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    run = tmp_path / "run"
    row = run_and_collect(path, run)
    raw = np.fromfile(run / "recovered.bin", dtype="<i2")
    mask = raw != -32768
    assert mask.any() and (~mask).any()
    assert row["compared_values"] == np.count_nonzero(mask)
    assert row["missing_ratio"] == pytest.approx(1 - mask.mean())
    assert row["range"] == np.ptp(raw[mask].astype(np.int64))
    assert row["rmse"] == 0

    reconstructed = raw.copy()
    reconstructed[~mask] = 0
    first = np.flatnonzero(mask)[0]
    reconstructed[first] += 1
    reconstructed.tofile(run / "recovered.bin")
    record_path = run / "records.json"
    record = json.loads(record_path.read_text())
    record["error_bound"] = 0.5
    record_path.write_text(json.dumps(record))
    row = process_run_directory(run, raw, valid_mask=mask, save_error_sequences=True)
    assert row["compared_values"] == np.count_nonzero(mask)
    assert row["out_of_bound_ratio"] == pytest.approx(1 / mask.sum())
    assert row["rmse"] == pytest.approx(np.sqrt(1 / mask.sum()))
    errors = np.load(run / "error_sequence.npy", allow_pickle=False)
    assert errors[first] == 1
    np.testing.assert_array_equal(np.isnan(errors), ~mask)


@pytest.mark.parametrize(("difference", "expected"), [(0, 0.0), (1, None)])
def test_normalized_error_for_constant_series(tmp_path, difference, expected):
    config = {"selection": 11, "input": {"source": {"format": "npy", "path": str(tmp_path / "x.npy"),
                                                     "dtype": "int16"}}}
    x = np.full(64, 8, dtype="<i2")
    np.save(tmp_path / "x.npy", x)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    run = tmp_path / "run"
    run_and_collect(path, run)
    (x + difference).tofile(run / "recovered.bin")
    row = process_run_directory(run, x)
    assert row["nrmse"] == row["nrmse_std"] == expected
    cluster = analyze_riqd_clusters(pd.DataFrame([{**row, "riqd": 0}]).drop(columns=["nrmse", "nrmse_std"]))
    for key in ("nrmse_mean", "nrmse_std_mean"):
        assert pd.isna(cluster[key].iloc[0]) if expected is None else cluster[key].iloc[0] == expected


@pytest.mark.parametrize(("example", "count", "width"), [
    ("chimp-f32", 4, 512), ("chimpn-f64", 4, 512), ("fse-f64", 1, 2048),
    ("huff-f64", 1, 2048), ("zlibh-f64", 1, 2048),
])
def test_generic_block_metrics_for_chimp_and_entropy_codecs(tmp_path, example, count, width):
    row = run_and_collect(EXAMPLES / (example + ".json"), tmp_path / example)
    assert row["tier3_block_count"] == count
    assert row["tier3_block_size_max"] == width
    assert row["tier3_block_cr_mean"] > 0
    assert row["tier3_block_rmse_max"] == row["tier3_block_max_abs_error_max"] == 0
