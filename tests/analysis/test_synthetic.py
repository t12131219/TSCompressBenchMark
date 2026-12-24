import numpy as np
import pytest

from analysis.features import extract_univariate_features
from analysis.synthetic import (generate_ablation_series, generate_decimal_precision, generate_length_dtype,
                                generate_multivariate_coupling, generate_outlier_spikes, generate_regime_drift,
                                generate_spectral_concentration, generate_timestamp_jitter)


@pytest.mark.parametrize("knob,measure,values,direction", [
    ("acf1", "acf1", [-.8, -.4, 0, .4, .8], 1),
    ("smoothness_mnd", "mnd", [0, .1, .25, .5, 1], 1),
    ("variance", "variance", [0, .25, 1, 4, 9], 1),
    ("decimal_precision_beta", "beta_mean", [0, 2, 4, 8, 12], 1),
    ("sparsity", "sparsity", [0, .1, .25, .5, 1], 1),
    ("exponent_jump", "exponent_mode_ratio", [0, .1, .25, .4, .5], -1),
])
def test_ablation_monotonicity(knob, measure, values, direction):
    length, scale = 2048, 2.
    series = [generate_ablation_series(knob, level, length=length, scale=scale) for level in values]
    assert all(x.shape == (length,) and x.dtype == np.float64 for x in series)
    features = [extract_univariate_features(x) for x in series]
    assert np.all(direction * np.diff([f[measure] for f in features]) > 0)
    if knob in {"acf1", "smoothness_mnd"}:
        assert [f["std"] for f in features] == pytest.approx([scale] * len(values))
    elif knob == "variance":
        assert [f["variance"] for f in features] == pytest.approx(np.array(values) * scale**2)
    elif knob == "decimal_precision_beta":
        assert [f["beta_max"] for f in features] == values
        assert all(f["decimal_native"] for f in features)
    elif knob in {"sparsity", "exponent_jump"}:
        assert [np.sqrt(np.mean(x*x)) for x in series if np.any(x)] == pytest.approx(
            [scale] * sum(np.any(x) for x in series))
    if knob == "exponent_jump":
        jumps = [np.count_nonzero(np.diff(np.frexp(np.abs(x))[1])) for x in series]
        assert np.all(np.diff(jumps) > 0)


def test_reproducibility_and_validation():
    settings = {"feature": "acf1", "value": .6, "length": 128}
    a = generate_ablation_series(**settings, seed=11)
    assert np.array_equal(a, generate_ablation_series(**settings, seed=11))
    assert not np.array_equal(a, generate_ablation_series(**settings, seed=12))
    with pytest.raises(ValueError, match="unknown ablation feature"):
        generate_ablation_series("unknown", 0)
    with pytest.raises(ValueError, match="integer"):
        generate_ablation_series("decimal_precision_beta", .5)


@pytest.mark.parametrize("beta", [16, 17])
def test_decimal_precision_above_fifteen(beta):
    length, seed = 512, 7
    values = generate_ablation_series("decimal_precision_beta", beta, length=length, seed=seed)
    rounded = np.round(np.random.default_rng(seed).uniform(-1, 1, length), beta)
    rounded[0] = 10. ** -beta
    np.testing.assert_array_equal(values, rounded)
    with pytest.raises(ValueError, match="integer"):
        generate_decimal_precision(18)


@pytest.mark.parametrize("dtype,bits,storage", [("float64", 52, np.uint64), ("float32", 23, np.uint32)])
def test_random_ieee754_mantissas(dtype, bits, storage):
    values = generate_ablation_series("decimal_precision_beta", "binary_ieee754", length=4096, dtype=dtype)
    mantissas = values.view(storage) & storage((1 << bits) - 1)
    assert values.dtype == np.dtype(dtype)
    assert np.all((abs(values) >= .5) & (abs(values) < 1.))
    assert {np.sign(values).min(), np.sign(values).max()} == {-1, 1}
    assert np.unique(mantissas).size > .99 * len(values)
    assert ((mantissas & 1) != 0).mean() == pytest.approx(.5, abs=.04)
    np.testing.assert_array_equal(values, generate_decimal_precision("binary_ieee754", dtype=dtype))


