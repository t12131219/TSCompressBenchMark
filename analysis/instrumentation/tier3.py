"""Summarize representative codec frames and recorded native observations."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import struct

import numpy as np

from analysis.metrics.error_structure import _pairs


def _distribution(prefix, values):
    values = np.asarray([value for value in values if value is not None])
    if not len(values):
        return dict.fromkeys(f"{prefix}_{key}" for key in ("min", "mean", "max", "q05", "q50", "q95"))
    return {f"{prefix}_{key}": float(value) for key, value in
            zip(("min", "mean", "max", "q05", "q50", "q95"),
                (values.min(), values.mean(), values.max(), *np.quantile(values, (0.05, 0.5, 0.95))))}


def compute_generic_block_metrics(x, x_hat, block_sizes, compressed_block_bytes, *, valid_mask=None):
    """Summarize block lengths (in samples), payload ratios, and finite-pair errors."""
    raw = np.asarray(x)
    hat = np.asarray(x_hat)
    if raw.ndim != 1 or raw.shape != hat.shape:
        raise ValueError("x and x_hat must be one-dimensional arrays of equal length")
    sizes, compressed = tuple(block_sizes), tuple(compressed_block_bytes)
    if (len(sizes) != len(compressed) or sum(sizes) != len(raw)
            or any(n <= 0 for n in sizes) or any(n <= 0 for n in compressed)):
        raise ValueError("positive block sizes and byte counts must describe the entire sequence")
    if raw.dtype == hat.dtype and np.array_equal(raw, hat):
        finite = np.isfinite(raw) if raw.dtype.kind == "f" else None
        if valid_mask is not None:
            mask = np.asarray(valid_mask, dtype=bool)
            if mask.shape != raw.shape:
                raise ValueError("valid_mask must contain one flag per original value")
            valid = mask if finite is None else (finite & mask)
        else:
            valid = finite
        if valid is None or valid.all():
            block_max = [0.0] * len(sizes)
            block_rmse = [0.0] * len(sizes)
        else:
            block_max, block_rmse = [], []
            start = 0
            for size in sizes:
                end = start + size
                has_valid = bool(valid[start:end].any())
                block_max.append(0.0 if has_valid else None)
                block_rmse.append(0.0 if has_valid else None)
                start = end
    else:
        x, x_hat, valid = _pairs(raw, hat, valid_mask)
        block_max, block_rmse = [], []
        start = 0
        for size in sizes:
            end = start + size
            keep = valid[start:end]
            error = x_hat[start:end][keep] - x[start:end][keep]
            block_max.append(float(np.max(np.abs(error))) if len(error) else None)
            block_rmse.append(float(np.sqrt(np.mean(error**2))) if len(error) else None)
            start = end
    return {"block_count": len(sizes), **_distribution("block_size", sizes),
            **_distribution("block_cr", [n * raw.itemsize / b for n, b in zip(sizes, compressed)]),
            **_distribution("block_max_abs_error", block_max), **_distribution("block_rmse", block_rmse)}


@dataclass(frozen=True)
class Tier3Summary:
    selection: str
    family: str
    metrics: dict[str, int | float | dict[str, int] | None]


class Tier3Exporter(ABC):
    """Analyze saved observations from a representative selection in a registry family."""

    family: str
    selections: tuple[str, ...]

    @abstractmethod
    def instrument(self, record: dict, frame: dict, payload: bytes, *, x=None, x_hat=None, valid_mask=None) -> dict:
        """Return mechanism observations for a supported frame."""


def _block_lengths(rows, width):
    return [min(width, rows - start) for start in range(0, rows, width)]


def _paired(x, x_hat, valid_mask):
    if x is not None and x_hat is not None:
        return _pairs(x, x_hat, valid_mask)
    return None


def _entropy(counts):
    counts = np.asarray(counts)
    counts = counts[counts > 0]
    if not len(counts):
        return None
    p = counts / counts.sum()
    return float(-np.sum(p * np.log2(p)))


class TransformExporter(Tier3Exporter):
    family, selections = "transform", ("53",)  # DCT

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        rows, kept = struct.unpack_from("<II", payload, 8)
        metrics = {"retained_coefficients": kept, "discarded_coefficients": rows - kept,
                   "coefficient_retention_ratio": kept / rows}
        if (pair := _paired(x, x_hat, valid_mask)) is not None:
            raw, reconstructed, valid = pair
            raw = raw[valid].astype(np.longdouble)
            reconstructed = reconstructed[valid].astype(np.longdouble)
            energy = np.dot(raw, raw)
            metrics["energy_retained_ratio"] = float(np.dot(reconstructed, reconstructed) / energy) if energy else None
        return metrics


def _xor_stats(deltas, word_bits):
    from analysis.features._representation import _bit_width, _trailing_zeros

    arr = np.asarray(deltas)
    total = len(arr)
    if not total:
        return {
            "xor_zero_ratio": None,
            "xor_leading_zeros_mean": None,
            "xor_trailing_zeros_mean": None,
            "xor_tz_le5_ratio": None,
        }
    if arr.dtype.kind != "u" or arr.dtype.itemsize * 8 != word_bits:
        arr = arr.astype(np.uint64 if word_bits == 64 else np.uint32, copy=False)
    nonzero = arr[arr != 0]
    if not len(nonzero):
        return {
            "xor_zero_ratio": 1.0,
            "xor_leading_zeros_mean": None,
            "xor_trailing_zeros_mean": None,
            "xor_tz_le5_ratio": None,
        }
    leading = word_bits - _bit_width(nonzero, word_bits)
    trailing = _trailing_zeros(nonzero, word_bits)
    return {
        "xor_zero_ratio": float((total - len(nonzero)) / total),
        "xor_leading_zeros_mean": float(leading.mean()),
        "xor_trailing_zeros_mean": float(trailing.mean()),
        "xor_tz_le5_ratio": float(np.mean(trailing <= 5)),
    }


class PredictiveExporter(Tier3Exporter):
    family, selections = "predictive", ("1", "2", "3", "4", "5", "6")  # ELF and Chimp families

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        bits = frame.get("bit_lengths")
        rows = frame["rows"]
        width = frame.get("block_values") or frame.get("chunk_values") or max(rows, 1)
        metrics = {}
        if bits:
            metrics.update(encoded_bits=sum(bits), encoded_bits_per_value=sum(bits) / rows if rows else None)
        chunks = [(b + 7) // 8 for b in bits] if bits else frame.get("chunk_sizes")
        if chunks and (bits or frame.get("chunk_values")):
            if x is not None and x_hat is not None:
                metrics.update(compute_generic_block_metrics(x, x_hat, _block_lengths(rows, width), chunks,
                                                            valid_mask=valid_mask))
        if record.get("recovery_exact") is False:
            if (pair := _paired(x, x_hat, valid_mask)) is not None:
                raw, reconstructed, valid = pair
                metrics["residual_std"] = float(np.std(reconstructed[valid] - raw[valid])) if valid.any() else None
        elif x is not None and frame.get("block_values"):
            raw = np.asarray(x)
            if raw.dtype.kind == "f" and raw.itemsize in (4, 8):
                words = raw.view(np.dtype(f"u{raw.itemsize}").newbyteorder(raw.dtype.byteorder))
                # Compare successive input words within each block. ELF may erase
                # mantissa bits before performing the XOR used by its actual encoder.
                indices = np.arange(1, len(words))
                indices = indices[indices % width != 0]
                if valid_mask is not None:
                    valid = np.asarray(valid_mask, dtype=bool)
                    indices = indices[valid[indices] & valid[indices - 1]]
                indices = indices[np.isfinite(raw[indices]) & np.isfinite(raw[indices - 1])]
                metrics.update(_xor_stats(words[indices] ^ words[indices - 1], raw.itemsize * 8))
        return metrics


class NumericCodingExporter(Tier3Exporter):
    family, selections = "numeric-coding", ("9", "10")  # ALP / ALP-RD

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        options = record.get("codec_options", {})
        counts = options.get("encode_counts", {})
        metrics = {**counts, **{k: options[k] for k in
                   ("scalar_vectors", "falp_scalar_vectors", "falp_avx2_vectors", "falp_avx512bw_vectors", "rd_vectors")
                   if options.get(k) is not None}}
        for key in ("raw_fallback_count", "alp_scheme_counts"):
            for source in (frame, record, options, counts):
                if source.get(key) is not None:
                    metrics[key] = source[key]
                    break
        if "alp_scheme_counts" not in metrics and {"alp_groups", "rd_groups"} <= counts.keys():
            metrics["alp_scheme_counts"] = {"alp": counts["alp_groups"], "alp_rd": counts["rd_groups"]}
        return metrics


class PiecewiseExporter(Tier3Exporter):
    family, selections = "piecewise", ("63", "64")  # Greedy and Optimal PLR

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        options = record.get("codec_options", {})
        segments = frame.get("segment_count", frame.get("segments", record.get("segment_count", options.get("segments"))))
        rows = frame["rows"]
        metrics = {"segment_count": segments, "segments_per_value": segments / rows if segments and rows else None,
                   "mean_segment_length": rows / segments if segments else None,
                   "effective_gamma": options.get("effective_gamma")}
        if (pair := _paired(x, x_hat, valid_mask)) is not None:
            raw, reconstructed, valid = pair
            errors = (reconstructed[valid].astype(np.longdouble) - raw[valid])
            metrics["segment_residual_rmse"] = float(np.sqrt(np.mean(errors**2))) if len(errors) else None
        return metrics


class SymbolDictionaryExporter(Tier3Exporter):
    family, selections = "symbol-dictionary", ("41", "42", "43")  # ABBA family

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        metadata = {**record.get("codec_options", {}), **record, **frame}
        count, alphabet = metadata.get("symbol_count"), metadata.get("alphabet_size")
        labels = metadata.get("symbol_ids", metadata.get("symbols"))
        counts = metadata.get("symbol_counts")
        codebook = metadata.get("codebook")
        width = metadata.get("symbol_code_bits")
        entropy = metadata.get("symbol_entropy", metadata.get("symbol_entropy_bits"))
        if payload[:4] in (b"ABF1", b"ABF2", b"QAF1"):
            count, alphabet = struct.unpack_from("<II", payload, 12)
            width = payload[5]
            if count and width:
                packed_bytes = (count * width + 7) // 8
                bits = np.unpackbits(np.frombuffer(payload[-packed_bytes:], dtype=np.uint8), bitorder="little")
                labels = bits[:count * width].reshape(count, width) @ (1 << np.arange(width))
            elif count:
                entropy = 0.0
        elif payload[:4] == b"QSB1":  # Compressed IDs follow the embedded QAF1 codebook.
            count, alphabet = struct.unpack_from("<II", payload, 9 + 12)
        if labels is not None:
            observed, frequencies = np.unique(labels, return_counts=True)
            count = len(labels) if count is None else count
            alphabet = len(observed) if alphabet is None and codebook is None else alphabet
            entropy = _entropy(frequencies)
        elif counts is not None:
            frequencies = list(counts.values()) if isinstance(counts, dict) else counts
            count = int(sum(frequencies)) if count is None else count
            alphabet = len(frequencies) if alphabet is None and codebook is None else alphabet
            entropy = _entropy(frequencies)
        if alphabet is None and codebook is not None:
            alphabet = len(codebook)
        if count is None and alphabet is None and entropy is None:
            return {}
        # Total payload bits per emitted symbol, including the codebook.
        return {"symbol_count": count, "alphabet_size": alphabet, "symbol_code_bits": width,
                "symbol_entropy_bits": entropy, "symbol_entropy": entropy,
                "compression_per_symbol": 8 * record.get("payload_bytes", len(payload)) / count if count else None}


def _lag_one(values, valid):
    adjacent = valid[:-1] & valid[1:]
    if not adjacent.any():
        return None
    centered = values.astype(np.longdouble)
    centered = centered - centered[valid].mean()
    energy = np.dot(centered[valid], centered[valid])
    return float(np.dot(centered[:-1][adjacent], centered[1:][adjacent]) / energy) if energy else 0.0


class PointSelectionExporter(Tier3Exporter):
    family, selections = "point-selection", ("44", "45", "46", "47", "48", "49", "50")  # CAMEO, VW, PIP, TP

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        rows, kept = struct.unpack_from("<II", payload, 8)
        metrics = {"retained_points": kept, "point_retention_ratio": kept / rows, "retention_ratio": kept / rows}
        if (pair := _paired(x, x_hat, valid_mask)) is not None:
            raw, reconstructed, valid = pair
            before, after = _lag_one(raw, valid), _lag_one(reconstructed, valid)
            # Score from 0 (opposite extremes) to 1 (equal lag-one ACF).
            metrics["acf_preservation"] = 1 - abs(before - after) / 2 if before is not None and after is not None else None
        return metrics


def _entropy_blocks(frame, payload):
    # FEC1 has a 24-byte header and a 13-byte header before each coded block.
    # ETB1 runs store the dictionary first, then 9-byte headers with the same size fields.
    if payload.startswith(b"FEC1"):
        offset, entry_size = 24, 13
    elif frame.get("native_format") == "ETB1":
        offset, entry_size = frame["dictionary_bytes"], 9
    else:
        return [], []
    raw_sizes, coded_sizes = [], []
    while offset < len(payload):
        _, raw, coded = struct.unpack_from("<BII", payload, offset)
        raw_sizes.append(raw)
        coded_sizes.append(coded)
        offset += entry_size + coded
    return raw_sizes, coded_sizes


class ByteGeneralExporter(Tier3Exporter):
    family, selections = "byte-general", ("28", "29", "30", "35")  # FSE, Huffman and LZ4

    def instrument(self, record, frame, payload, *, x=None, x_hat=None, valid_mask=None):
        metrics = {}
        if frame.get("entropy_framed"):
            raw_sizes, chunks = _entropy_blocks(frame, payload)
        else:
            chunks = frame.get("chunk_sizes") if not frame.get("native_format") else None
            raw_sizes = _block_lengths(record["value_bytes"], frame["block_bytes"]) if chunks else []
        if chunks:
            if (x is not None and x_hat is not None and len(frame["columns"]) == 1
                    and sum(raw_sizes) == x.nbytes and all(n % x.itemsize == 0 for n in raw_sizes)):
                metrics.update(compute_generic_block_metrics(x, x_hat, [n // x.itemsize for n in raw_sizes], chunks,
                                                            valid_mask=valid_mask))
            else:
                metrics.update(block_count=len(chunks), **_distribution(
                    "block_cr", [n / b for n, b in zip(raw_sizes, chunks, strict=True)]))
        input_bytes = record.get("value_bytes")
        if x is not None and len(x) and len(frame.get("columns", ("value",))) == 1:
            raw = np.asarray(x)
            raw = np.ascontiguousarray(raw, dtype=raw.dtype.newbyteorder("<")).view(np.uint8)
            metrics["input_shannon_entropy"] = _entropy(np.bincount(raw, minlength=256))
            input_bytes = raw.nbytes
        if input_bytes:
            coded = 8 * record.get("payload_bytes", len(payload)) / input_bytes
            metrics["coded_bits_per_byte"] = coded
            if "input_shannon_entropy" in metrics:
                metrics["entropy_gap_bits"] = coded - metrics["input_shannon_entropy"]
        return metrics


REPRESENTATIVE_EXPORTERS = {exporter.family: exporter for exporter in (
    TransformExporter(), PredictiveExporter(), NumericCodingExporter(), PiecewiseExporter(),
    SymbolDictionaryExporter(), PointSelectionExporter(), ByteGeneralExporter(),
)}
