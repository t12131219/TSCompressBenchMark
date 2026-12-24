"""Seeded parameter sweeps for individual time-series features."""

import numpy as np
from scipy.signal import lfilter


def _unit_std(x):
    return (x - x.mean()) / x.std(ddof=1)


def generate_ablation_series(feature: str, value: float | str, *, length: int = 4096,
                             seed: int = 42, scale: float = 1.0, dtype: str = "float64",
                             **knob_options) -> np.ndarray | tuple[np.ndarray, np.ndarray]:
    """Generate a series for one feature setting.

    For the new controls, ``value`` specifies precision, drift strength,
    number of sinusoids, column correlation, spike density, or jitter in ms.
    Spike and timestamp controls also return the anomaly mask or timestamps.

    Reuse the seed and length across a sweep to share the random input.
    ``acf1`` is the population AR(1) coefficient. ``smoothness_mnd`` (0–1)
    controls the strength of alternating deviations from a linear trend. Both
    keep sample standard deviation at ``scale``. ``variance`` sets sample
    variance to ``value * scale**2``. ``decimal_precision_beta`` sets the maximum
    decimal places (0–17), or accepts ``binary_ieee754``. ``sparsity`` sets the fraction of zero observations;
    ``exponent_jump`` (0–0.5) sets the fraction of isolated observations in the
    higher exponent group. Both use ``scale`` as the RMS of nonzero-energy series.
    """
    settings = dict(length=length, seed=seed, scale=scale, dtype=dtype)
    if feature in _GENERATORS:
        return _GENERATORS[feature](value, **settings, **knob_options)
    if knob_options:
        raise TypeError(f"unexpected options for {feature}: {', '.join(knob_options)}")
    _validate_series(length, scale)
    if not np.isfinite(value):
        raise ValueError("value must be finite")
    rng = np.random.default_rng(seed)
    if feature == "acf1":
        if not -1 < value < 1:
            raise ValueError("acf1 must be in (-1, 1)")
        noise = rng.standard_normal(length + 1)
        series, _ = lfilter([np.sqrt(1 - value**2)], [1, -value], noise[1:], zi=[value * noise[0]])
        return _cast_values(_unit_std(series) * scale, dtype)
    if feature == "variance":
        if value < 0:
            raise ValueError("variance must be nonnegative")
        return _cast_values(_unit_std(rng.standard_normal(length)) * (np.sqrt(value) * scale), dtype)
    if feature == "smoothness_mnd":
        if not 0 <= value <= 1 or length < 3:
            raise ValueError("smoothness_mnd must be in [0, 1] and requires length >= 3")
        trend = _unit_std(np.arange(length, dtype=float))
        rough = np.where(np.arange(length) % 2, 1.0, -1.0)
        rough -= trend * np.dot(trend, rough) / (length - 1)
        series = scale * (rng.choice([-1, 1]) * trend + value * _unit_std(rough)) / np.sqrt(1 + value**2)
        return _cast_values(series, dtype)
    if feature == "sparsity":
        if not 0 <= value <= 1:
            raise ValueError("sparsity must be in [0, 1]")
        series = rng.uniform(-1, 1, length)
        count = round(value * length)
        if count == length:
            return _cast_values(np.zeros(length), dtype)
        series[rng.permutation(length)[:count]] = 0
        return _cast_values(series / np.sqrt(np.mean(series**2)) * scale, dtype)
    if feature == "exponent_jump":
        if not 0 <= value <= 0.5:
            raise ValueError("exponent_jump must be in [0, 0.5]")
        series = rng.choice([-1.0, 1.0], length)
        locations = rng.permutation(np.arange(rng.integers(2), length, 2))
        series[locations[:round(value * length)]] *= 2
        return _cast_values(series / np.sqrt(np.mean(series**2)) * scale, dtype)
    raise ValueError(f"unknown ablation feature: {feature}")


_DTYPES = {name: np.dtype(name) for name in ("float64", "float32", "int16", "int64", "uint16")}
_JITTER_MS = (0, 1, 5, 20)


def _validate_series(length, scale):
    if length < 2:
        raise ValueError("length must be at least 2")
    if not np.isfinite(scale) or scale <= 0:
        raise ValueError("scale must be finite and positive")


