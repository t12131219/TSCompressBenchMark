from __future__ import annotations

import ctypes as C
import math
import struct
import sys
import threading

from .native import BufferResult, Timing, bind, copy_decoded_values, float_option, int_option, library, measure, require_success

CODECS = {"81": "HIRE", "82": "Multivariate HIRE"}
BACKEND = "x86-64-v3"
LOCK = threading.Lock()


class Execution(C.Structure):
    _fields_ = ([(key, C.c_uint32) for key in ("requested_threads", "configured_threads", "max_team_threads", "parallel_regions")]
                + [(key, C.c_uint64) for key in ("worker_mask", "entropy_input_bytes")]
                + [(key, C.c_uint32) for key in ("direction", "openmp")])


class AdapterInfo(C.Structure):
    _fields_ = [(key, C.c_uint64) for key in ("wall_ns", "cpu_ns", "input_bytes", "output_bytes", "allocated_bytes")]


def options(selection, params, values, rows, columns):
    if not 1 <= columns <= 1024 or not 1 <= rows * columns <= 10_000_000:
        raise ValueError("HIRE requires 1 to 1024 columns and at most 10000000 values")
    lo, hi = [math.inf] * columns, [-math.inf] * columns
    for index, (value,) in enumerate(struct.iter_unpack("<d", values)):
        if not math.isfinite(value):
            raise ValueError("HIRE requires finite float64 values")
        col = index % columns
        lo[col], hi[col] = min(lo[col], value), max(hi[col], value)
    if any(not math.isfinite(high - low) for low, high in zip(lo, hi, strict=True)):
        raise ValueError("HIRE column range exceeds float64")
    block = int_option(params, "block_values", 4096, 1, 1 << 23)
    if block & (block - 1):
        raise ValueError("HIRE block_values must be a power of two")
    blocks, tail = divmod(rows, block)
    if not blocks or 2 * tail > block or (2 * tail == block and blocks % 2):
        raise ValueError("HIRE requires a window whose rounded block count uses only complete blocks; "
                         "adjust block_values or the input window")
    epsilon = float_option(params, "epsilon", .005, low=1 / (2 * 32767), high=sys.float_info.max / 2)
    if "decode_requests" in params:
        if "decode_epsilon" in params:
            raise ValueError("specify decode_requests or decode_epsilon")
        requests = params["decode_requests"]
        if not isinstance(requests, list) or not requests:
            raise ValueError("decode_requests must be a nonempty list")
        requests = [float_option({"decode_requests": request}, "decode_requests", epsilon, low=0)
                    for request in requests]
    else:
        requests = [float_option(params, "decode_epsilon", epsilon, low=0)]
    threads = int_option(params, "threads", 1, 1, 64)
    return {"format": "HIR1" if selection == "81" else "HIM1", "epsilon": epsilon,
            "decode_epsilon": requests[0], "decode_requests": requests,
            "block_values": block, "start_level": int_option(params, "start_level", 0, 0, block.bit_length() - 1),
            "native_threads": threads, "decode_threads": int_option(params, "decode_threads", threads, 1, 64),
            "numerical_quality": True, "backend": BACKEND}


class Codec:
    def __init__(self, root, selection):
        self.mv = selection == "82"
        lib = library(root, "hire-native", "libhire_c.so")
        if not bind(lib, "hire_cpu_supported", [])():
            raise ValueError(f"{CODECS[selection]} requires an {BACKEND} CPU backend")
        p, z, d, w = C.c_void_p, C.c_size_t, C.c_double, C.c_uint32
        pz, pp = C.POINTER(z), C.POINTER(p)
        self._encode = bind(lib, "hire_c_mv_encode" if self.mv else "hire_c_encode",
                            [p, z] + ([z] if self.mv else []) + [d, w, w, pp, pz])
        self._decode = bind(lib, "hire_c_mv_decode" if self.mv else "hire_c_decode",
                            [p, z, d, pp, pz] + ([pz] if self.mv else []))
        self._threads = bind(lib, "hire_set_threads", [w])
        self._execution = bind(lib, "hire_get_execution", [C.POINTER(Execution)], None)
        self._adapter = bind(lib, "hire_get_adapter_info", [C.POINTER(AdapterInfo)], None)
        self._free = bind(lib, "hire_free", [p], None)

    def call(self, method, threads, args, output, size, adapter_name, *, decoded=False):
        with LOCK:
            require_success(self._threads(threads), "HIRE thread configuration")
            rc, timing = measure(method, *args, multithreaded=threads > 1)
            require_success(rc, "HIRE codec")
            execution = Execution()
            self._execution(C.byref(execution))
            adapter = AdapterInfo()
            self._adapter(C.byref(adapter))
            adapter_timing = Timing(adapter.wall_ns, adapter.cpu_ns)
            codec_timing = Timing(timing.wall_ns - adapter.wall_ns, timing.cpu_ns - adapter.cpu_ns)
            stage = (adapter_name, adapter_timing, adapter.input_bytes, adapter.output_bytes, adapter.allocated_bytes)
            try:
                count = size()
                options = {"execution": {name: getattr(execution, name) for name, _ in Execution._fields_},
                           "adapter_stages": (stage,)}
                if decoded:
                    result = copy_decoded_values(output, count, codec_timing, count)
                    options["adapter_stages"] += result.options["adapter_stages"]
                    return BufferResult(result.data, result.timing, result.buffer_bytes, options)
                return BufferResult(C.string_at(output, count), codec_timing, count, options)
            finally:
                self._free(output)

    def encode(self, values, rows, columns, info, timestamps):
        data, size = C.c_void_p(), C.c_size_t()
        dimensions = (rows, columns) if self.mv else (rows,)
        return self.call(self._encode, info["native_threads"],
                         (values, *dimensions, info["epsilon"], info["block_values"], info["start_level"],
                          C.byref(data), C.byref(size)), data, lambda: size.value, "hire_normalize")

    def decode(self, frame, rows, columns, info, *, request=None):
        data, nrows, ncols = C.c_void_p(), C.c_size_t(), C.c_size_t(1)
        dimensions = (C.byref(nrows), C.byref(ncols)) if self.mv else (C.byref(nrows),)

        def count():
            if (nrows.value, ncols.value) != (rows, columns):
                raise ValueError("HIRE decoded dimensions differ from the frame description")
            return 8 * rows * columns

        request = info["decode_epsilon"] if request is None else request
        result = self.call(self._decode, info.get("decode_threads", info["native_threads"]),
                           (frame, len(frame), request, C.byref(data), *dimensions), data, count, "hire_denormalize", decoded=True)
        return result, None
