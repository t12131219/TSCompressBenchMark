"""Compare raw and byte-shuffled inputs for byte-oriented codecs."""
from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

from tscb.bench.discover import discover
from tscb.runner import execute

ROOT = Path(__file__).resolve().parents[2]
_ALLOWED = {"float64", "float32", "float16", "int16", "uint16", "int32", "uint32", "int64", "uint64"}


def byte_shuffle(raw: bytes, itemsize: int) -> bytes:
    if itemsize < 1 or len(raw) % itemsize:
        raise ValueError("raw length must be divisible by itemsize")
    return np.frombuffer(raw, dtype=np.uint8).reshape(-1, itemsize).T.tobytes()


def byte_unshuffle(shuffled: bytes, itemsize: int) -> bytes:
    if itemsize < 1 or len(shuffled) % itemsize:
        raise ValueError("shuffled length must be divisible by itemsize")
    return np.frombuffer(shuffled, dtype=np.uint8).reshape(itemsize, -1).T.tobytes()


def shannon_byte_entropy(raw: bytes) -> float:
    if not raw:
        return 0.0
    counts = np.bincount(np.frombuffer(raw, dtype=np.uint8), minlength=256)
    p = counts[counts > 0] / len(raw)
    return float(-np.sum(p * np.log2(p)))


def conditional_byte_entropy(raw: bytes) -> float:
    """Order-1 conditional byte entropy H(B_t | B_{t-1}) in bits/byte."""
    data = np.frombuffer(raw, dtype=np.uint8)
    if data.size < 2:
        return 0.0
    prev = data[:-1].astype(np.int32)
    nxt = data[1:].astype(np.int32)
    pair_counts = np.bincount(prev * 256 + nxt, minlength=65536).reshape(256, 256)
    row_sums = pair_counts.sum(axis=1)
    total = float(data.size - 1)
    h = 0.0
    for row_sum, row in zip(row_sums, pair_counts):
        if row_sum == 0:
            continue
        p = row[row > 0] / row_sum
        h += (row_sum / total) * float(-np.sum(p * np.log2(p)))
    return float(h)


def plane_entropy_mean(raw: bytes, itemsize: int) -> float:
    if not raw or itemsize < 1:
        return 0.0
    planes = np.frombuffer(raw, dtype=np.uint8).reshape(-1, itemsize)
    return float(np.mean([shannon_byte_entropy(planes[:, idx].tobytes()) for idx in range(itemsize)]))


def _load(item, max_rows):
    if item.layout in {"tv", "structured_tv"} or item.dtype not in _ALLOWED:
        return None
    path = item.path
    if path.suffix.lower() == ".npy":
        array = np.load(path, allow_pickle=False)
        if array.dtype.names:
            return None
        array = np.asarray(array)
        if array.ndim == 0: array = array.reshape(1)
        rows = min(array.shape[0], max_rows)
        array = array[:rows]
        if array.ndim > 1:
            array = array.reshape(rows, -1)
        dtype = np.dtype(array.dtype).newbyteorder("<")
        return np.ascontiguousarray(array, dtype=dtype), rows, array.shape[1] if array.ndim > 1 else 1
    try:
        array = np.loadtxt(path, delimiter="," if path.suffix.lower() == ".csv" else None)
    except (ValueError, OSError):
        try: array = np.genfromtxt(path, delimiter="," if path.suffix.lower() == ".csv" else None, names=False)
        except (ValueError, OSError): return None
    array = np.asarray(array)
    if array.dtype.kind not in "iuf": return None
    if array.ndim == 0: array = array.reshape(1)
    rows = min(array.shape[0], max_rows); array = array[:rows]
    if array.ndim > 1: array = array.reshape(rows, -1)
    dtype = np.dtype(array.dtype).newbyteorder("<")
    return np.ascontiguousarray(array, dtype=dtype), rows, array.shape[1] if array.ndim > 1 else 1


def _median_ns(fn, warmup, repetitions):
    for _ in range(warmup): fn()
    values = []
    for _ in range(repetitions):
        start = time.perf_counter_ns(); fn(); values.append(time.perf_counter_ns() - start)
    return int(np.median(values))


def _run_codec(selection, bin_path, run_dir, repetitions, warmup):
    cfg = {"selection": str(selection), "input": {"source": {"format": "bytes", "path": str(bin_path)}},
           "repetitions": repetitions, "execution": {"native_threads": 1, "warmup": warmup}}
    cfg_path = run_dir.parent / (run_dir.name + ".json")
    cfg_path.write_text(json.dumps(cfg) + "\n", encoding="utf-8")
    execute.run(ROOT, cfg_path, run_dir)
    return json.loads((run_dir / "records.json").read_text(encoding="utf-8"))