def _cast_values(values, dtype):
    """Round integer outputs to the nearest representable value, offsetting uint16."""
    target = _DTYPES.get(dtype)
    if target is None:
        raise ValueError(f"dtype must be one of {tuple(_DTYPES)}")
    if target.kind == "f":
        return values.astype(target, copy=False)
    limits = np.iinfo(target)
    rounded = np.rint(values + (32768 if dtype == "uint16" else 0))
    if dtype == "int64":
        at_upper_bound = rounded >= float(limits.max)
        result = np.where(at_upper_bound, 0, np.maximum(rounded, limits.min)).astype(target)
        result[at_upper_bound] = limits.max
        return result
    return rounded.clip(limits.min, limits.max).astype(target)


def generate_decimal_precision(beta: int | str, *, length: int = 4096, seed: int = 42,
                               scale: float = 1.0, dtype: str = "float64") -> np.ndarray:
    """Generate decimal-rounded values or random IEEE-754 mantissas with signs.

    In binary mode, the mantissas are sampled at the requested floating-point
    width. Magnitudes are in [scale/2, scale) before floating-point rounding.
    """
    _validate_series(length, scale)
    rng = np.random.default_rng(seed)
    if beta == "binary_ieee754":
        if dtype not in {"float32", "float64"}:
            raise ValueError("binary_ieee754 requires float32 or float64")
        mantissa_bits, storage = (23, np.uint32) if dtype == "float32" else (52, np.uint64)
        mantissas = rng.integers(0, 1 << mantissa_bits, size=length, dtype=storage)
        bits = mantissas | np.array(0.5, dtype=dtype).view(storage)
        values = bits.view(dtype) * np.array(scale, dtype=dtype)
        values[rng.integers(0, 2, size=length, dtype=np.int8).astype(bool)] *= -1
        return values
    if isinstance(beta, str) or not np.isfinite(beta) or not 0 <= beta <= 17 or int(beta) != beta:
        raise ValueError("decimal_precision_beta must be an integer in [0, 17] or binary_ieee754")
    places = int(beta)
    series = np.round(rng.uniform(-scale, scale, length), places)
    series[0] = 10.0**-places
    return _cast_values(series, dtype)


def generate_length_dtype(*, length: int = 4096, dtype: str = "float64", seed: int = 42,
                          scale: float = 1.0) -> np.ndarray:
    """Generate a Gaussian series with common random draws across length and dtype settings."""
    _validate_series(length, scale)
    return _cast_values(np.random.default_rng(seed).standard_normal(length) * scale, dtype)


def generate_regime_drift(strength: float = 1.0, *, n_regimes: int = 4, variance_shift: float | None = None,
                          length: int = 4096, dtype: str = "float64", seed: int = 42,
                          scale: float = 1.0) -> np.ndarray:
    """Alternate segment means by ``strength * scale`` and variances by a factor of ``1 + variance_shift``."""
    _validate_series(length, scale)
    variance_shift = strength if variance_shift is None else variance_shift
    if not np.isfinite([strength, variance_shift]).all() or min(strength, variance_shift) < 0:
        raise ValueError("strength and variance_shift must be finite and nonnegative")
    if not 1 <= n_regimes <= length:
        raise ValueError("n_regimes must be in [1, length]")
    values = np.random.default_rng(seed).standard_normal(length)
    if n_regimes > 1:
        for i, part in enumerate(np.array_split(values, n_regimes)):
            if i % 2:
                part *= np.sqrt(1 + variance_shift)
                part += strength / 2
            else:
                part -= strength / 2
    return _cast_values(values * scale, dtype)


