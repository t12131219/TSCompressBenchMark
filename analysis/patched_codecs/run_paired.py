#!/usr/bin/env python3
"""Compare local codec payloads, round-trip errors, and execution times."""

import argparse
import csv
import ctypes as C
from dataclasses import dataclass
from functools import lru_cache
from fractions import Fraction
import json
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

import numpy as np

if __package__:
    from .build_all import FAMILIES, build_all, library
else:
    from build_all import FAMILIES, build_all, library


CODECS = {
    "optimal-plr": ("plr", 1),
    "neats": ("neats", 1),
    "leats": ("neats", 2),
    "mixpiece": ("mixsim", 0),
    "simpiece": ("mixsim", 1),
    "pmcmr": ("timeseries", 1),
    "swing": ("timeseries", 6),
    "camel": ("camel", 0),
}
FIELDS = (
    "codec", "variant", "dataset", "input_bytes", "payload_bytes", "cr", "max_abs_error",
    "eps_requested", "bound_met", "exact", "encode_ns", "decode_ns", "cr_delta_pct",
    "encode_speed_ratio", "decode_speed_ratio", "status",
)
BLOCK_SIZE = 1024
PTR, SIZE, INT, F64 = C.c_void_p, C.c_size_t, C.c_int, C.c_double
OUT, COUNT = C.POINTER(PTR), C.POINTER(SIZE)


class Segment(C.Structure):
    _fields_ = [(field, F64) for field in ("start", "stop", "slope", "intercept")]


class Configuration(C.Structure):
    _fields_ = [(field, INT) for field in ("algorithm", "max_bpc", "coefficient_bits", "model_cost_only")]


@dataclass(frozen=True)
class Case:
    dataset: str
    values: np.ndarray
    eps: float
    codecs: tuple[str, ...]


def fixtures():
    t = np.arange(2048, dtype=np.int64)
    return (
        Case("plr_offset", 1e9 + np.random.default_rng(0).normal(size=t.size).cumsum(),
             0.1, ("optimal-plr",)),
        Case("int64_above_2p53", (2**54 + 1) + 3*t + t % 5, 0, ("neats", "leats")),
        Case("mixsim_offset", 1e8 + 1 + (t % 29)*0.5, 0.13, ("mixpiece", "simpiece")),
        Case("float64_tight", 1e6 + 0.002 + (t % 32)*0.0001, 0.0002, ("pmcmr", "swing")),
        Case("camel_precision", np.tile([12.375, 12.34567, -12.12345, 0.007], 128), 0, ("camel",)),
        Case("camel_carry", np.tile([4.25, 4.9999, -4.9999, 4.5], 128), 0, ("camel",)),
        Case("camel_in_domain", np.tile([4.125, -4.375, 0.007, 9.0], 128), 0, ("camel",)),
    )


@lru_cache(maxsize=None)
def native(family, variant):
    lib = C.CDLL(str(library(family, variant)))

    def bind(name, args, result=INT):
        func = getattr(lib, name)
        func.argtypes = args
        func.restype = result
    if family == "plr":
        bind("plr_c_fit", [PTR, SIZE, F64, INT, PTR, SIZE, COUNT])
        bind("plr_pack", [SIZE, PTR, SIZE, PTR, SIZE, COUNT])
        bind("plr_decode", [PTR, SIZE, PTR, SIZE, SIZE, COUNT])
    elif family == "mixsim":
        bind("ms_bound", [SIZE], SIZE)
        bind("ms_c_encode", [PTR, SIZE, INT, F64, PTR, SIZE, COUNT])
        bind("ms_c_decode", [PTR, SIZE, INT, PTR, SIZE, COUNT])
    elif family == "timeseries":
        bind("ts_bound", [SIZE], SIZE)
        bind("ts_c_encode", [INT, PTR, SIZE, F64, PTR, SIZE, COUNT])
        bind("ts_c_decode", [PTR, SIZE, PTR, SIZE, SIZE, COUNT])
    elif family == "neats":
        bind("nts_compress_integers", [PTR, SIZE, C.POINTER(Configuration), OUT, COUNT])
        bind("nts_load", [PTR, SIZE, SIZE, OUT])
        bind("nts_loaded_decode_integers", [PTR, INT, OUT, COUNT])
        bind("nts_loaded_destroy", [PTR], None)
        bind("nts_free", [PTR], None)
    else:
        bind("camel_encode_f64", [PTR, SIZE, SIZE, OUT, COUNT])
        bind("camel_decode_f64", [PTR, SIZE, SIZE, SIZE, OUT])
        bind("camel_free", [PTR], None)
    return lib


