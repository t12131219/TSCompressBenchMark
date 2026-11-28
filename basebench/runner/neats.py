from __future__ import annotations

import ctypes as C
import struct
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from .native import Timing, bind, library, measure

CODECS = {"14": "NeaTS", "15": "LeaTS"}
FORMAT = "NTI2"
BACKENDS = {"scalar": 0, "simd": 1}
BACKEND_NAMES = {code: name for name, code in BACKENDS.items()}
MODEL_LOAD = "neats_load_model"


class Configuration(C.Structure):
    _fields_ = [(name, C.c_int) for name in ("algorithm", "bpc", "coefficient_bits", "model_cost_only")]


class Execution(C.Structure):
    _fields_ = [("backend", C.c_int), ("lanes", C.c_uint32), ("native_calls", C.c_uint64)]


@dataclass(frozen=True)
class Result:
    data: bytes
    codec: Timing
    shift: Timing | None = None
    offset: int | None = None
    lanes: int | None = None
    output_copy: Timing | None = None
    model_load: Timing | None = None
    backend: str | None = None
    native_calls: int | None = None


def options(selection, params):
    bpc = params.get("bpc", 32)
    backend = params.get("backend", "scalar")
    if type(bpc) is not int or not 2 <= bpc <= 32:
        raise ValueError("bpc must be an integer in [2, 32]")
    if not isinstance(backend, str) or backend not in BACKENDS:
        raise ValueError("backend must be scalar or simd")
    return {"format": FORMAT, "bpc": bpc, "backend": backend,
            "value_preparation": "minimum_shift" if selection == "14" else "direct",
            "coefficient_types": ["float32", "float64" if selection == "14" else "float32"]}


def query_options(selection, params, rows):
    options = {}
    if "point_indices" in params:
        points = params["point_indices"]
        if not isinstance(points, list) or not points or any(type(i) is not int or not 0 <= i < rows for i in points):
            raise ValueError("point_indices must be a nonempty array of zero-based indices within the input window")
        options["point_indices"] = points
    if "row_range" in params:
        if selection != "14":
            raise ValueError("LeaTS supports point_indices; row_range requires NeaTS")
        bounds = params["row_range"]
        if (not isinstance(bounds, list) or len(bounds) != 2 or any(type(i) is not int for i in bounds)
                or not 0 <= bounds[0] < bounds[1] <= rows):
            raise ValueError("row_range must be [start, end) within the input window")
        options["row_range"] = bounds
        options["range_backend"] = "simd"
    return options


def input_offset(raw, info):
    if info["value_preparation"] != "minimum_shift":
        return None
    low, high = 0, -(1 << 63)
    for (value,) in struct.iter_unpack("<q", raw):
        low, high = min(low, value), max(high, value)
    offset = (1 << (info["bpc"] - 1)) - low
    if high + offset >= 1 << 63:
        raise ValueError("NeaTS shifted values exceed int64")
    return offset


