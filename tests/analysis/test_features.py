import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from scipy import stats
from scipy.interpolate import CubicSpline

from analysis.features import (extract_from_file, extract_multivariate_features,
                               extract_univariate_features, feature_snapshot_hash)
from analysis.features.catalog import (CORE_FEATURES, FEATURES, LAYERS, MULTIVARIATE_KEYS,
                                       SERIES_METADATA_COLUMNS, UNIVARIATE_KEYS)

DATASETS = Path(__file__).resolve().parents[2] / "datasets"


def _data_path(*parts):
    path = DATASETS.joinpath(*parts)
    if not path.is_file():
        pytest.skip(f"local data file unavailable: {path}")
    return path


def test_catalog_and_distribution():
    assert set(FEATURES) == set(LAYERS) == set("ABCDEFGHIJK")
    assert len(CORE_FEATURES) == 22
    assert {f.layer: sum(g.core for g in FEATURES[f.layer]) for f in CORE_FEATURES} == {
        "A": 10, "B": 5, "C": 3, "D": 3, "E": 1,
    }
    x = np.array([1., 1., 2., 3., 8.])
    f = extract_univariate_features(x)
    assert set(f) == set(UNIVARIATE_KEYS + SERIES_METADATA_COLUMNS)
    assert f["length"] == 5
    assert f["mean"] == 3
    assert f["variance"] == pytest.approx(x.var(ddof=1))
    assert f["std"] == pytest.approx(x.std(ddof=1))
    assert f["skewness"] == pytest.approx(stats.skew(x, bias=False))
    assert f["kurtosis"] == pytest.approx(stats.kurtosis(x, bias=False))
    assert (f["min"], f["max"], f["range"], f["median"], f["iqr"], f["mad"]) == (1, 8, 7, 2, 2, 1.8)
    assert f["gmean_or_hmean"] == pytest.approx(stats.gmean(x))


def test_correlations_periods_entropies_and_wavelet():
    x = np.sin(np.arange(1024) * (2 * np.pi / 32))
    f = extract_univariate_features(x)
    z = x - x.mean()
    rhos = np.array([np.sum(z[k:] * z[:-k]) / np.sum(z*z) for k in range(1, 11)])
    assert [f[k] for k in ("acf1", "acf_2", "acf_5", "acf_10")] == pytest.approx(rhos[[0, 1, 4, 9]])
    assert f["acf_abs_sum"] == pytest.approx(np.abs(rhos).sum())
    assert f["ljung_box_q"] == pytest.approx(len(x) * (len(x) + 2) * np.sum(rhos**2 / (len(x) - np.arange(1, 11))))
    assert f["pacf_k"] is not None and f["hurst"] > 0
    assert json.loads(f["top3_periods"])[0] == 32
    assert f["dominant_freq"] == 1 / 32
    assert f["seasonal_strength"] > .95 and f["trend_strength"] < .1
    assert f["seas_acf1"] > .95
    assert f["shannon_entropy"] > 0 and f["spectral_entropy"] < .01
    assert f["apen"] > 0 and f["sampen"] > 0 and 0 < f["perm_entropy"] < 1
    assert f["lz_complexity"] > 0 and f["turning_points_ratio"] > 0
    assert .9 < f["wavelet_lowfreq_energy_ratio"] < 1
    assert 0 < f["k_95"] <= f["k_99"] <= len(x)
    assert f["ec_k"] > .9 and f["dct_max"] > f["dct_std"] > 0


def test_smoothness_and_trend():
    t = np.arange(101.)
    x = (t / 20)**4
    f = extract_univariate_features(x)
    assert f["msd"] > 0
    assert f["msd"] == pytest.approx(np.abs(x[1::2] - CubicSpline(t[::2], x[::2])(t[1::2])).mean())
    assert f["mnd"] == pytest.approx(np.abs(np.diff(x, n=2)).mean() / 2)
    assert f["mld"] == pytest.approx(2 * f["mnd"])
    assert f["mld"] == f["second_diff_abs_mean"]
    assert f["local_var_mean"] > 0 and f["curvature_gain"] > .5
    linear = extract_univariate_features(t)
    assert linear["msd"] == pytest.approx(0)
    assert linear["linearity_r2"] == pytest.approx(1)
    assert linear["diff_mean"] == 1 and linear["diff2_std"] == 0