def test_regime_drift_strength_increases_kl_shift():
    settings = dict(n_regimes=4, length=4096, seed=11)
    levels = [generate_regime_drift(strength, **settings) for strength in (0., 2., 6.)]
    kls = [extract_univariate_features(level)["max_kl_shift"] for level in levels]
    assert kls[0] < kls[1] < kls[2]
    mild, shifted = np.array_split(levels[-1], 4)[:2]
    assert shifted.mean() - mild.mean() == pytest.approx(6, abs=.2)
    assert shifted.var() / mild.var() == pytest.approx(7, rel=.2)
    np.testing.assert_array_equal(levels[-1], generate_ablation_series("regime_drift", 6., **settings))
    np.testing.assert_array_equal(generate_regime_drift(6., length=512, n_regimes=1), generate_length_dtype(length=512))


def test_spectral_concentration_changes_retained_coefficients_and_entropy():
    settings = dict(length=2048, seed=5)
    concentrated = generate_spectral_concentration(1, snr_db=40, **settings)
    spread = generate_spectral_concentration(32, snr_db=40, **settings)
    noisy = generate_spectral_concentration(1, snr_db=0, **settings)
    features = [extract_univariate_features(x) for x in (concentrated, spread, noisy)]
    for name in ("k_99_ratio", "spectral_entropy"):
        a, b, c = [f[name] for f in features]
        assert a < b < c
    assert features[0]["k_99"] == 1
    np.testing.assert_array_equal(spread, generate_ablation_series("spectral_concentration", 32, snr_db=40, **settings))


@pytest.mark.parametrize("rho", [0., .3, .7, .95, .99])
def test_multivariate_coupling_controls_correlation_and_scale(rho):
    data = generate_multivariate_coupling(rho, length=16384, n_cols=4, scale_heterogeneity=8)
    assert data.shape == (16384, 4)
    correlation = np.corrcoef(data, rowvar=False)[np.triu_indices(4, k=1)]
    np.testing.assert_allclose(correlation, rho, atol=.035)
    assert data[:, -1].std() / data[:, 0].std() == pytest.approx(8., rel=.04)


def test_outlier_spikes_match_anomaly_mask():
    options = dict(length=512, seed=11)
    reference, empty = generate_outlier_spikes(0., **options)
    values, mask = generate_ablation_series("outlier_spikes", .15, spike_sigma=9., **options)
    assert not empty.any()
    control, control_mask = generate_outlier_spikes(.15, spike_sigma=0, **options)
    assert not control_mask.any()
    np.testing.assert_array_equal(control, reference)
    assert mask.dtype == np.bool_ and mask.shape == values.shape == (512,)
    assert mask.sum() == round(.15 * 512)
    np.testing.assert_array_equal(mask, values != reference)
    np.testing.assert_allclose(abs(values - reference)[mask], 9 * reference.std(ddof=1))


@pytest.mark.parametrize("jitter", [0, 1, 5, 20])
@pytest.mark.parametrize("ooo_ratio", [0., .13])
def test_timestamp_jitter_and_out_of_order_rate(jitter, ooo_ratio):
    options = dict(length=512, cadence_ms=100, dtype="int16")
    values, timestamps = generate_ablation_series("timestamp_jitter", jitter, ooo_ratio=ooo_ratio, **options)
    assert timestamps.dtype == np.int64 and values.dtype == np.int16
    order = timestamps.argsort()
    assert abs(np.arange(len(order)) - order).max() <= (1 if ooo_ratio else 0)
    offsets = timestamps[order] - np.arange(len(timestamps)) * 100
    assert (offsets.min(), offsets.max()) == (-jitter, jitter)
    assert np.count_nonzero(np.diff(timestamps) < 0) == round(ooo_ratio * (len(timestamps) - 1))
    original, time = generate_timestamp_jitter(jitter, **options)
    np.testing.assert_array_equal(values[order], original)
    np.testing.assert_array_equal(timestamps[order], time)


@pytest.mark.parametrize("length,dtype", [(512, "float32"), (4096, "int16"), (65536, "int64"), (1048576, "uint16")])
def test_dtype_and_length_controls(length, dtype):
    data = generate_length_dtype(length=length, dtype=dtype, scale=100)
    assert data.shape == (length,) and data.dtype == np.dtype(dtype)
    original = generate_length_dtype(length=512, scale=100)
    expected = original if dtype == "float32" else np.rint(original + (32768 if dtype == "uint16" else 0))
    np.testing.assert_array_equal(data[:512], expected.astype(dtype))
    custom = generate_ablation_series("variance", 1, length=length, dtype=dtype)
    assert custom.shape == (length,) and custom.dtype == np.dtype(dtype)