def prepare(codec, values):
    if values.dtype.kind not in "ifu" or values.itemsize > 8 or not np.isfinite(values).all():
        raise ValueError("finite numeric input required")
    if CODECS[codec][0] != "neats":
        converted = np.ascontiguousarray(values, dtype=np.float64)
        if values.dtype.kind in "iu" and np.any(converted.astype(np.longdouble) != values):
            raise ValueError("integers must be representable as binary64")
        return converted
    low, high = int(values.min()), int(values.max())
    if low < -(1 << 63) or high >= 1 << 63:
        raise ValueError("int64 input required")
    if values.dtype.kind == "f" and np.any(values != np.trunc(values)):
        raise ValueError("integral input required")
    return np.ascontiguousarray(values, dtype=np.int64)


def encode(codec, variant, values, eps):
    """Return (native status, payload, elapsed ns)."""
    family, alg = CODECS[codec]
    lib = native(family, variant)
    n, src, size = values.size, values.ctypes.data, SIZE()
    if family in ("neats", "camel"):
        dst = PTR()
        if family == "neats":
            cfg = Configuration(alg, 32, 64, 0)
            begin = perf_counter_ns()
            status = lib.nts_compress_integers(src, n, C.byref(cfg), C.byref(dst), C.byref(size))
            elapsed = perf_counter_ns() - begin
            free = lib.nts_free
        else:
            begin = perf_counter_ns()
            status = lib.camel_encode_f64(src, n, BLOCK_SIZE, C.byref(dst), C.byref(size))
            elapsed = perf_counter_ns() - begin
            free = lib.camel_free
        try:
            return status, C.string_at(dst, size.value) if not status else None, elapsed
        finally:
            free(dst)
    cap = {"plr": lambda n: 8 + 24*n, "mixsim": lambda n: lib.ms_bound(n),
           "timeseries": lambda n: lib.ts_bound(n)}[family](n)
    dst = C.create_string_buffer(cap)
    if family == "plr":
        segments, count = (Segment*n)(), SIZE()
        begin = perf_counter_ns()
        status = lib.plr_c_fit(src, n, eps, alg, segments, n, C.byref(count))
        if not status:
            status = lib.plr_pack(n, segments, count.value, dst, cap, C.byref(size))
    elif family == "mixsim":
        begin = perf_counter_ns()
        status = lib.ms_c_encode(src, n, alg, eps, dst, cap, C.byref(size))
    else:
        begin = perf_counter_ns()
        status = lib.ts_c_encode(alg, src, n, eps, dst, cap, C.byref(size))
    elapsed = perf_counter_ns() - begin
    return status, C.string_at(dst, size.value) if not status else None, elapsed


def decode(codec, variant, payload, n):
    """Return (native status, restored column, elapsed ns)."""
    family, alg = CODECS[codec]
    lib = native(family, variant)
    size, count = len(payload), SIZE()
    if family in ("neats", "camel"):
        dst = PTR()
        if family == "neats":
            handle = PTR()
            begin = perf_counter_ns()
            status = lib.nts_load(payload, size, n, C.byref(handle))
            if not status:
                status = lib.nts_loaded_decode_integers(handle, 0, C.byref(dst), C.byref(count))
                lib.nts_loaded_destroy(handle)
            elapsed = perf_counter_ns() - begin
            dtype, free = np.int64, lib.nts_free
        else:
            begin = perf_counter_ns()
            status = lib.camel_decode_f64(payload, size, n, BLOCK_SIZE, C.byref(dst))
            elapsed = perf_counter_ns() - begin
            count.value, dtype, free = n, np.float64, lib.camel_free
        try:
            values = np.frombuffer(C.string_at(dst, 8*count.value), dtype=dtype) if not status else None
        finally:
            free(dst)
        return status, values, elapsed
    values = np.empty(n, dtype=np.float64)
    fun = {"plr": "plr_decode", "mixsim": "ms_c_decode", "timeseries": "ts_c_decode"}[family]
    args = (alg, values.ctypes.data, n) if family == "mixsim" else (values.ctypes.data, n, n)
    begin = perf_counter_ns()
    status = getattr(lib, fun)(payload, size, *args, C.byref(count))
    elapsed = perf_counter_ns() - begin
    return status, values[:count.value] if not status else None, elapsed


def error_metrics(values, restored, eps, exact):
    if values.dtype == np.dtype(np.int64):
        error = 0 if exact else max(abs(int(a) - int(b)) for a, b in zip(values, restored))
        return error, error <= eps
    errors = np.abs(values.astype(np.longdouble) - restored)
    error = errors.max()
    if eps and error == eps:
        # Check comparisons for which conversion to long double can round to eps.
        limit = Fraction(eps)
        for x, y in zip(values[errors == eps], restored[errors == eps]):
            if abs(Fraction(float(x)) - Fraction(float(y))) > limit:
                return float(error), False
    return float(error), bool(error <= eps)


