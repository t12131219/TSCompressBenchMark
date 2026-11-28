from __future__ import annotations

import ctypes as C
import struct
from dataclasses import replace

from .native import bind, float_option, library, measure, pack_buffer, require_success, restore_samples

CODECS = {"83": "Mix-Piece", "84": "Sim-Piece"}
LIMIT = 1_000_000

EPSILON_PREPARE = "epsilon_prepare"
AXIS_RESTORE = "restore_regular_time_axis"
AXIS_COPY = "mixsim_copy_time_axis"
FRAME_COPY = "mixsim_copy_frame"


def options(selection, params, timestamps):
    if "zstd_level" in params:
        raise ValueError(f"{CODECS[selection]} uses the native default Zstandard level; zstd_level is not a parameter")
    axis = None
    if timestamps is not None:
        ticks = (x for x, in struct.iter_unpack("<q", timestamps))
        origin = last = next(ticks)
        for tick in ticks:
            if tick <= last:
                raise ValueError(f"{CODECS[selection]} timestamps must be strictly increasing")
            last = tick
        if origin < 0 or last > 2**31 - 1:
            raise ValueError(f"{CODECS[selection]} timestamps must fit in nonnegative int32")
        restored_rows = last - origin + 1
        if restored_rows > LIMIT:
            raise ValueError(f"{CODECS[selection]} timestamp window exceeds {LIMIT} restored rows")
        axis = {"origin_unix_ms": origin, "step_unix_ms": 1, "mode": "source-timestamp"}
        if restored_rows != len(timestamps) // 8:
            axis.update(mode="dense-native-timestamp", restored_rows=restored_rows)
    if "epsilon" in params and "epsilon_ratio" in params:
        raise ValueError(f"{CODECS[selection]} requires either epsilon or epsilon_ratio")
    absolute = float_option(params, "epsilon", None, positive=True) if "epsilon" in params else None
    ratio = None if absolute is not None else float_option(params, "epsilon_ratio", .005, positive=True)
    return {"format": "zstd",
            "epsilon": absolute, "epsilon_ratio": ratio, "native_threads": 1,
            "regular_time_axis": axis}


class Codec:
    def __init__(self, root, selection):
        self.name = CODECS[selection]
        self.mode = int(selection) - 83
        lib = library(root, "mixsim-native", "libmixsim_c.so")
        p, z, i = C.c_void_p, C.c_size_t, C.c_int
        self._bound = bind(lib, "ms_bound", [z], z)
        self._epsilon = bind(lib, "ms_prepare_epsilon", [p, z, C.c_double, C.c_double, C.POINTER(C.c_double)])
        self._axis = bind(lib, "ms_restore_axis", [p, z, C.c_int64, C.c_uint64])
        encode_tail = [z, i, C.c_double, p, z, C.POINTER(z)]
        self._encode = bind(lib, "ms_c_encode", [p, *encode_tail])
        self._encode_time = bind(lib, "ms_c_encode_time", [p, p, *encode_tail])
        self._decode = bind(lib, "ms_c_decode", [p, z, i, p, z, C.POINTER(z)])
        self._decode_time = bind(lib, "ms_c_decode_time", [p, z, i, p, z, p, z, C.POINTER(z)])

    def epsilon(self, values, rows, info):
        value = C.c_double()
        rc, timing = measure(self._epsilon, values, rows, info["epsilon"] or 0.0, info["epsilon_ratio"] or 0.0, C.byref(value))
        if rc:
            raise ValueError(f"{self.name} requires a positive representable epsilon and float32/int32 model values; use absolute epsilon for constant input")
        return value.value, timing

    def encode(self, values, rows, info, timestamps):
        epsilon, timing = self.epsilon(values, rows, info)
        use_time = timestamps is not None
        argv = (values, timestamps) if use_time else (values,)
        packed = pack_buffer(self._bound(rows), f"{self.name} encode", self._encode_time if use_time else self._encode,
                             *argv, rows, self.mode, epsilon, copy_stage=FRAME_COPY)
        return replace(packed, options={"effective_epsilon": epsilon, "epsilon_serialized": C.c_float(epsilon).value,
                                        "adapter_stages": ((EPSILON_PREPARE, timing, len(values), 8, None),
                                                           *packed.options["adapter_stages"])})

    def decode(self, frame, rows, axis_spec):
        if not axis_spec:
            return restore_samples(self._decode, self.name, frame, rows, self.mode), None

        rows = axis_spec.get("restored_rows", rows)

        def restore_axis():
            out = (C.c_int64 * rows)()
            rc = self._axis(out, rows, axis_spec["origin_unix_ms"], axis_spec["step_unix_ms"])
            require_success(rc, f"{self.name} time axis restoration")
            return out

        axis, timing = measure(restore_axis)
        size = C.sizeof(axis)
        result = restore_samples(self._decode_time, self.name, frame, rows, self.mode, axis, rows)
        axis_bytes, copied = measure(C.string_at, axis, size)
        stages = ((AXIS_RESTORE, timing, 16, size, size),
                  *result.options["adapter_stages"],
                  (AXIS_COPY, copied, size, size, size))
        return replace(result, options={"adapter_stages": stages}), axis_bytes