class Neats:
    def __init__(self, root: Path, selection: str):
        self.name = CODECS[selection]
        self.algorithm = int(selection) - 13
        p, z, i, u = C.c_void_p, C.c_size_t, C.c_int, C.c_uint64
        lib = library(root, "neats-native", "libbasebench_neats.so")
        self._error = bind(lib, "nts_last_error", [], C.c_char_p)
        self._free = bind(lib, "nts_free", [p], None)
        self._encode = bind(lib, "nts_compress_integers", [p, z, C.POINTER(Configuration), C.POINTER(p), C.POINTER(z)])
        self._load = bind(lib, "nts_load", [p, z, z, C.POINTER(p)])
        self._destroy = bind(lib, "nts_loaded_destroy", [p], None)
        self._decode = bind(lib, "nts_loaded_decode_integers", [p, i, C.POINTER(p), C.POINTER(z)])
        self._access = bind(lib, "nts_loaded_access_integers", [p, p, z, C.POINTER(p), C.POINTER(z)])
        u32 = C.c_uint32
        self._range = bind(lib, "nts_loaded_range_integers", [p, u32, u32, i, C.POINTER(p), C.POINTER(z)])
        self._info = bind(lib, "nts_loaded_info", [p, C.POINTER(z), C.POINTER(Configuration), C.POINTER(Execution)])
        self._shift = bind(lib, "nts_shift_integers", [p, z, C.c_uint, p, C.POINTER(u)])
        self._inverse = bind(lib, "nts_unshift_integers", [p, z, u])

    def require(self, status, operation):
        if status:
            detail = (self._error() or b"invalid model").decode()
            raise RuntimeError(f"{self.name} {operation} failed ({status}): {detail}")

    def encode(self, raw: bytes, rows: int, bpc: int) -> Result:
        if not rows or len(raw) != rows * 8:
            raise ValueError(f"{self.name} requires a nonempty int64 value column")
        prepared, adaptation, offset = raw, None, None
        if self.algorithm == 1:
            (prepared, offset), adaptation = measure(self._prepare_shift, raw, rows, bpc)
        cfg = Configuration(self.algorithm, bpc, 32, 0)
        out, count = C.c_void_p(), C.c_size_t()
        rc, timing = measure(self._encode, prepared, rows, C.byref(cfg), C.byref(out), C.byref(count))
        self.require(rc, "encode")
        try:
            data, copied = measure(C.string_at, out, count.value)
            return Result(data, timing, adaptation, offset, output_copy=copied)
        finally:
            self._free(out)

    def _prepare_shift(self, raw, rows, bpc):
        prepared = (C.c_int64 * rows)()
        offset = C.c_uint64()
        if self._shift(raw, rows, bpc, prepared, C.byref(offset)):
            raise ValueError("NeaTS shifted values exceed int64")
        return prepared, offset.value

    @contextmanager
    def _loaded(self, frame, rows, offset):
        if len(frame) < 8 or frame[:5] != FORMAT.encode() + bytes([self.algorithm]):
            raise ValueError(f"invalid {self.name} frame")
        if (self.algorithm == 1) != (offset is not None):
            raise ValueError(f"invalid {self.name} inverse shift")
        handle = C.c_void_p()
        rc, timing = measure(self._load, frame, len(frame), rows, C.byref(handle))
        self.require(rc, "load")
        try:
            yield handle, timing
        finally:
            self._destroy(handle)

    def _read(self, handle, rows, offset, operation, expected, fn, *args):
        out, count = C.c_void_p(), C.c_size_t()
        try:
            rc, timing = measure(fn, handle, *args, C.byref(out), C.byref(count))
            self.require(rc, operation)
            if count.value != expected:
                raise ValueError(f"{self.name} {operation} returned {count.value} values; expected {expected}")
            ex, cfg, model_rows = Execution(), Configuration(), C.c_size_t()
            self.require(self._info(handle, C.byref(model_rows), C.byref(cfg), C.byref(ex)),
                         "execution information")
            if model_rows.value != rows:
                raise ValueError(f"{self.name} model has {model_rows.value} rows; expected {rows}")
            adaptation = None
            if offset is not None:
                rc, adaptation = measure(self._inverse, out, count.value, offset)
                if rc:
                    raise ValueError("NeaTS inverse shift exceeds int64")
            data, copied = measure(C.string_at, out, count.value * 8)
            return Result(data, timing, adaptation, offset, ex.lanes, copied,
                          backend=BACKEND_NAMES[ex.backend], native_calls=ex.native_calls)
        finally:
            self._free(out)

    def _points(self, handle, rows, offset, indices):
        if not indices or any(type(i) is not int or not 0 <= i < rows for i in indices):
            raise ValueError("indices must be valid zero-based row numbers")
        query, prepared = measure(C.c_uint32 * len(indices), *indices)
        result = self._read(handle, rows, offset, "point access", len(indices),
                            self._access, query, len(indices))
        return result, prepared

    def decode(self, frame: bytes, rows: int, backend: str, offset: int | None, *, indices=None) -> Result:
        with self._loaded(frame, rows, offset) as (handle, load):
            if indices is None:
                data = self._read(handle, rows, offset, "decode", rows,
                                  self._decode, BACKENDS[backend])
            else:
                data, _ = self._points(handle, rows, offset, indices)
            return replace(data, model_load=load)

    def query(self, frame, rows, backend, offset, options, restored):
        def resources(timing, source, produced, copied):
            return {"wall_ns": timing.wall_ns, "cpu_ns": timing.cpu_ns, "input_bytes": source,
                    "output_bytes": produced, "copied_bytes": copied, "allocated_bytes": produced,
                    "temporary_peak_bytes": produced, "in_place": False}

        def record(result, expected):
            if expected is not None and result.data != expected:
                raise RuntimeError(f"{self.name} query result differs from full decoding")
            measured = {"rows": len(result.data) // 8, "backend": result.backend, "backend_lanes": result.lanes,
                    "calls": result.native_calls,
                    "wall_ns": result.codec.wall_ns, "cpu_ns": result.codec.cpu_ns,
                    "inverse_shift_wall_ns": result.shift.wall_ns if result.shift else None,
                    "inverse_shift_cpu_ns": result.shift.cpu_ns if result.shift else None,
                    "inverse_shift_bytes": len(result.data) if result.shift else None}

            size = len(result.data)
            measured["output_copy"] = resources(result.output_copy, size, size, size)
            return measured

        with self._loaded(frame, rows, offset) as (handle, load):
            measured = {"load": {"wall_ns": load.wall_ns, "cpu_ns": load.cpu_ns}}
            if "point_indices" in options:
                indices = options["point_indices"]
                points, prepared = self._points(handle, rows, offset, indices)
                expected = (b"".join(restored[i*8:(i+1)*8] for i in indices)
                            if self.algorithm == 1 or backend == "scalar" else None)
                measured["point_access"] = record(points, expected)
                measured["point_access"]["prepare_indices"] = resources(prepared, None, 4 * len(indices), 0)
            if "row_range" in options:
                start, end = options["row_range"]
                subset = self._read(handle, rows, offset, "range access", end - start,
                                    self._range, start, end, BACKENDS["simd"])
                measured["range_access"] = record(subset, restored[start*8:end*8])
            return measured