def measure(codec, variant, case, repeats):
    family, _ = CODECS[codec]
    eps = 0 if family in ("neats", "camel") else case.eps
    row = dict.fromkeys(FIELDS)
    release = codec
    if variant != "orig":
        release += "-" + variant.replace("_", "-")
    row.update(codec=release, variant=variant, dataset=case.dataset, eps_requested=eps)
    try:
        values = prepare(codec, case.values)
    except ValueError:
        row["status"] = "input_domain"
        return row
    row["input_bytes"] = int(values.nbytes)
    timings = [[], []]
    for _ in range(repeats):
        status, payload, enc = encode(codec, variant, values, eps)
        timings[0].append(enc)
        if status:
            row["status"] = (
                "rejected_decimal" if codec == "camel" and variant == "safe_reject" and status == 6
                else f"encode_error:{status}"
            )
            break
        row.update(payload_bytes=len(payload), cr=values.nbytes/len(payload))
        status, restored, dec = decode(codec, variant, payload, values.size)
        timings[1].append(dec)
        if status or restored.size != values.size or not np.isfinite(restored).all():
            row["status"] = f"decode_error:{status}" if status else "invalid_output"
            break
    else:
        exact = bool(np.array_equal(values.view(np.uint64), restored.view(np.uint64)))
        error, bound_met = error_metrics(values, restored, eps, exact)
        row.update(exact=exact, max_abs_error=error, bound_met=bound_met, status="ok")
        if family in ("neats", "camel") and not exact:
            row["status"] = "not_exact"
        elif not row["bound_met"]:
            row["status"] = "bound_violation"
    for field, samples in zip(("encode_ns", "decode_ns"), timings):
        if samples:
            row[field] = int(median(samples))
    return row


def paired(cases, repeats):
    rows = []
    for case in cases:
        for codec in case.codecs:
            orig = measure(codec, "orig", case, repeats)
            rows.append(orig)
            for variant in FAMILIES[CODECS[codec][0]]:
                row = measure(codec, variant, case, repeats)
                if row["cr"] and orig["cr"]:
                    row["cr_delta_pct"] = 100*(orig["payload_bytes"]/row["payload_bytes"] - 1)
                for phase in ("encode", "decode"):
                    before, after = orig[phase + "_ns"], row[phase + "_ns"]
                    if before and after and row["payload_bytes"] is not None:
                        row[phase + "_speed_ratio"] = before/after
                rows.append(row)
    return rows


def dataset_cases(parser, args):
    root = args.dataset_dir
    if args.files is not None:
        paths = args.files
    elif root is not None:
        if not root.is_dir():
            parser.error(f"not a dataset directory: {root}")
        paths = [root / name for name in args.datasets] if args.datasets else sorted(root.rglob("*.npy"))
        if not paths:
            parser.error(f"no .npy files in {root}")
    else:
        return ()
    cases = []
    for path in paths:
        path = path if path.suffix.lower() == ".npy" else path.with_suffix(".npy")
        try:
            values = np.load(path, allow_pickle=False)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        if values.ndim == 2 and values.shape[1] == 1:
            values = values[:, 0]
        if values.ndim != 1 or not values.size or values.dtype.kind not in "iuf":
            parser.error(f"expected one nonempty numeric column: {path}")
        cases.append(Case(str(path.relative_to(root) if root is not None else path), values, args.eps, tuple(CODECS)))
    return cases


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures-only", action="store_true")
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--dataset-dir", type=Path)
    sources.add_argument("--files", type=Path, nargs="*", metavar="PATH", help="explicit .npy files")
    parser.add_argument("--datasets", nargs="+", metavar="NAME", help="relative .npy names under --dataset-dir")
    parser.add_argument("--eps", type=float, default=0.1, help="absolute error for real lossy inputs")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--format", choices=("csv", "json"), default="csv")
    parser.add_argument("--output", type=Path, help="write to a file instead of stdout")
    args = parser.parse_args(argv)
    if args.datasets and args.dataset_dir is None:
        parser.error("--datasets requires --dataset-dir")
    if args.fixtures_only and (args.dataset_dir is not None or args.files is not None):
        parser.error("--fixtures-only cannot be combined with --dataset-dir or --files")
    if args.repeats < 1 or not np.isfinite(args.eps) or args.eps <= 0:
        parser.error("--repeats and --eps must be positive")
    cases = (*fixtures(), *dataset_cases(parser, args))
    if any(not library(family, variant).is_file()
           for family, variants in FAMILIES.items() for variant in ("orig", *variants)):
        build_all()
    rows = paired(cases, args.repeats)
    out = args.output.open("w", newline="") if args.output else sys.stdout
    try:
        if args.format == "json":
            json.dump(rows, out, indent=2, allow_nan=False)
            out.write("\n")
        else:
            writer = csv.DictWriter(out, FIELDS)
            writer.writeheader()
            writer.writerows(rows)
    finally:
        if args.output:
            out.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
