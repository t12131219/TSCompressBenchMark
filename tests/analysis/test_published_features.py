import csv
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from analysis.features import extract_from_file, extract_multivariate_features, extract_univariate_features
from analysis.features.catalog import (DESCRIPTION_COLUMNS, MULTIVARIATE_KEYS, SAMPLING_AUDIT_COLUMNS,
                                       SERIES_METADATA_COLUMNS, UNIVARIATE_KEYS)
from tests.inputs.published_pool import published_pool

ROOT = Path(__file__).resolve().parents[2]


def cli_tables(output, *args, prefix=None):
    prefix_args = ["--out-prefix", prefix] if prefix is not None else []
    p = subprocess.run([sys.executable, "-m", "analysis.features", *map(str, args), "--output-dir", str(output),
                        *prefix_args], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    tables = {}
    for name in ("univariate", "multivariate", "spatial", "temporal_tensor"):
        file = output / f"{prefix + '_' if prefix else ''}{name}.csv"
        with file.open() as stream:
            tables[name] = list(csv.DictReader(stream))
    return tables


def test_layout_routing_and_manifest_filters(published_pool, tmp_path):
    fields = published_pool["spatial"]
    tables = cli_tables(tmp_path / "space", "--manifest", fields[0].manifest_path, "--size-tier", "spatial_field")
    assert {r["dataset_id"] for r in tables["spatial"]} == {d.dataset_id for d in fields}
    assert all(not tables[name] for name in ("univariate", "multivariate", "temporal_tensor"))
    for row in tables["spatial"]:
        dataset = next(d for d in fields if d.dataset_id == row["dataset_id"])
        assert json.loads(row["field_shape"]) == list(dataset.field_shape)
        assert float(row["spatial_mean"]) == pytest.approx(np.load(dataset.dataset_path).mean())
    assert any(r["spatial_view"] == "2d_slice" for r in tables["spatial"])
    tensor = next(d for d in published_pool["v"] if d.layout == "3d_temporal_tensor")
    tables = cli_tables(tmp_path / "tensor", "--dataset", tensor.dataset_path, prefix="sensor")
    row, = tables["temporal_tensor"]
    assert [row[key] for key in ("time_steps", "n_sensors", "n_features")] == ["4", "3", "2"]
    assert all(not tables[name] for name in ("univariate", "multivariate", "spatial"))
    joint = next(d for d in published_pool["v"] if d.columns == ("P", "Q") and d.view == "natural_continuous")
    tv = next(d for d in published_pool["tv"] if d.dataset_id == joint.dataset_id)
    for dataset in (joint, tv):
        tables = cli_tables(tmp_path / dataset.representation, "--dataset", dataset.dataset_path, "--view", dataset.view)
        assert [r["column"] for r in tables["univariate"]] == list(dataset.columns)
        assert {r["dataset_id"] for r in tables["univariate"]} == {dataset.dataset_id}
        assert len(tables["multivariate"]) == (1 if dataset is joint else 0)


def test_imputed_features_use_filled_values(published_pool, tmp_path):
    missing = published_pool["missing_suite"]
    imputed = next(d for d in missing if d.variant == "impute_zero" and d.columns == ("snow_depth", "sunshine")
                   and d.view == "real")
    raw = next(d for d in missing if d.mask_path == imputed.mask_path and d.variant == "raw_missing"
               and d.representation == imputed.representation)
    tables = cli_tables(tmp_path, "--dataset", imputed.dataset_path)
    first, second = tables["univariate"]
    joint, = tables["multivariate"]
    values = np.load(imputed.dataset_path)
    assert json.loads(joint["ordered_columns"]) == list(imputed.columns)
    assert first["mask_path"] == second["mask_path"] == str(imputed.mask_path)
    assert float(first["input_missing_rate"]) == np.load(imputed.mask_path).mean()
    assert float(first["missing_rate"]) == float(first["missing_ratio"]) == 0
    assert float(first["mean"]) == values[:, 0].mean() == 2.25
    assert int(first["longest_selected_run"]) == len(values)
    assert float(joint["col_corr_mean"]) == pytest.approx(extract_multivariate_features(values)["col_corr_mean"])
    rows = extract_from_file(raw.dataset_path)
    assert rows["univariate"][0]["n_selected_valid"] == len(values) - 1
    assert rows["multivariate"]["col_corr_mean"] != float(joint["col_corr_mean"])


def test_numeric_keys_window_features_and_audit(published_pool):
    assert not (set(DESCRIPTION_COLUMNS + SERIES_METADATA_COLUMNS + SAMPLING_AUDIT_COLUMNS)
                & set(UNIVARIATE_KEYS + MULTIVARIATE_KEYS))
    dataset = next(d for d in published_pool["v"] if d.columns == ("P", "Q") and d.view == "natural_continuous")
    window = np.load(dataset.dataset_path)[2:8]
    tables = extract_from_file(dataset.dataset_path, skip_rows=2, max_rows=6, block_size=2,
                               block_sample_ratio=0.5, seed=1)
    column = tables["univariate"][0]
    joint = tables["multivariate"]
    for row in (column, joint):
        assert row["logical_start"] == 2 and row["read_rows"] == 6
        assert [row[key] for key in SAMPLING_AUDIT_COLUMNS] == [6, 4, 4, 2, 1, 0.5, 4 / 6]
        assert row["manifest_beta_mean"] == dataset.entry["beta_mean"]
        assert row["manifest_pc1_var_ratio"] == dataset.entry["pc1_var_ratio"]
    assert column["beta_mean"] == extract_univariate_features(window[:4, 0])["beta_mean"]
    assert joint["pca_pc1_ratio"] == pytest.approx(extract_multivariate_features(window[:4])["pca_pc1_ratio"])


def test_undefined_short_series_features():
    for values in (np.arange(1.), np.arange(2.), np.ones(15), np.arange(15.)):
        row = extract_univariate_features(values)
        if len(values) < 2 or np.ptp(values) == 0:
            assert row["spectral_entropy"] is None
        assert row["change_point_count"] is None
    separated = np.r_[np.arange(9.), np.nan, np.arange(9.)]
    assert extract_univariate_features(separated)["change_point_count"] is None
    assert extract_univariate_features(np.ones(16))["change_point_count"] == 0
    assert extract_univariate_features(np.array([0., 1., 0.]))["spectral_entropy"] == 0


@pytest.mark.parametrize('ndim', [2, 3])
def test_spatial_features_on_known_field(published_pool, tmp_path, ndim):
    from dataclasses import replace
    from scipy.fft import dctn

    dataset = published_pool['spatial'][0]
    grid = np.indices((4,) * ndim) + 1
    field = np.prod(grid, axis=0).astype(np.float32)
    path = tmp_path / 'field.npy'
    np.save(path, field.ravel())
    dataset = replace(dataset, dataset_path=path, field_shape=field.shape, axis_order=None)
    row = extract_from_file(path, published=dataset)['spatial']
    assert row['n_elements'] == row['n_finite'] == field.size
    assert row['spatial_mnd'] == 0 and row['spatial_mld'] == 1
    assert row['axis_anisotropy'] == 1
    assert row['block4_const_ratio'] == 0
    energy = np.sort(dctn(field.astype(float), norm='ortho').ravel()**2)
    top = (len(energy) + 9) // 10
    assert row['block4_dct_top10_energy_ratio'] == pytest.approx(energy[-top:].sum() / energy.sum())
    assert 0 < row['byte_shuffle_entropy'] <= row['byte_shannon_entropy'] <= 8


def test_spatial_4d_central_slice_and_bounded_volume(published_pool, tmp_path, monkeypatch):
    from dataclasses import replace
    from analysis.features import _fields

    dataset = published_pool['spatial'][0]
    field = np.zeros((8, 8, 8, 3), dtype=np.float32)
    i, j, k = np.indices(field.shape[:-1])
    field[..., 1] = i + 2*j + 5*k
    path = tmp_path / 'field4d.npy'
    np.save(path, field)
    dataset = replace(dataset, dataset_path=path, field_shape=field.shape, axis_order=('x', 'y', 'z', 'time'))
    monkeypatch.setattr(_fields, '_MAX_ELEMENTS', 4**3)
    sampled = _fields._central_volume(field[..., 1])
    assert sampled.size <= 4**3 and np.shares_memory(sampled, field)
    assert sampled[0, 0, 0] == field[2, 2, 2, 1]
    row = extract_from_file(path, published=dataset)['spatial']
    assert row['n_finite'] == field.size and row['spatial_mean'] == pytest.approx(field.mean())
    assert row['axis_anisotropy'] == 5
    assert row['spatial_mnd'] == row['spatial_mld'] == 0


def test_temporal_tensor_features(published_pool, tmp_path):
    from dataclasses import replace

    dataset = next(d for d in published_pool['v'] if d.layout == '3d_temporal_tensor')
    wave = np.sin(np.arange(32) * 2*np.pi / 8)
    x = wave[:, None, None] * np.array([1, 2, 4])[None, :, None] * np.array([1, -2])[None, None, :]
    path = tmp_path / 'tensor.npy'
    np.save(path, x)
    row = extract_from_file(path, published=replace(dataset, dataset_path=path))['temporal_tensor']
    assert row['tensor_mean'] == pytest.approx(x.mean())
    assert row['tensor_std'] == pytest.approx(x.std())
    assert row['tensor_iqr'] == pytest.approx(np.subtract(*np.percentile(x, [75, 25])))
    assert row['tensor_acf1_mean'] == pytest.approx(np.dot(wave[:-1], wave[1:]) / np.dot(wave, wave))
    mnd = np.abs(np.diff(wave, n=2)).mean() / 2
    assert row['tensor_mnd_over_iqr_mean'] == pytest.approx(mnd / np.subtract(*np.percentile(wave, [75, 25])))
    assert row['sensor_corr_mean'] == pytest.approx(1)
    assert row['feature_corr_mean'] == pytest.approx(-1)


def test_published_timestamp_features_and_metadata(published_pool, tmp_path):
    from dataclasses import replace
    from scipy.stats import entropy
    from analysis.features.catalog import TABLE_COLUMNS

    original = next(d for d in published_pool['tv'] if d.layout == 'structured_tv' and d.format == 'npy')
    clock = original.time['column']
    field = np.zeros(5, dtype=[(clock, 'i8')] + [(name, original.dtype) for name in original.columns])
    path = tmp_path / 'timed.npy'
    metadata = {'raw_out_of_order_ratio': .2, 'precision_quota_bucket': 'integer', 'label_path': 'labels.npy'}
    dataset = replace(original, dataset_path=path, entry={**original.entry, **metadata})
    for key in metadata:
        assert key in DESCRIPTION_COLUMNS and key in SERIES_METADATA_COLUMNS
        assert TABLE_COLUMNS['univariate'].count(key) == 1
    epoch = 2**63 - 100
    field[clock] = epoch + np.arange(5, dtype=np.int64)*10
    np.save(path, field)
    row = extract_from_file(path, published=dataset)['univariate'][0]
    assert row['ts_dod_zero_ratio'] == 1
    assert row['ts_dod_entropy_bits'] == row['ts_jitter_std'] == row['ts_gap_ratio'] == 0
    assert all(row[key] == value for key, value in metadata.items())

    steps = np.array([10, 10, 12, 35], dtype=np.int64)
    field[clock] = epoch + np.r_[0, steps.cumsum()]
    np.save(path, field)
    row = extract_from_file(path, published=dataset, metadata={'physical_type': 'test'})['univariate'][0]
    assert row['ts_dod_zero_ratio'] == 1/3
    assert row['ts_dod_entropy_bits'] == pytest.approx(entropy([1, 1, 1], base=2))
    assert row['ts_jitter_std'] == pytest.approx(steps.std())
    assert row['ts_gap_ratio'] == .25
    assert all(row[key] == value for key, value in metadata.items())
    truncated = extract_from_file(path, published=dataset, max_rows=2)['univariate'][0]
    assert truncated['ts_dod_zero_ratio'] is truncated['ts_dod_entropy_bits'] is None
    assert truncated['ts_jitter_std'] == truncated['ts_gap_ratio'] == 0
