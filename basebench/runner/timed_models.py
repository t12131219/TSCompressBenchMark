from __future__ import annotations

import ctypes as C
import math
import struct

from .native import BufferResult, Timing, bind, float_option, library, measure, require_success
from .transforms import StageTime


LIMIT = 10_000_000
PROFILES = {"60": ("PMC-MR", "pmc", "PMT1"), "62": ("Swing", "swing", "SWT1")}
FLOAT32_MAX = float.fromhex('0x1.fffffep127')


AXIS_PACK = "timed_model_pack_axis"
AXIS_UNPACK = "timed_model_unpack_axis"
FRAME_PACK = "timed_model_pack_segments"
FRAME_UNPACK = "timed_model_unpack_segments"
FRAME_COPY = "timed_model_copy_frame"
OUTPUT_COPY = "timed_model_copy_output"


class TimeReport(C.Structure):
    _fields_ = [(name, StageTime) for name in ("codec", "axis", "frame")] + [
        ("header_bytes", C.c_size_t), ("segments", C.c_size_t)]


def copied_bytes(stage, source, output):
    if stage == AXIS_PACK:
        return source
    if stage in {AXIS_UNPACK, FRAME_COPY, OUTPUT_COPY}:
        return output
    return 0


def options(selection, values, rows, dtype, timestamps, params):
    name, _, frame = PROFILES[selection]
    minimum = 2 if selection == "62" else 1
    if not minimum <= rows <= LIMIT or len(timestamps) != rows * 8:
        raise ValueError(f"{name} requires {minimum} to {LIMIT} timestamped rows")
    if params.get("format", frame) != frame:
        raise ValueError(f"{name} uses {frame} with an explicit time axis; use TSF2 with row coordinates")
    if params.keys() - {"format", "epsilon"}:
        raise ValueError(f"timestamped {name} accepts format and epsilon")
    if selection == "62":
        ticks = (t for t, in struct.iter_unpack('<q', timestamps))
        first = prev = next(ticks)
        for tick in ticks:
            if tick <= prev:
                raise ValueError("Swing timestamps must be strictly increasing")
            prev = tick
        if prev - first > 2**63 - 1:
            raise ValueError("Swing timestamp span must fit in int64")
    fmt = '<f' if dtype == 'float32' else '<d'
    if any(not math.isfinite(v) or abs(v) > FLOAT32_MAX for v, in struct.iter_unpack(fmt, values)):
        raise ValueError(f"{name} values must be finite and fit in float32")
    return {"format": frame, "explicit_axis": True, "native_threads": 1, "native_dtype": "float32",
            "epsilon": float_option(params, "epsilon", .001, low=0, high=FLOAT32_MAX)}


class Codec:
    def __init__(self, root, selection):
        self.name, self.prefix, _ = PROFILES[selection]
        lib = library(root, "timeseries-native", "libts_c_core.so")
        p, z = C.c_void_p, C.c_size_t
        self._bound = bind(lib, f"ts_{self.prefix}_time_bound", [z], z)
        self._narrow = bind(lib, "ts_model_values_narrow", [p, z, p])
        self._widen = bind(lib, "ts_model_values_widen", [p, z, p])
        counted = C.POINTER(TimeReport)
        self._encode = bind(lib, f"ts_{self.prefix}_encode_time_staged", [p, p, z, C.c_double, p, z, C.POINTER(z), counted])
        self._decode = bind(lib, f"ts_{self.prefix}_decode_time_staged", [p, z, p, p, z, C.POINTER(z), counted])
        self.segment_bytes = C.sizeof(z) + (4 if self.prefix == "pmc" else 16)

    def encode(self, values, rows, dtype, timestamps, info):
        stages = []
        native = values
        if dtype == "float64":
            def narrow():
                out = (C.c_float * rows)()
                require_success(self._narrow(values, rows, out), f"{self.name} float32 input conversion")
                return out

            native, timing = measure(narrow)
            stages.append((f"{self.prefix}_float32_input", timing, len(values), rows * 4, rows * 4))
        capacity = self._bound(rows)
        out, allocation = measure(C.create_string_buffer, capacity)
        used, report = C.c_size_t(), TimeReport()
        status = self._encode(native, timestamps, rows, info["epsilon"], out, capacity, C.byref(used), C.byref(report))
        require_success(status, f"{self.name} encode")
        frame, copied = measure(C.string_at, out, used.value)
        model_bytes = report.segments * self.segment_bytes
        framing = Timing(report.frame.wall_ns + allocation.wall_ns, report.frame.cpu_ns + allocation.cpu_ns)
        stages.extend(((AXIS_PACK, report.axis.timing(), len(timestamps), report.header_bytes, 0),
                       (FRAME_PACK, framing, model_bytes, len(frame) - report.header_bytes, capacity),
                       (FRAME_COPY, copied, len(frame), len(frame), len(frame))))
        return BufferResult(frame, report.codec.timing(), None,
                            {"adapter_stages": stages, "codec_output_bytes": model_bytes})

    def decode(self, frame, rows, dtype):
        values = (C.c_float * rows)()
        ticks, allocation = measure(C.c_int64 * rows)
        used, report = C.c_size_t(), TimeReport()
        status = self._decode(frame, len(frame), values, ticks, rows, C.byref(used), C.byref(report))
        require_success(status, f"{self.name} decode")
        if used.value != rows:
            raise ValueError(f"{self.name} frame row count differs from its metadata")
        native_bytes, axis_bytes = C.sizeof(values), C.sizeof(ticks)
        axis = Timing(report.axis.wall_ns + allocation.wall_ns, report.axis.cpu_ns + allocation.cpu_ns)
        model_bytes = report.segments * self.segment_bytes
        stages = [(AXIS_UNPACK, axis, report.header_bytes, axis_bytes, axis_bytes),
                  (FRAME_UNPACK, report.frame.timing(), len(frame) - report.header_bytes, model_bytes, 0)]
        if dtype == "float64":
            def widen():
                out = (C.c_double * rows)()
                require_success(self._widen(values, rows, out), f"{self.name} float64 result conversion")
                return out

            values, conversion = measure(widen)
            stages.append((f"{self.prefix}_float64_result", conversion, native_bytes, rows * 8, rows * 8))
        size = C.sizeof(values) + axis_bytes
        (restored, time_axis), copied = measure(lambda: (C.string_at(values, C.sizeof(values)), C.string_at(ticks, axis_bytes)))
        stages.append((OUTPUT_COPY, copied, size, size, size))
        return BufferResult(restored, report.codec.timing(), native_bytes,
                            {"adapter_stages": stages, "codec_input_bytes": model_bytes}), time_axis
