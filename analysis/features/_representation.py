"""Numeric precision, delta encoding and exact value repetition."""

from decimal import Decimal
from functools import lru_cache

import numpy as np

from ._complexity import _entropy


def _bit_width(words, width=64):
    remaining = words.copy()
    bits = np.zeros(words.shape, dtype=np.uint8)
    for shift in (32, 16, 8, 4, 2, 1):
        if shift < width:
            above = remaining >= (1 << shift)
            remaining >>= np.where(above, shift, 0).astype(words.dtype)
            bits += above * np.uint8(shift)
    return bits + (remaining != 0)


def _trailing_zeros(nonzero, width):
    return _bit_width(nonzero & -nonzero, width) - 1


def _decimal_places(value):
    return max(0, -Decimal(str(value)).normalize().as_tuple().exponent)


def floating_features(values, runs):
    width = values.dtype.itemsize * 8
    mantissa, exponent = {16: (10, 5), 32: (23, 8), 64: (52, 11)}[width]
    words = values.view(f"u{width // 8}")
    counts = np.bincount((words >> mantissa & ((1 << exponent) - 1)).astype(int))
    decimal_places = lru_cache(maxsize=4096)(_decimal_places)
    places = np.fromiter(map(decimal_places, values), dtype=int, count=len(values))
    maximum = int(places.max())
    native = False
    if maximum <= 15:
        scaled = values.astype(np.longdouble) * 10**maximum
        tolerance = np.minimum(0.25, np.maximum(1e-12, np.finfo(values.dtype).eps * np.abs(scaled)))
        native = bool(np.all(np.abs(scaled - np.rint(scaled)) <= tolerance))

    fraction = words & ((1 << mantissa) - 1)
    active = mantissa - _trailing_zeros(fraction[fraction != 0], width)
    result = dict(beta_mean=places.mean(), beta_max=maximum,
                  effective_mantissa_bits=active.sum() / len(values), decimal_native=native,
                  exponent_mode_ratio=counts.max() / len(values), exponent_entropy_bits=_entropy(counts),
                  xor_zero_ratio=None, xor_tz_le5_ratio=None)
    adjacent = [r[:-1] ^ r[1:] for r in (run.view(words.dtype) for run in runs) if len(r) > 1]
    xor = np.concatenate(adjacent) if adjacent else np.empty(0, dtype=words.dtype)
    nonzero = xor[xor != 0]
    if len(xor):
        result['xor_zero_ratio'] = (len(xor) - len(nonzero)) / len(xor)
    trailing = _trailing_zeros(nonzero, width)
    for name, zeros in (('leading', width - _bit_width(nonzero, width)), ('trailing', trailing)):
        p50, p95 = np.percentile(zeros, [50, 95]) if len(zeros) else (None, None)
        result.update({f'xor_{name}_zeros_mean': zeros.mean() if len(zeros) else None,
                       f'xor_{name}_zeros_p50': p50, f'xor_{name}_zeros_p95': p95})
    if len(trailing):
        result['xor_tz_le5_ratio'] = np.mean(trailing <= 5)
    return result


INTEGER_KEYS = (
    "effective_int_bitwidth", "effective_int_bitwidth_ratio", "delta_zigzag_bits_mean",
    "delta_zigzag_bits_p95", "dod_zigzag_bits_mean", "dod_zigzag_bits_p95",
    "small_delta_le1_ratio", "small_delta_le7_ratio", "small_delta_le127_ratio", "delta_sign_flip_ratio",
)
TIMESTAMP_KEYS = ("ts_dod_zero_ratio", "ts_dod_entropy_bits", "ts_jitter_std", "ts_gap_ratio")


def _integer_deltas(values, span):
    # Signed int64 covers both differences when twice the span fits.
    if span <= np.iinfo(np.int64).max // 2:
        return np.diff(values.astype(np.int64, copy=False))
    return np.diff(values.astype(object))


def _zigzag_width(deltas):
    if deltas.dtype.kind == 'O':
        return np.fromiter(((2*d if d >= 0 else -2*d - 1).bit_length() for d in deltas),
                           dtype=np.uint8, count=len(deltas))
    return _bit_width(((deltas << 1) ^ (deltas >> 63)).view(np.uint64))


def integer_features(values, runs=None):
    result = dict.fromkeys(INTEGER_KEYS)
    if not len(values):
        return result
    span = int(values.max()) - int(values.min())
    width = span.bit_length()
    result.update(effective_int_bitwidth=width,
                  effective_int_bitwidth_ratio=width / (values.dtype.itemsize * 8))
    deltas = [_integer_deltas(r, span) for r in (runs if runs is not None else (values,)) if len(r) > 1]
    if not deltas:
        return result
    delta = np.concatenate(deltas)
    for name, differences in (('delta', delta), ('dod', np.concatenate([np.diff(d) for d in deltas]))):
        if len(differences):
            bits = _zigzag_width(differences)
            result.update({f'{name}_zigzag_bits_mean': bits.mean(),
                           f'{name}_zigzag_bits_p95': np.percentile(bits, 95)})
    magnitude = abs(delta)
    for bound in (1, 7, 127):
        result[f'small_delta_le{bound}_ratio'] = np.mean(magnitude <= bound)
    pairs = sum(len(d) - 1 for d in deltas)
    if pairs:
        flips = sum(np.count_nonzero(((d[:-1] < 0) & (d[1:] > 0)) |
                                     ((d[:-1] > 0) & (d[1:] < 0))) for d in deltas)
        result['delta_sign_flip_ratio'] = flips / pairs
    return result


def timestamp_features(times):
    """Summarize timestamp differences in the stored time unit."""
    result = dict.fromkeys(TIMESTAMP_KEYS)
    times = np.asarray(times)
    if len(times) < 2 or times.dtype.kind not in 'iuf' or not np.isfinite(times).all():
        return result
    integer = times.dtype.kind in 'iu'
    dt = (_integer_deltas(times, int(times.max()) - int(times.min())) if integer
          else np.diff(times.astype(np.longdouble)))
    steps = dt.astype(np.longdouble)
    median = np.median(steps)
    result.update(ts_jitter_std=np.std(steps - median), ts_gap_ratio=np.mean(steps > 3 * median))
    if len(dt) >= 2:
        dod = np.diff(dt)
        result['ts_dod_zero_ratio'] = np.mean(dod == 0)
        if integer:
            result['ts_dod_entropy_bits'] = _entropy(np.bincount(_zigzag_width(dod)))
    return result


def repetition_features(values, runs):
    lengths = [np.diff(np.r_[0, np.flatnonzero(run[1:] != run[:-1]) + 1, len(run)])
               for run in runs]
    count = sum(map(len, lengths))
    longest = max(length.max() for length in lengths)
    zero_ratio = np.count_nonzero(values == 0) / len(values)
    _, counts = np.unique(values, return_counts=True)
    return dict(unique_ratio=len(counts) / len(values), dominant_value_ratio=counts.max() / len(values),
                repeat_ratio=1 - count / len(values), sparsity=zero_ratio,
                rle_mean_len=len(values) / count, rle_max_len=longest, zero_ratio=zero_ratio)
