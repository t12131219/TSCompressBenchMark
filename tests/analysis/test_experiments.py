import json
from pathlib import Path
import struct
from statistics import mean

import numpy as np
import pandas as pd
import pytest

from analysis import pipeline
from analysis.experiments.block_sensitivity import run_block_sensitivity
from analysis.experiments.run_ablation import run_ablation
from analysis.experiments.run_corpus import build_v_case_matrix, run_corpus
from analysis.features import extract_from_file
from analysis.features.metadata_catalog import get_dataset_metadata
from analysis.instrumentation import REPRESENTATIVE_EXPORTERS


DATASETS = Path(__file__).resolve().parents[2] / "datasets"
FORECAST = DATASETS / "Forecast_TS"
FIXTURES = DATASETS / "codec-input-fixtures-v2"
TIMED = DATASETS / "codec-input-fixtures-v2-with-timestamp"
FLOAT_FIXTURE = FIXTURES / "float64-1var-clean-05mb.csv"


def test_metadata_catalog():
    rates = {"electricity.csv": 3600, "ETTh1.csv": 3600, "ETTh2.csv": 3600,
             "ETTm1.csv": 900, "ETTm2.csv": 900, "exchange_rate.csv": 86400,
             "national_illness.csv": 604800, "traffic.csv": 3600, "weather.csv": 600,
             **{f"LD{year}.txt": 900 for year in range(2011, 2015)}}
    for name, seconds in rates.items():
        metadata = get_dataset_metadata(name)
        assert metadata["sampling_rate"] == pytest.approx(1 / seconds)
        assert metadata["value_source"] == "real"
        assert metadata["domain"] and metadata["physical_type"]
    assert get_dataset_metadata("unknown.csv") == {}
    assert get_dataset_metadata("weather.csv", "T (degC)")["physical_type"] == "temperature"
    assert not get_dataset_metadata("weather.csv")["is_uniform_time"]
    assert get_dataset_metadata(FLOAT_FIXTURE.name) == {
        "dtype": "float64", "has_missing": False, "value_source": "synthetic",
        "is_uniform_time": True, "sampling_rate": None,
    }
    timed = TIMED / "uint64-4var-missing-05mb.npy"
    assert get_dataset_metadata(str(timed), "value_1") == {
        "dtype": "uint64", "has_missing": True, "value_source": "synthetic",
        "is_uniform_time": True, "sampling_rate": 1.0,
    }
    path = FORECAST / "ETTh1.csv"
    row, = extract_from_file(path, columns=["OT"], max_rows=32)["univariate"]
    assert row["physical_type"] == "oil_temperature"
    assert row["sampling_rate"] == 1 / 3600
    override, = extract_from_file(path, columns=["OT"], max_rows=32,
                                  metadata={"physical_type": "custom"})["univariate"]
    assert override["physical_type"] == "custom"
    assert override["value_source"] is None
    row, = extract_from_file(timed, columns=["value_1"], max_rows=32)["univariate"]
    assert row["sampling_rate"] == 1 and row["dtype_flag"] == "uint64"


def _observe(family, record=None, frame=None, payload=b"", **arrays):
    return REPRESENTATIVE_EXPORTERS[family].instrument(record or {}, frame or {}, payload, **arrays)


@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_predictive_mechanism(dtype):
    x = np.array([1, 1, 2, 2, 1, 1], dtype=dtype)
    width = x.itemsize * 8
    metrics = _observe("predictive", {"recovery_exact": True}, {"rows": 6, "block_values": 3}, x=x)
    assert metrics["xor_leading_zeros_mean"] == 1
    assert metrics["xor_zero_ratio"] == .5
    trailing = 23 if width == 32 else 52
    assert metrics["xor_trailing_zeros_mean"] == trailing
    assert metrics["xor_tz_le5_ratio"] == 0
    lossy = _observe("predictive", {"recovery_exact": False}, {"rows": 6}, x=x, x_hat=x + np.arange(6))
    assert lossy["residual_std"] == pytest.approx(np.std(np.arange(6)))
    assert "xor_leading_zeros_mean" not in lossy


def test_other_tier32_mechanisms():
    x = np.arange(1.0, 5.0)
    frame = struct.pack("<8xII", len(x), 2)
    transform = _observe("transform", payload=frame, x=x, x_hat=x / 2)
    assert transform["energy_retained_ratio"] == 0.25
    numeric = _observe("numeric-coding", {"codec_options": {"encode_counts": {"alp_groups": 2, "rd_groups": 1}}},
                       {"raw_fallback_count": 0})
    assert numeric["alp_scheme_counts"] == {"alp": 2, "alp_rd": 1}
    assert numeric["raw_fallback_count"] == 0
    piecewise = _observe("piecewise", {"codec_options": {"segments": 2}}, {"rows": 4}, x=x, x_hat=x + 1)
    assert piecewise["mean_segment_length"] == 2 and piecewise["segment_residual_rmse"] == 1
    symbols = _observe("symbol-dictionary", {"payload_bytes": 3},
                       {"codebook": [1, 2, 3], "symbol_ids": [0, 1, 0, 1]})
    assert symbols["alphabet_size"] == 3 and symbols["symbol_entropy"] == 1
    assert symbols["compression_per_symbol"] == 6
    points = _observe("point-selection", payload=frame, x=x, x_hat=x + 1)
    assert points["retention_ratio"] == 0.5 and points["acf_preservation"] == 1
    points_changed = _observe("point-selection", payload=frame, x=x, x_hat=np.array([0., 1., 0., 1.]))
    assert points_changed["acf_preservation"] == pytest.approx(0.75 - 0.25)
    byte = _observe("byte-general", {"payload_bytes": 3}, x=np.array([0, 1, 0, 1], dtype="uint8"))
    assert byte == {"input_shannon_entropy": 1, "coded_bits_per_byte": 6, "entropy_gap_bits": 5}