def test_drift_and_repetition():
    x = np.r_[np.zeros(512), np.full(512, 4.)]
    f = extract_univariate_features(x)
    assert f["sparsity"] == f["zero_ratio"] == f["dominant_value_ratio"] == .5
    assert f["unique_ratio"] == 2 / len(x)
    assert f["rle_mean_len"] == f["rle_max_len"] == 512
    assert f["repeat_ratio"] == 1 - 2 / len(x) and f["longest_repeat_proxy"] == 511
    assert f["change_point_count"] == 1
    assert f["max_kl_shift"] > 3 and f["rolling_mean_var_drift"] > 0
    assert f["cusum_peak"] == pytest.approx(512 / np.sqrt(39))
    assert f["piecewise_linear_mse"] == 0 and f["change_point_density"] == 1 / len(x)


def test_zero_mean_negative_mean_and_constant():
    f = extract_univariate_features(np.array([-2., -1., 1., 2.]))
    assert f["cv"] == pytest.approx(f["std"] / 1e-12)
    assert f["riqd"] == f["iqr_std"]
    assert f["gmean_or_hmean"] is None
    g = extract_univariate_features(np.array([-5., -4., -3.]))
    assert g["riqd"] == pytest.approx(g["iqr"] / 4)
    assert g["cv"] == pytest.approx(.25)
    c = extract_univariate_features(np.full(512, .1))
    assert c["variance"] == c["skewness"] == c["kurtosis"] == 0
    assert c["const_block_ratio"] == c["wavelet_lowfreq_energy_ratio"] == 1
    assert c["acf1"] == c["diff_std"] == c["sampen"] == c["shannon_entropy"] == 0
    assert c["k_95"] == c["k_99"] == 1
    assert c["dominant_freq"] is None


def test_missing_runs_and_metadata():
    x = np.array([0., 1., 2., np.nan, 50., 51., 52., np.inf])
    metadata = {"sampling_rate": 2, "physical_type": "temperature", "value_source": "test", "is_uniform_time": False}
    f = extract_univariate_features(x, metadata=metadata)
    assert f["length"] == 8 and f["missing_ratio"] == .25
    assert all(f[k] == v for k, v in metadata.items())
    assert f["mean"] == 26
    assert f["mnd"] == f["diff_std"] == 0 and f["diff_mean"] == 1
    for x in (np.empty(0), np.full(3, np.nan), np.array([1.])):
        f = extract_univariate_features(x)
        assert f["acf1"] is None and f["msd"] is None


@pytest.mark.parametrize("dtype,width", [(np.float16, 16), (np.float32, 32), (np.float64, 64)])
def test_float_representation(dtype, width):
    dtype_name = np.dtype(dtype).name
    f = extract_univariate_features(np.array([.125, 1.25, 1.25, -2.05], dtype=dtype), dtype=dtype_name)
    assert f["dtype_flag"] == dtype_name
    assert f["beta_mean"] == 2.25 and f["beta_max"] == 3
    assert f["decimal_native"] is True
    repeated = extract_univariate_features(np.ones(16, dtype=dtype), dtype=dtype_name)
    assert repeated["effective_mantissa_bits"] == 0 and repeated["exponent_mode_ratio"] == 1
    assert repeated["xor_zero_ratio"] == 1
    assert repeated["xor_leading_zeros_mean"] is repeated["xor_trailing_zeros_mean"] is None
    if width == 64:
        binary = extract_univariate_features(np.array([np.nextafter(1., 2.), 1.]))
        assert binary["beta_max"] > 15 and binary["decimal_native"] is False
        assert binary["xor_leading_zeros_mean"] == 63 and binary["xor_trailing_zeros_mean"] == 0
        assert binary["effective_mantissa_bits"] == 26


def test_integer_precision():
    x = np.int64(2**63 - 10) + np.arange(6, dtype=np.int64)
    f = extract_univariate_features(x, dtype="int64")
    assert f["dtype_flag"] == "int64"
    assert f["min"] == int(x[0]) and f["max"] == int(x[-1])
    assert f["unique_ratio"] == 1 and f["range"] == 5
    assert f["variance"] == pytest.approx(3.5)
    assert f["diff_mean"] == 1 and f["mnd"] == 0
    assert f["beta_mean"] is f["decimal_native"] is None