def generate_spectral_concentration(n_sinusoids: int = 4, *, snr_db: float = 30.0, length: int = 4096,
                                    dtype: str = "float64", seed: int = 42, scale: float = 1.0) -> np.ndarray:
    """Mix equal-energy cosines at Fourier bins with white noise at the specified SNR (dB)."""
    _validate_series(length, scale)
    if int(n_sinusoids) != n_sinusoids or not 1 <= n_sinusoids <= length // 2:
        raise ValueError("n_sinusoids must be in [1, length // 2]")
    if np.isnan(snr_db):
        raise ValueError("snr_db must be a number or infinity")
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(length)
    frequencies = np.arange(1, int(n_sinusoids) + 1)
    spectrum = np.zeros(length // 2 + 1, dtype=complex)
    spectrum[frequencies] = rng.choice([-1, 1], len(frequencies)) * np.exp(1j * np.pi * frequencies / length)
    if length % 2 == 0 and n_sinusoids == length // 2:
        spectrum[-1] = np.sqrt(2)
    signal = _unit_std(np.fft.irfft(spectrum, n=length))
    weaker_power = 10.0 ** (-abs(snr_db) / 10)
    signal_power, noise_power = (1, weaker_power) if snr_db >= 0 else (weaker_power, 1)
    values = (np.sqrt(signal_power) * signal + np.sqrt(noise_power) * _unit_std(noise)) / np.sqrt(1 + weaker_power)
    return _cast_values(values * scale, dtype)


def generate_multivariate_coupling(rho: float = 0.7, *, n_cols: int = 4, scale_heterogeneity: float = 1.0,
                                   length: int = 4096, dtype: str = "float64", seed: int = 42,
                                   scale: float = 1.0) -> np.ndarray:
    """Generate an equicorrelated table with a max-to-min column scale ratio."""
    _validate_series(length, scale)
    if not 0 <= rho <= 0.99 or n_cols < 2:
        raise ValueError("rho must be in [0, 0.99] and n_cols must be at least 2")
    if not np.isfinite(scale_heterogeneity) or scale_heterogeneity < 1:
        raise ValueError("scale_heterogeneity must be finite and at least 1")
    rng = np.random.default_rng(seed)
    common = rng.standard_normal((length, 1))
    values = rng.standard_normal((length, n_cols))
    values *= np.sqrt(1 - rho)
    values += np.sqrt(rho) * common
    values *= scale * np.geomspace(1, scale_heterogeneity, n_cols)
    return _cast_values(values, dtype)


def generate_outlier_spikes(spike_density: float = 0.01, *, spike_sigma: float = 8.0, length: int = 4096,
                            dtype: str = "float64", seed: int = 42, scale: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Inject signed spikes measured in sample standard deviations and mark their locations."""
    _validate_series(length, scale)
    if not 0 <= spike_density <= 1 or not np.isfinite(spike_sigma) or spike_sigma < 0:
        raise ValueError("spike_density must be in [0, 1] and spike_sigma must be finite and nonnegative")
    rng = np.random.default_rng(seed)
    values = rng.standard_normal(length) * scale
    mask = np.zeros(length, dtype=bool)
    count = round(spike_density * length)
    if count and spike_sigma:
        locations = rng.permutation(length)[:count]
        mask[locations] = True
        values[locations] += rng.choice([-1, 1], count) * (spike_sigma * values.std(ddof=1))
    return _cast_values(values, dtype), mask


def generate_timestamp_jitter(jitter_ms: int = 0, *, cadence_ms: int = 1000, ooo_ratio: float = 0.0,
                              length: int = 4096, dtype: str = "float64", seed: int = 42,
                              scale: float = 1.0) -> tuple[np.ndarray, np.ndarray]:
    """Jitter each timestamp uniformly and swap adjacent records to induce negative time differences.

    The swap count is ``round(ooo_ratio * (length - 1))``. Each record can move
    at most one position, and values travel with their timestamps.
    """
    if jitter_ms not in _JITTER_MS or int(cadence_ms) != cadence_ms or not cadence_ms > 2 * jitter_ms:
        raise ValueError(f"jitter_ms must be one of {_JITTER_MS}, with integer cadence_ms > 2 * jitter_ms")
    if not 0 <= ooo_ratio <= 0.5:
        raise ValueError("ooo_ratio must be in [0, 0.5]")
    values = generate_length_dtype(length=length, dtype=dtype, seed=seed, scale=scale)
    rng = np.random.default_rng(np.random.SeedSequence(seed, spawn_key=(1,)))
    timestamps = np.arange(length, dtype=np.int64) * int(cadence_ms)
    timestamps += rng.integers(-int(jitter_ms), int(jitter_ms) + 1, size=length)
    count = round(ooo_ratio * (length - 1))
    if count:
        left = 2 * rng.choice(length // 2, count, replace=False)
        right = left + 1
        values[left], values[right] = values[right], values[left]
        timestamps[left], timestamps[right] = timestamps[right], timestamps[left]
    return values, timestamps


_GENERATORS = {"decimal_precision_beta": generate_decimal_precision,
               "regime_drift": generate_regime_drift,
               "spectral_concentration": generate_spectral_concentration,
               "multivariate_coupling": generate_multivariate_coupling,
               "outlier_spikes": generate_outlier_spikes,
               "timestamp_jitter": generate_timestamp_jitter}