def test_corpus_real_slice_and_resume(tmp_path, monkeypatch):
    cases = build_v_case_matrix([1, 9, 31, 35, 53, 63], [FORECAST / "ETTh1.csv", FLOAT_FIXTURE],
                                max_rows=128, error_bounds=(0.01, 0.05))
    out = tmp_path / "corpus"
    rows = run_corpus(cases, out)
    assert len(rows) == 16
    assert set(rows["status"]) == {"ok"}, rows.get("error")
    assert set(rows["column"]) == {"HUFL", "value_1"}
    assert set(rows["time_mode"]) == {"V"}
    assert set(rows["native_time_mode"]) == {"only-v"}
    assert set(rows.loc[rows.selection == "31", "error_bound_requested"]) == {0.01, 0.05}
    assert rows.loc[rows.selection == "31", "eps_over_riqd"].notna().all()
    expected = {"1": "xor_leading_zeros_mean", "9": "alp_scheme_counts", "35": "input_shannon_entropy",
                "53": "energy_retained_ratio", "63": "mean_segment_length"}
    for selection, metric in expected.items():
        assert rows.loc[rows.selection == selection, f"tier3_{metric}"].notna().all()
    assert len(pd.read_csv(out / "corpus_wide.csv")) == len(rows)
    assert len(json.loads((out / "corpus_wide.json").read_text())) == len(rows)

    def unexpected_run(*args, **kwargs):
        pytest.fail("a completed case was run again")

    monkeypatch.setattr(pipeline, "run_and_collect", unexpected_run)
    pd.testing.assert_frame_equal(run_corpus(cases[::-1], out).reindex(columns=rows.columns),
                                  rows.iloc[::-1].reset_index(drop=True))


def test_corpus_txt_npy_and_incompatible_case(tmp_path):
    datasets = [FORECAST / "LD2011.txt", TIMED / "float64-4var-clean-05mb.npy",
                FIXTURES / "int32-4var-clean-05mb.npy"]
    cases = build_v_case_matrix([1, 35], datasets, max_rows=64)
    rows = run_corpus(cases, tmp_path)
    assert len(rows) == 6
    incompatible, = rows.loc[rows.status != "ok"].itertuples()
    assert incompatible.selection == "1"
    assert incompatible.status == "skipped"
    assert "requires float32 or float64" in incompatible.error
    assert rows.loc[rows.selection == "35", "recovery_exact"].all()
    timed = rows.loc[rows.dataset_id == "float64-4var-clean-05mb"]
    assert (timed["sampling_rate"] == 1).all() and (timed["time_axis_bytes"] == 0).all()
    assert set(rows["column"]) == {"MT_001", "value_1"}


def test_ablation_synthetic_slice(tmp_path):
    sweeps = {"variance": (0.25, 4), "decimal_precision_beta": (1, 3)}
    rows = run_ablation(tmp_path, sweeps=sweeps, selections=[1, 53], length=128)
    assert set(rows.status) == {"passed"}, rows.get("error")
    assert len(rows) == 8
    assert set(rows.value_source) == {"synthetic"}
    variance = rows[rows.ablation_feature == "variance"]
    for row in variance.itertuples():
        assert row.std**2 == pytest.approx(row.ablation_value)
    decimals = rows[rows.ablation_feature == "decimal_precision_beta"]
    assert (decimals["beta_max"] == decimals["ablation_value"]).all()
    assert len(pd.read_csv(tmp_path / "ablation_wide.csv")) == len(rows)
    assert len(json.loads((tmp_path / "ablation_wide.json").read_text())) == len(rows)


def test_block_sensitivity_native_timings(tmp_path):
    rows = run_block_sensitivity([FLOAT_FIXTURE], tmp_path, selections=[1, 35], block_sizes=(32, 64), max_rows=128)
    assert set(rows.status) == {"passed"}, rows.get("error")
    assert len(rows) == 4
    for row in rows.itertuples():
        run = Path(row.run_dir)
        frame = json.loads((run / "frame.json").read_text())
        record = json.loads((run / "records.json").read_text())
        if row.selection == "1":
            assert frame["block_values"] == row.block_size
            assert row.tier3_block_count == 128 / row.block_size
        else:
            assert frame["block_bytes"] == row.block_size * 8
        stage = next(stage for stage in record["performance"]["stages"] if stage["name"] == "codec_encode")
        samples = [sample["wall_ns"] for sample in stage["samples"]]
        assert row.first_repetition_ns == row.cold_start_ns == samples[0] > 0
        assert row.later_repetitions_ns == row.steady_state_ns == mean(samples[1:]) > 0
        assert row.encode_bytes_per_second > 0
        assert row.decode_bytes_per_second > 0
        assert row.compression_ratio_payload > 0
    assert len(pd.read_csv(tmp_path / "block_sensitivity.csv")) == 4