def test_block_sampling_keeps_real_neighbours():
    size, n = 16, 256
    mask = np.random.default_rng(42).choice(n // size, size=2, replace=False)
    assert abs(np.diff(mask)[0]) > 1
    x = np.tile(np.arange(size, dtype=float), n // size) + 100 * np.repeat(np.arange(n // size), size)
    f = extract_univariate_features(x, block_sample_ratio=.125, block_size=size)
    assert f["mean"] == pytest.approx(x.reshape(-1, size)[mask].mean())
    assert f["length"] == n and f["mnd"] == f["diff_std"] == 0
    assert f["diff_mean"] == 1
    assert f == extract_univariate_features(x, block_sample_ratio=.125, block_size=size)
    assert extract_univariate_features(x[:32], block_sample_ratio=.1, block_size=size) == extract_univariate_features(x[:32])
    with pytest.raises(ValueError, match="block_sample_ratio"):
        extract_univariate_features(x, block_sample_ratio=0)


def test_multivariate_and_snapshot():
    t = np.arange(80.)
    X = np.column_stack((t, t * 2, -t))
    X[12, 1] = np.nan
    f = extract_multivariate_features(X)
    assert set(f) == set(MULTIVARIATE_KEYS)
    assert f["col_corr_max"] == pytest.approx(1) and f["col_corr_min"] == pytest.approx(-1)
    assert f["col_corr_mean"] == pytest.approx(-1/3)
    assert f["pca_pc1_ratio"] == pytest.approx(1)
    assert f["col_mi_mean_proxy"] > 3 and f["mv_mnd_mean"] == 0
    a = feature_snapshot_hash({"a": np.float64(1), "b": False})
    assert a == feature_snapshot_hash({"b": False, "a": 1.0})
    assert len(a) == 64 and a != feature_snapshot_hash({"b": True, "a": 1.0})


def test_structured_npy_and_wide_outputs(tmp_path):
    x = np.zeros(12, dtype=[("time", "i8"), ("a", "f4"), ("b", "i8")])
    x["time"] = 2 * np.arange(12)
    x["a"] = np.arange(12)
    x["b"] = (2**63 - 100) + np.arange(12, dtype=np.int64)
    path, univariate, multivariate = (tmp_path / name for name in ("example.npy", "wide.csv", "multi.json"))
    np.save(path, x)
    f = extract_from_file(path, output_path=univariate, multivariate_output_path=multivariate)
    assert [row["dtype_flag"] for row in f["univariate"]] == ["float32", "int64"]
    assert f["univariate"][0]["sampling_rate"] == .5
    assert f["univariate"][1]["min"] == 2**63 - 100
    assert list(pd.read_csv(univariate)["column"]) == ["a", "b"]
    assert json.loads(multivariate.read_text()) == [f["multivariate"]]
    assert f["multivariate"]["col_corr_mean"] == pytest.approx(1)


@pytest.mark.parametrize("filename", ["int64-4var-missing-05mb.npy", "uint64-4var-missing-05mb.csv",
                                      "float32-4var-clean-05mb.txt"])
def test_codec_fixtures(filename):
    path = _data_path("codec-input-fixtures-v2", filename)
    manifest = json.loads(path.with_name("manifest.json").read_text())
    entry = next(row for row in manifest["files"] if row["file"] == filename)
    tables = extract_from_file(path, block_sample_ratio=.002, block_size=128)
    assert len(tables["univariate"]) == 4 and tables["multivariate"] is not None
    for row in tables["univariate"]:
        assert row["length"] == entry["rows"] and row["dtype_flag"] == entry["value_dtype"]
        assert row["missing_ratio"] == pytest.approx(entry["missing_cells_by_column"][row["column"]] / entry["rows"])
        assert row["std"] > 0


def test_forecast_data(tmp_path):
    path = _data_path("Forecast_TS", "ETTh1.csv")
    output = tmp_path / "forecast.json"
    f = extract_from_file(path, output_path=output, block_sample_ratio=.01, block_size=128)
    assert [row["column"] for row in f["univariate"]] == ["HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT"]
    assert f["univariate"][0]["length"] == 17420
    assert f["univariate"][0]["is_uniform_time"] is True
    assert f["univariate"][0]["sampling_rate"] == pytest.approx(1 / 3600)
    assert json.loads(output.read_text()) == f["univariate"]
    assert f["multivariate"]["pca_pc1_ratio"] > 0


def test_stationarity_distinguishes_noise_from_random_walk():
    noise = np.random.default_rng(42).normal(size=2048)
    stationary = extract_univariate_features(noise)
    walk = extract_univariate_features(noise.cumsum())
    assert 0 <= stationary["adf_pvalue"] < 0.05 <= walk["adf_pvalue"] <= 1
    assert 0 <= walk["kpss_pvalue"] < 0.05 <= stationary["kpss_pvalue"] <= 1


def test_sliding_kl_detects_an_off_center_shift():
    f = extract_univariate_features(np.r_[np.zeros(736), np.ones(288)])
    assert f["max_kl_shift"] > 2
    assert f["change_point_count"] == 1


def test_real_text_and_npy_represent_the_same_prefix():
    files = [_data_path("codec-input-fixtures-v2", f"float64-4var-missing-05mb.{ext}")
             for ext in ("csv", "txt", "npy")]
    rows = [extract_from_file(path, max_rows=600)["univariate"] for path in files]
    for group in zip(*rows):
        for field in ("min", "max", "mean", "beta_max", "missing_ratio", "xor_leading_zeros_mean"):
            assert [row[field] for row in group] == pytest.approx([group[0][field]] * len(group))


def test_k_999_uses_sorted_dct_energy():
    from scipy.fft import idct

    x = idct(np.sqrt([0.985, 0.011, 0.0035, 0.0005]), norm="ortho")
    row = extract_univariate_features(x)
    assert (row["k_95"], row["k_99"], row["k_999"]) == (1, 2, 3)
    assert extract_univariate_features(np.zeros(4))["k_999"] is None


def test_sampling_interval_from_timestamps_and_metadata(tmp_path):
    path = tmp_path / "timed.csv"
    path.write_text("timestamp,value\n2024-01-01T00:00:00Z,1\n2024-01-01T00:00:02Z,2\n2024-01-01T00:00:10Z,3\n")
    row, = extract_from_file(path)["univariate"]
    assert row["sampling_interval"] == 5
    assert row["is_uniform_time"] is False and row["sampling_rate"] is None
    row, = extract_from_file(path, metadata={"sampling_interval": 4})["univariate"]
    assert row["sampling_interval"] == 4
    assert extract_univariate_features(np.arange(3), metadata={"sampling_rate": 0.5})["sampling_interval"] == 2
    assert extract_univariate_features(np.arange(3))["sampling_interval"] is None


def test_parquet_export_with_optional_engine(monkeypatch, tmp_path):
    import pandas as pd

    from analysis.features._io import write_parquet

    path = tmp_path / "features.parquet"
    calls = []

    def capture(frame, target, *, index):
        calls.append((frame.to_dict("records"), target, index))

    monkeypatch.setattr(pd.DataFrame, "to_parquet", capture)
    rows = [{"length": 2}]
    write_parquet(rows, path)
    assert calls == [(rows, path, False)]

    def no_engine(*args, **kwargs):
        raise ImportError("No usable engine")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", no_engine)
    with pytest.raises(ImportError, match="Parquet export requires pyarrow or fastparquet"):
        write_parquet(rows, path)


@pytest.mark.parametrize('dtype,mantissa', [(np.float16, 10), (np.float32, 23), (np.float64, 52)])
def test_mantissa_active_width_and_exponent_entropy(dtype, mantissa):
    tiny_fraction = np.nextafter(dtype(1), dtype(2))
    for value, expected in ((0, 0), (1, 0), (1.5, 1), (tiny_fraction, mantissa)):
        assert extract_univariate_features(np.array([value], dtype=dtype))['effective_mantissa_bits'] == expected
    exponents = extract_univariate_features(np.array([1, 1.5, 2, 4], dtype=dtype))
    assert exponents['exponent_mode_ratio'] == .5
    assert exponents['exponent_entropy_bits'] == pytest.approx(1.5)
    assert exponents['effective_int_bitwidth'] is None


@pytest.mark.parametrize('dtype,width', [(np.float16, 16), (np.float32, 32), (np.float64, 64)])
def test_xor_nonzero_statistics(dtype, width):
    word_type = np.dtype(f'u{width // 8}')
    base = int(np.array([1], dtype=dtype).view(word_type)[0])
    words = np.array([base, base, base ^ 1, base ^ 65, base ^ 65], dtype=word_type)
    row = extract_univariate_features(words.view(dtype))
    assert row['xor_zero_ratio'] == .5
    assert row['xor_tz_le5_ratio'] == .5
    for name, zeros in [('leading', [width - 1, width - 7]), ('trailing', [0, 6])]:
        assert row[f'xor_{name}_zeros_mean'] == np.mean(zeros)
        assert row[f'xor_{name}_zeros_p50'] == np.percentile(zeros, 50)
        assert row[f'xor_{name}_zeros_p95'] == np.percentile(zeros, 95)
    for values, zero_ratio in [(np.ones(3, dtype=dtype), 1.), (np.ones(1, dtype=dtype), None),
                               (np.array([1., np.nan, 2.], dtype=dtype), None)]:
        undefined = extract_univariate_features(values)
        assert undefined['xor_zero_ratio'] == zero_ratio
        assert all(undefined[key] is None for key in undefined if key.startswith('xor_') and key != 'xor_zero_ratio')


@pytest.mark.parametrize('dtype,values', [
    ('int8', [-128, -127, -120, 7, 7, 0, -1]),
    ('int16', [30, 1, -8, 120, -7, 120, 121]),
    ('int64', [-(2**63), 2**63 - 1, -(2**63), 2**63 - 1, 0]),
    ('uint64', [2**64 - 1, 0, 2**64 - 1, 0]),
    ('uint64', [2**63 - 2, 2**63, 2**63 - 1, 2**63 + 1]),
    ('uint64', [2**64 - 3, 2**64 - 2, 2**64 - 1]),
])
def test_integer_zigzag_statistics(dtype, values):
    def diff(xs):
        return [b - a for a, b in zip(xs, xs[1:])]

    x = np.array(values, dtype=dtype)
    row = extract_univariate_features(x)
    span = max(values) - min(values)
    assert row['effective_int_bitwidth'] == span.bit_length()
    assert row['effective_int_bitwidth_ratio'] == span.bit_length() / (x.itemsize * 8)
    assert row['effective_mantissa_bits'] is None and row['xor_zero_ratio'] is None
    delta = diff(values)
    for prefix, differences in [('delta', delta), ('dod', diff(delta))]:
        widths = [(2*d if d >= 0 else -2*d - 1).bit_length() for d in differences]
        assert row[f'{prefix}_zigzag_bits_mean'] == pytest.approx(np.mean(widths))
        assert row[f'{prefix}_zigzag_bits_p95'] == pytest.approx(np.percentile(widths, 95))
    for limit in (1, 7, 127):
        assert row[f'small_delta_le{limit}_ratio'] == sum(abs(d) <= limit for d in delta) / len(delta)
    assert row['delta_sign_flip_ratio'] == sum(a*b < 0 for a, b in zip(delta, delta[1:])) / (len(delta) - 1)


def test_integer_constant_and_missing_adjacency():
    row = extract_univariate_features(np.array([1, 2, 1000, 8, 7], dtype='int16'),
                                       valid_mask=np.array([True, True, False, True, True]))
    assert row['delta_zigzag_bits_mean'] == 1.5
    assert row['small_delta_le1_ratio'] == 1
    assert row['dod_zigzag_bits_mean'] is row['delta_sign_flip_ratio'] is None
    row = extract_univariate_features(np.full(16, 13, dtype='int8'))
    assert row['effective_int_bitwidth'] == row['delta_zigzag_bits_mean'] == row['dod_zigzag_bits_mean'] == 0
    assert row['dominant_value_ratio'] == 1 and row['sparsity'] == row['zero_ratio'] == 0


def test_byte_entropy_and_bounded_lz(monkeypatch):
    import zlib
    from analysis.features import _complexity

    x = np.tile(np.array([0, 256], dtype='>u2'), 1024)
    row = extract_univariate_features(x)
    assert row['byte_shannon_entropy'] == pytest.approx(stats.entropy([3, 1], base=2))
    assert row['byte_shuffle_entropy'] == .5
    assert 0 < row['byte_lz_ratio'] < .1
    assert extract_univariate_features(x.astype('<u2'))['byte_lz_ratio'] == row['byte_lz_ratio']
    monkeypatch.setattr(_complexity, '_lz4_compress', None)
    x = np.tile(x, 20)
    start = (len(x) - 32768) // 2
    expected = x[start:start + 32768].astype('<u2').tobytes()
    assert _complexity.byte_features(x)['byte_lz_ratio'] == len(zlib.compress(expected, level=1)) / 65536


def test_quantile_entropy_and_permutation_ties():
    x = np.arange(320.)
    outliers = x + 1000
    outliers[-1] = 1e15
    for values in (x, outliers):
        row = extract_univariate_features(values)
        assert row['shannon_entropy'] == row['value_quantile_entropy_bits'] == pytest.approx(5)
    assert extract_univariate_features(np.repeat([0., 1.], 32))['shannon_entropy'] == 1
    constant = extract_univariate_features(np.ones(40))
    assert constant['perm_entropy'] == 0 and constant['spectral_entropy'] is None
    assert extract_univariate_features(np.r_[np.zeros(20), np.ones(20)])['perm_entropy'] > 0


def test_template_and_spectral_entropy_in_bits():
    values = np.array([0., 0., 0., 1., 0., 0., 1., 0.])
    twos = np.lib.stride_tricks.sliding_window_view(values, 2)
    threes = np.lib.stride_tricks.sliding_window_view(values, 3)

    def matches(rows):
        return (rows[:, None] == rows).all(axis=-1).sum(axis=1)

    pair_a = (matches(twos[:-1]) - 1).sum()
    pair_b = (matches(threes) - 1).sum()
    row = extract_univariate_features(values)
    assert row['apen'] == pytest.approx(np.log2(matches(twos) / len(twos)).mean() -
                                        np.log2(matches(threes) / len(threes)).mean())
    assert row['sampen'] == pytest.approx(-np.log2(pair_b / pair_a))
    t = 2 * np.pi * np.arange(128) / 128
    row = extract_univariate_features(np.sin(3*t) + np.cos(12*t))
    assert row['spectral_entropy'] == pytest.approx(1.)


def test_multilevel_lz_detects_patterns_lost_by_binary_discretization():
    ordered = np.tile(np.arange(8), 1024)
    random = np.random.default_rng(42).integers(0, 4, len(ordered)) + 4*(ordered >= 4)
    regular = extract_univariate_features(ordered)['lz_complexity']
    varied = extract_univariate_features(random)['lz_complexity']
    assert 0 < regular < varied < 1.5


def test_relative_smoothness_and_dct_blocks():
    from scipy.fft import idct

    x = np.r_[np.zeros(32), np.tile([0., 3.], 16), np.full(32, 3.)]
    row = extract_univariate_features(x)
    assert row['const_block_ratio'] == extract_univariate_features(x + 1000)['const_block_ratio'] == 2/3
    assert row['mnd_over_iqr'] == pytest.approx(row['mnd'] / row['iqr'])
    sparse = extract_univariate_features(np.r_[np.zeros(63), 1.])
    assert sparse['iqr'] == 0 and sparse['mnd_over_iqr'] is None and sparse['const_block_ratio'] == .5
    coeff = np.zeros(64)
    coeff[:2] = np.sqrt([.6, .4])
    row = extract_univariate_features(np.r_[np.ones(64), idct(coeff, norm='ortho')])
    assert row['block_dct_k99_ratio_mean'] == 1.5 / 64
    assert row['block_dct_k99_ratio_p95'] == pytest.approx(1.95 / 64)
    for level in ('95', '99', '999'):
        assert row[f'k_{level}_ratio'] == row[f'k_{level}'] / 128


def test_multiscale_wavelet_energy():
    pywt = pytest.importorskip('pywt')
    x = np.sin(np.arange(512) * 2*np.pi / 8)
    approx, *detail = pywt.wavedec(x, 'db4', level=4)
    energy = [np.sum(c**2) for c in [approx, *detail]]
    assert extract_univariate_features(x)['wavelet_lowfreq_energy_ratio'] == pytest.approx(energy[0] / sum(energy))
    assert extract_univariate_features(np.array([1., -1.]))['wavelet_lowfreq_energy_ratio'] == 0


def test_adaptive_drift_js_symmetry_and_ar1_correction():
    half = np.r_[np.zeros(8), np.ones(8)]
    short = extract_univariate_features(half)
    expected = stats.entropy([8.5] + [.5]*15, [.5]*15 + [8.5], base=2)
    assert short['max_kl_shift'] == pytest.approx(expected)
    assert 0 < short['max_js_shift'] < 1
    assert short['max_js_shift'] == pytest.approx(extract_univariate_features(half[::-1])['max_js_shift'])
    assert extract_univariate_features(half[:-1])['max_js_shift'] is None
    smooth = extract_univariate_features(np.sin(np.arange(256) * 2*np.pi / 256))
    assert smooth['acf1'] > .95 and smooth['change_point_count'] == 0


def test_sampled_long_period_uses_contiguous_global_window():
    x = np.sin(np.arange(100_000) * 2*np.pi / 2000)
    start = (len(x) - 65536) // 2
    global_row = extract_univariate_features(x[start:start + 65536])
    sampled = extract_univariate_features(x, block_sample_ratio=.1)
    assert json.loads(sampled['top3_periods'])[0] == pytest.approx(2000, rel=.01)
    assert sampled['mean'] != global_row['mean']
    for key in ('top3_periods', 'adf_pvalue', 'kpss_pvalue', 'hurst', 'seasonal_strength', 'trend_strength',
                'apen', 'sampen', 'spectral_entropy', 'k_99_ratio', 'wavelet_lowfreq_energy_ratio',
                'dominant_freq', 'max_kl_shift', 'max_js_shift', 'change_point_count'):
        assert sampled[key] == global_row[key]
    x = np.r_[np.sin(np.arange(3000) * 2*np.pi / 75), np.full(5000, np.nan), np.arange(1200.)]
    sampled = extract_univariate_features(x, block_sample_ratio=.1)
    assert json.loads(sampled['top3_periods'])[0] == 75
    assert sampled['spectral_entropy'] == extract_univariate_features(x[:3000])['spectral_entropy']


def test_standardized_pca_difference_correlations_and_mi():
    rng = np.random.default_rng(42)
    basis = rng.normal(size=(1024, 2))
    orthogonal, _ = np.linalg.qr(basis - basis.mean(axis=0))
    x = np.column_stack((orthogonal[:, 0], orthogonal[:, 0], orthogonal[:, 1]))
    row = extract_multivariate_features(x)
    scaled = extract_multivariate_features(x * [1, 1e6, 1])
    assert row['pca_pc1_ratio'] == pytest.approx(2/3)
    for key in ('pca_pc1_ratio', 'pca_k95_ratio', 'effective_rank', 'mv_rel_mnd_mean'):
        assert row[key] == pytest.approx(scaled[key])
    assert row['pca_k95_ratio'] == pytest.approx(2/3)
    assert row['effective_rank'] == pytest.approx(np.exp(stats.entropy([2, 1])))
    x = rng.normal(size=(2048, 2))
    assert extract_multivariate_features(x)['col_mi_mean_proxy'] < .04
    x = np.column_stack((np.arange(10.)**2, -(np.arange(10.)**2)))
    x[[0, 4, 9], 1] = np.nan
    row = extract_multivariate_features(x)
    assert row['col_corr_mean'] == pytest.approx(-1.)
    assert [row['col_abs_corr_mean'], row['diff_col_corr_mean']] == pytest.approx([1., 1.])


def test_wide_mi_pair_sample():
    from analysis.features.extractor import _mi_pairs

    left, right = _mi_pairs(128)
    assert len(set(zip(left, right))) == 512
    assert np.all((0 <= left) & (left < right) & (right < 128))
    np.testing.assert_array_equal(_mi_pairs(128), (left, right))
    assert extract_multivariate_features(np.random.default_rng(42).normal(size=(1024, 65)))['col_mi_mean_proxy'] < .04
