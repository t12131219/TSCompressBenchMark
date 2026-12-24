"""Histogram, byte, pattern and template entropy estimates."""

import zlib

import numpy as np
from scipy.spatial import cKDTree
from scipy.special import xlogy

try:
    from lz4.block import compress as _lz4_compress
except ImportError:
    _lz4_compress = None


def histogram_edges(values, bins=16):
    lo, hi = values.min(), values.max()
    return np.linspace(lo, hi, bins + 1)[1:-1] if hi > lo else np.empty(0)


def quantile_symbols(values, bins):
    """Use empirical midranks so equal values always share a bin."""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    ranks = 2 * counts.cumsum() - counts
    return (bins * ranks // (2 * len(values)))[inverse]


def _entropy(counts):
    p = counts / counts.sum()
    return -np.sum(xlogy(p, p)) / np.log(2)


def byte_features(values, *, compress=True):
    result = dict(byte_shannon_entropy=None, byte_shuffle_entropy=None)
    if compress:
        result['byte_lz_ratio'] = None
    if len(values):
        width = values.dtype.itemsize
        n = 65536 // width
        if len(values) > n:
            start = (len(values) - n) // 2
            values = values[start:start + n]
        data = np.ascontiguousarray(values, dtype=values.dtype.newbyteorder('<')).view(np.uint8)
        result.update(byte_shannon_entropy=_entropy(np.bincount(data)),
                      byte_shuffle_entropy=np.mean([_entropy(np.bincount(data[i::width])) for i in range(width)]))
        if compress:
            raw = data.tobytes()
            encoded = _lz4_compress(raw) if _lz4_compress is not None else zlib.compress(raw, level=1)
            result['byte_lz_ratio'] = len(encoded) / len(raw)
    return result


def template_entropy(x):
    if len(x) < 4:
        return dict(apen=None, sampen=None)
    # Bound the number of comparisons, retaining contiguous templates throughout the window.
    extended = np.lib.stride_tricks.sliding_window_view(x, 3)
    if len(extended) > 1024:
        starts = np.random.default_rng(42).choice(len(extended), 1024, replace=False)
        extended = extended[starts]
    base = np.vstack((extended[:, :2], x[-2:]))
    radius = 0.2 * x.std()

    def count(windows):
        tree = cKDTree(windows)
        return tree.query_ball_point(windows, radius, p=np.inf, return_length=True)

    a, b = count(base), count(extended)
    apen = np.mean(np.log2(a / len(a))) - np.mean(np.log2(b / len(b)))
    pair_a = (count(base[:-1]) - 1).sum()
    pair_b = (b - 1).sum()
    return dict(apen=apen, sampen=-np.log2(pair_b / pair_a) if pair_b else None)


def _lz78(symbols):
    """Return the LZ78 phrase count and the longest previously parsed prefix."""
    phrases = {}
    prefix = depth = longest = 0
    for symbol in symbols.tolist():
        key = (prefix, symbol)
        match = phrases.get(key)
        if match is not None:
            prefix = match
            depth += 1
            longest = max(longest, depth)
        else:
            phrases[key] = len(phrases) + 1
            prefix = depth = 0
    return len(phrases) + bool(prefix), longest


def _compare(a, b):
    return (a > b).astype(np.int8) - (a < b).astype(np.int8) + 1


def complexity_features(raw, runs, diffs, diff2s):
    symbols = quantile_symbols(raw, 32)
    entropy = _entropy(np.bincount(symbols))
    lz_symbols = symbols // 4
    differences = np.concatenate(diffs) if diffs else np.empty(0)
    second = np.concatenate(diff2s) if diff2s else np.empty(0)
    triplets = sum(len(d) - 1 for d in diffs)
    changes = sum(np.count_nonzero(np.sign(d[:-1]) != np.sign(d[1:])) for d in diffs)
    pattern_counts = np.zeros(27, dtype=int)
    phrase_counts = samples = longest = start = 0
    has_ties = False
    for r in runs:
        stop = start + len(r)
        if len(r) >= 3:
            a, b, c = r[:-2], r[1:-1], r[2:]
            ab, ac, bc = _compare(a, b), _compare(a, c), _compare(b, c)
            has_ties |= bool(np.any((ab == 1) | (ac == 1) | (bc == 1)))
            pattern_counts += np.bincount(9 * ab + 3 * ac + bc, minlength=27)
        if len(r) >= 2:
            phrases, repeated = _lz78(lz_symbols[start:stop])
            phrase_counts += phrases * np.log(len(r)) / np.log(8)
            longest = max(longest, repeated)
            samples += len(r)
        start = stop
    return dict(shannon_entropy=entropy, value_quantile_entropy_bits=entropy,
                perm_entropy=_entropy(pattern_counts) / np.log2(13 if has_ties else 6) if triplets else None,
                lz_complexity=phrase_counts / samples if samples else None, longest_repeat_proxy=longest,
                diff_mean=differences.mean() if len(differences) else None,
                diff_std=differences.std() if len(differences) else None,
                diff2_std=second.std() if len(second) else None,
                sign_changes_ratio=changes / triplets if triplets else None)