def test_save_error_sequences_cli_and_resume(tmp_path):
    from analysis.experiments.run_corpus import main

    params = dict(max_rows=128, error_bounds=(0.01,), repetitions=1)
    cases = build_v_case_matrix([11, 31], [FLOAT_FIXTURE], **params)
    initial = run_corpus(cases, tmp_path)
    assert set(initial.status) == {"ok"}
    assert not list(tmp_path.glob("corpus_runs/*/run/error_sequence.npy"))
    rows = main(["--selections", "11", "31", "--datasets", str(FLOAT_FIXTURE), "--max-rows", "128",
                 "--repetitions", "1", "--error-bounds", "0.01", "--save-error-sequences",
                 "--output-dir", str(tmp_path)])
    rows = rows.set_index("selection")
    assert set(rows.status) == {"ok"}
    exact, lossy = (Path(rows.loc[selection, "run_dir"]) for selection in ("11", "31"))
    assert not (exact / "error_sequence.npy").exists()
    errors = np.load(lossy / "error_sequence.npy", allow_pickle=False)
    values = np.loadtxt(FLOAT_FIXTURE, skiprows=1, max_rows=128)
    recovered = np.fromfile(lossy / "recovered.bin", dtype="<f8")
    np.testing.assert_array_equal(errors, recovered - values)
    assert np.sqrt(np.mean(errors**2)) == pytest.approx(rows.loc["31", "rmse"])
    resumed = run_corpus(cases, tmp_path, save_error_sequences=True).set_index("selection")
    assert resumed.run_dir.to_dict() == rows.run_dir.to_dict()


def test_skip_features_and_cleanup_binaries(tmp_path):
    from analysis.experiments.run_corpus import main

    rows = main(["--selections", "11", "31", "--datasets", str(FLOAT_FIXTURE), "--max-rows", "128",
                 "--repetitions", "1", "--rel-error-bounds", "1e-2", "--skip-features", "--cleanup-binaries",
                 "--output-dir", str(tmp_path)])
    rows = rows.set_index("selection")
    assert set(rows.status) == {"ok"}
    assert bool(rows.loc["31", "features_skipped"]) is True
    assert pd.isna(rows.loc["31", "feature_snapshot_hash"])
    assert "hurst" not in rows.columns
    assert rows.loc["31", "range"] > 0
    assert rows.loc["31", "riqd"] > 0
    assert rows.loc["31", "nrmse"] >= 0
    assert rows.loc["31", "eps_over_range"] == pytest.approx(1e-2)
    for run_dir in map(Path, rows["run_dir"]):
        assert not (run_dir / "recovered.bin").exists()
        assert not (run_dir / "frame.bin").exists()
        assert (run_dir / "records.json").exists()
    resumed = main(["--selections", "11", "31", "--datasets", str(FLOAT_FIXTURE), "--max-rows", "128",
                    "--repetitions", "1", "--rel-error-bounds", "1e-2", "--skip-features", "--cleanup-binaries",
                    "--output-dir", str(tmp_path)]).set_index("selection")
    assert resumed.run_dir.to_dict() == rows.run_dir.to_dict()


def test_select_physical_core_groups_and_pin_workers(tmp_path):
    from analysis.experiments.run_corpus import main
    from analysis.instrumentation import select_physical_core_groups

    groups = select_physical_core_groups(2, group_size=1)
    assert len(groups) == 2
    assert all(len(g) == 1 for g in groups)
    assert len({cpu for g in groups for cpu in g}) == 2

    with pytest.raises(ValueError, match="positive"):
        select_physical_core_groups(0)
    with pytest.raises(ValueError, match="physical cores"):
        select_physical_core_groups(10_000, group_size=1)

    with pytest.raises(ValueError, match="cannot be combined"):
        main(["--selections", "11", "--datasets", str(FLOAT_FIXTURE), "--max-rows", "64",
              "--workers", "2", "--pin-workers", "--cpu-affinity", "0", "--output-dir", str(tmp_path)])

    rows = main(["--selections", "11", "35", "--datasets", str(FLOAT_FIXTURE), "--max-rows", "128",
                 "--repetitions", "1", "--workers", "2", "--pin-workers", "--skip-features",
                 "--output-dir", str(tmp_path)])
    assert set(rows["status"]) == {"ok"}
    allowed = {str(g[0]) for g in groups}
    assert set(rows["cpu_affinity"]).issubset(allowed)
    assert rows["cpu_affinity"].notna().all()