def run_byte_shuffle_compare(datasets, output_dir, *, selections=("35", "40"), max_rows=262144, repetitions=5, warmup=2, pin_core=0) -> list[dict]:
    if max_rows < 1 or repetitions < 1 or warmup < 0: raise ValueError("invalid execution parameters")
    original_affinity = None
    if pin_core is not None and hasattr(os, "sched_setaffinity"):
        try:
            original_affinity = os.sched_getaffinity(0); os.sched_setaffinity(0, {pin_core})
        except OSError: original_affinity = None
    rows = []
    try:
        for item in discover(datasets):
            loaded = _load(item, max_rows)
            if loaded is None: continue
            array, count, columns = loaded
            raw = array.tobytes(); itemsize = array.dtype.itemsize
            shuffled = byte_shuffle(raw, itemsize)
            if byte_unshuffle(shuffled, itemsize) != raw: raise AssertionError("byte shuffle round-trip failed")
            shuffle_ns = _median_ns(lambda: byte_shuffle(raw, itemsize), warmup, repetitions)
            unshuffle_ns = _median_ns(lambda: byte_unshuffle(shuffled, itemsize), warmup, repetitions)
            raw_entropy = shannon_byte_entropy(raw); shuffled_entropy = shannon_byte_entropy(shuffled)
            cond_raw = conditional_byte_entropy(raw); cond_shuffle = conditional_byte_entropy(shuffled)
            plane_h = plane_entropy_mean(raw, itemsize)
            with tempfile.TemporaryDirectory(prefix="byte-shuffle-") as temp:
                temp = Path(temp); raw_path = temp / "raw.bin"; shuffled_path = temp / "shuffled.bin"
                raw_path.write_bytes(raw); shuffled_path.write_bytes(shuffled)
                for selection in selections:
                    rec_raw = _run_codec(selection, raw_path, temp / f"{selection}-raw", repetitions, warmup)
                    rec_shuffle = _run_codec(selection, shuffled_path, temp / f"{selection}-shuffle", repetitions, warmup)
                    payload_raw = rec_raw.get("payload_bytes"); payload_shuffle = rec_shuffle.get("payload_bytes")
                    cr_raw = len(raw) / payload_raw if payload_raw else None; cr_shuffle = len(raw) / payload_shuffle if payload_shuffle else None
                    enc_raw, enc_shuffle = rec_raw.get("encode_ns_median"), rec_shuffle.get("encode_ns_median")
                    dec_raw, dec_shuffle = rec_raw.get("decode_ns_median"), rec_shuffle.get("decode_ns_median")
                    mbps = lambda ns: len(raw) / 1e6 / (ns / 1e9) if ns else None
                    rows.append({"dataset_id": item.dataset_id or item.path.stem, "path": str(item.path), "dtype": str(array.dtype), "itemsize": itemsize,
                        "rows": count, "columns": columns, "input_bytes": len(raw), "selection": str(selection), "codec": rec_raw.get("codec", str(selection)),
                        "entropy_raw_bpb": raw_entropy, "entropy_shuffle_bpb": shuffled_entropy, "delta_entropy_bpb": shuffled_entropy - raw_entropy,
                        "cond_entropy_raw_bpb": cond_raw, "cond_entropy_shuffle_bpb": cond_shuffle, "delta_cond_entropy_bpb": cond_shuffle - cond_raw,
                        "plane_entropy_mean_bpb": plane_h,
                        "shuffle_ns_median": shuffle_ns, "unshuffle_ns_median": unshuffle_ns, "shuffle_mbps": mbps(shuffle_ns), "unshuffle_mbps": mbps(unshuffle_ns),
                        "payload_bytes_raw": payload_raw, "payload_bytes_shuffle": payload_shuffle, "cr_raw": cr_raw, "cr_shuffle": cr_shuffle,
                        "cr_gain_ratio": cr_shuffle / cr_raw if cr_raw else None, "cr_gain_pct": (cr_shuffle / cr_raw - 1) * 100 if cr_raw else None,
                        "encode_mbps_raw": mbps(enc_raw), "encode_mbps_shuffle": mbps(enc_shuffle), "decode_mbps_raw": mbps(dec_raw), "decode_mbps_shuffle": mbps(dec_shuffle),
                        "e2e_shuffle_encode_mbps": mbps(enc_shuffle + shuffle_ns) if enc_shuffle is not None else None,
                        "e2e_shuffle_decode_mbps": mbps(dec_shuffle + unshuffle_ns) if dec_shuffle is not None else None,
                        "recovery_exact_raw": bool(rec_raw.get("recovery_exact", True)), "recovery_exact_shuffle": bool(rec_shuffle.get("recovery_exact", True))})
    finally:
        if original_affinity is not None:
            try: os.sched_setaffinity(0, original_affinity)
            except OSError: pass
    output_dir = Path(output_dir); output_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(output_dir / "byte_shuffle_compare.csv", index=False)
    (output_dir / "byte_shuffle_summary.json").write_text(json.dumps({"total_rows": len(rows), "datasets": len({r['dataset_id'] for r in rows}), "selections": [str(s) for s in selections]}, indent=2) + "\n", encoding="utf-8")
    return rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(); parser.add_argument("--datasets", required=True, nargs="+", type=Path); parser.add_argument("--selections", nargs="+", default=["35", "40"]); parser.add_argument("--max-rows", type=int, default=262144); parser.add_argument("--repetitions", type=int, default=5); parser.add_argument("--warmup", type=int, default=2); parser.add_argument("--pin-core", type=int, default=0); parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv); run_byte_shuffle_compare(args.datasets, args.output_dir, selections=args.selections, max_rows=args.max_rows, repetitions=args.repetitions, warmup=args.warmup, pin_core=args.pin_core); return 0

if __name__ == "__main__": raise SystemExit(main())
