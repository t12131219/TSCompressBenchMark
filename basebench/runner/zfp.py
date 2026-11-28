from __future__ import annotations

import ctypes as C
import math
import struct
from itertools import accumulate, product
from operator import mul

from .native import BufferResult, bind, float_option, int_option, library, measure, require_success

CODECS = {"31": "ZFP"}
TYPE_CODES = {"int32": 1, "int64": 2, "float32": 3, "float64": 4}
PACK_CODES = {"int32": "i", "int64": "q", "float32": "f", "float64": "d"}
MODE_CODES = {"reversible": 0, "rate": 1, "precision": 2, "accuracy": 3}
MODE_NAMES = {v: k for k, v in MODE_CODES.items()}
EXPERT_MODE = 4
EXECUTION_CODES = {"serial": 0, "openmp": 1, "cuda": 2}
FIELD_HEADER = struct.Struct("<dQ")
SHAPED_HEADER = struct.Struct("<dQQB")


EXPERT_KEYS = ("minbits", "maxbits", "maxprec", "minexp")


class ExpertParams(C.Structure):
    _fields_ = [("minbits", C.c_uint), ("maxbits", C.c_uint), ("maxprec", C.c_uint), ("minexp", C.c_int)]


class Config(C.Structure):
    _fields_ = [("type", C.c_int), ("dims", C.c_uint), ("size", C.c_size_t * 4),
                ("mode", C.c_int), ("parameter", C.c_double)]


class Options(C.Structure):
    _fields_ = [("execution", C.c_int), ("threads", C.c_uint), ("chunk_size", C.c_uint),
                ("stride", C.c_ssize_t * 4)]


def configured_shape(params, rows, columns):
    shape = params.get("field_shape")
    if "field_shape" in params and (not isinstance(shape, list) or not 1 <= len(shape) <= 4
            or any(type(n) is not int or n <= 0 for n in shape) or math.prod(shape) != rows * columns):
        raise ValueError("ZFP field_shape must have one to four positive axis lengths and match the window size")
    return shape



def field_layout(params, shape, width, backend):
    if "field_strides" not in params:
        return None, None, 0
    strides = params["field_strides"]
    if not isinstance(strides, list) or len(strides) != len(shape) or any(type(x) is not int for x in strides):
        raise ValueError("ZFP field_strides requires one integer per field axis")
    natural = tuple(accumulate(shape[:-1], mul, initial=1))
    strides = [s or default for s, default in zip(strides, natural, strict=True)]
    covered = 1
    for extent, stride in sorted(zip(shape, strides, strict=True), key=lambda pair: abs(pair[1])):
        if extent > 1 and abs(stride) < covered:
            raise ValueError("ZFP field_strides must form a nonoverlapping rectangular layout")
        covered += (extent - 1) * abs(stride)
    limit = (1 << 30) // width
    if covered > limit or any(abs(s) > limit for s in strides):
        raise ValueError("ZFP field_strides buffer may not exceed 1 GiB")
    if backend == "cuda" and covered != math.prod(shape):
        raise ValueError("ZFP CUDA requires contiguous host storage without padding")
    origin = sum((n - 1) * -s for n, s in zip(shape, strides, strict=True) if s < 0)
    return strides, covered * width, origin

def needs_field_staging(shape, strides):
    natural = accumulate(shape[:-1], mul, initial=1)
    return any(n > 1 and s != d for n, s, d in zip(shape, strides, natural, strict=True))


def options(dtype, columns, params, values=None, rows=None):
    operation = params.get("operation", "field")
    if operation == "array":
        return array_options(dtype, rows, columns, params, values)
    if operation != "field":
        raise ValueError("ZFP operation must be field or array")
    mode = params.get("mode", "reversible")
    if mode not in MODE_CODES and mode != "expert":
        raise ValueError("ZFP mode must be reversible, rate, precision, accuracy, or expert")
    shape = configured_shape(params, rows, columns)
    width = struct.calcsize(PACK_CODES[dtype]) * 8
    if mode == "expert":
        if shape is None:
            shape = [rows] if columns == 1 else [columns, rows]
        if any(n > 1 << (48 // len(shape)) for n in shape):
            raise ValueError("ZFP expert field_shape does not fit the native header")
        parameter = expert_options(dtype, params.get("parameter"), values, shape)
    elif mode == "precision":
        parameter = int_option(params, "parameter", None, 1, width)
    elif mode == "accuracy":
        if dtype not in ("float32", "float64"):
            raise ValueError("ZFP accuracy mode requires a floating-point field")
        parameter = float_option(params, "parameter", 0, positive=True)
    elif mode == "rate":
        parameter = float_option(params, "parameter", 0, positive=True, high=width)
    else:
        parameter = float_option(params, "parameter", 0, low=0, high=0)
    threads = int_option(params, "native_threads", 1, 1, 256)
    chunk_size = int_option(params, "chunk_size", 0, 0, 2**32 - 1)
    backend = params.get("backend", "auto")
    if backend == "auto":
        backend = "openmp" if threads > 1 else "serial"
    if backend not in EXECUTION_CODES:
        raise ValueError("ZFP backend must be auto, serial, openmp, or cuda")
    if backend != "openmp" and (threads != 1 or chunk_size):
        raise ValueError("ZFP native_threads greater than one and chunk_size require the OpenMP backend")
    if backend == "cuda" and (mode != "rate" or shape and len(shape) > 3):
        raise ValueError("ZFP CUDA requires a fixed-rate field with one to three axes")
    strides, span, origin = field_layout(params, shape or ([rows] if columns == 1 else [columns, rows]), width // 8, backend)
    frame_format = ("ZFP_HEADER_FULL" if mode == "expert" else "ZPN" if shape else "ZP1" if columns == 1 else "ZP2")
    layout = ("contiguous field (first axis fastest)" if shape else "contiguous" if columns == 1
              else "row-major 2D field (column axis fastest)")
    if strides is not None:
        layout = "strided field (first axis fastest in the logical window)"
    return {"operation": "field", "format": frame_format, "mode": mode, "parameter": parameter,
            "backend": backend, "native_threads": threads, "chunk_size": chunk_size, "columns": columns,
            "field_shape": shape, "field_strides": strides, "field_span_bytes": span,
            "field_origin": origin, "input_layout": layout}


def expert_options(dtype, parameter, values, shape):
    if (not isinstance(parameter, dict) or parameter.keys() != set(EXPERT_KEYS)
            or any(type(v) is not int for v in parameter.values())):
        raise ValueError("ZFP expert requires integer minbits, maxbits, maxprec, and minexp")
    low, high, precision, exponent = (parameter[k] for k in EXPERT_KEYS)
    if not (1 <= low <= high <= 32768 and 1 <= precision <= 64 and -1074 <= exponent <= 16272):
        raise ValueError("ZFP expert parameters exceed the native lossy header range")
    if high < {"float32": 9, "float64": 12}.get(dtype, 1):
        raise ValueError("ZFP expert maxbits cannot hold the block exponent")
    standard = (low == high <= 16658 and precision == 64 and exponent == -1074
                or low == 1 and high >= 16658 and (precision == 64 or exponent == -1074))
    if standard and (low, high, precision, exponent) != (1, 16658, 64, -1074):
        raise ValueError("ZFP parameters select a standard mode")
    if values is not None and dtype in ("float32", "float64"):
        check_expert_blocks(dtype, values, shape, exponent)
    return dict(parameter)


def check_expert_blocks(dtype, values, shape, exponent):
    fmt = struct.Struct("<" + PACK_CODES[dtype])
    raw = memoryview(values)
    emin, scale_floor = (-126, -97) if dtype == "float32" else (-1022, -961)
    strides = tuple(accumulate(shape[:-1], mul, initial=fmt.size))
    cutoff = exponent - 2 * len(shape) - 2
    for origin in product(*(range(0, n, 4) for n in shape)):
        x = origin[0] * fmt.size
        line_bytes = min(4, shape[0] - origin[0]) * fmt.size
        outer_offsets = (range(start * stride, min(start + 4, n) * stride, stride)
                         for start, n, stride in zip(origin[1:], shape[1:], strides[1:]))
        peak = 0.0
        for offsets in product(*outer_offsets):
            start = x + sum(offsets)
            for value, in fmt.iter_unpack(raw[start:start + line_bytes]):
                if not math.isfinite(value):
                    raise ValueError("ZFP expert requires finite values")
                peak = max(peak, abs(value))
        # The floating-point kernel scales a whole block using its peak exponent.
        if peak and cutoff < max(emin, math.frexp(peak)[1]) < scale_floor:
            raise ValueError(f"ZFP expert scale overflows in the block starting at {origin}")


def array_options(dtype, rows, columns, params, data):
    if "field_strides" in params:
        raise ValueError("ZFP field_strides applies to field operations only")
    if dtype not in ("float32", "float64") or params.get("mode", "rate") != "rate":
        raise ValueError("ZFP arrays require float32 or float64 and fixed-rate mode")
    if (params.get("native_threads", 1) != 1 or params.get("chunk_size", 0)
            or params.get("backend", "auto") not in ("auto", "serial")):
        raise ValueError("ZFP array operations use the serial backend without chunk_size")
    shape = configured_shape(params, rows, columns)
    width = struct.calcsize(PACK_CODES[dtype])
    if any(not math.isfinite(v) for v, in struct.iter_unpack("<" + PACK_CODES[dtype], data)):
        raise ValueError("ZFP arrays require finite values")
    rate = float_option(params, "parameter", 16, positive=True, high=width * 8)
    cache = int_option(params, "cache_bytes", 0, 0, 64 * 1024 * 1024)
    total = rows * columns
    updates = params.get("updates", [])
    if not isinstance(updates, list):
        raise ValueError("ZFP array updates must be [index, value] pairs")
    for item in updates:
        if (not isinstance(item, list) or len(item) != 2 or type(item[0]) is not int or not 0 <= item[0] < total
                or type(item[1]) not in (int, float) or not abs(item[1]) <= (3.4028234663852886e38 if width == 4 else 1.7976931348623157e308)):
            raise ValueError("ZFP array updates require valid flat indices and finite values in the input type")
    ranges = params.get("read_ranges", [])
    if not isinstance(ranges, list) or any(not isinstance(r, list) or len(r) != 2
            or any(type(x) is not int for x in r) or not 0 <= r[0] < r[1] <= total for r in ranges):
        raise ValueError("ZFP array read_ranges must contain half-open ranges in the flattened window")
    return {"operation": "array", "format": "ZPA2" if shape is not None else "ZPA1",
            "field_shape": shape, "mode": "rate", "parameter": rate,
            "backend": "serial", "native_threads": 1, "chunk_size": 0, "columns": columns, "cache_bytes": cache,
            "input_layout": ("contiguous array (first axis fastest)" if shape is not None else
                             "contiguous" if columns == 1 else "row-major 2D array (column axis fastest)"),
            "updates": updates, "read_ranges": ranges}


ARRAY_HEADER = struct.Struct("<4sBdQQ")


def _borrow(frame, offset):
    return C.cast(C.c_char_p(frame), C.c_void_p).value + offset, len(frame) - offset


def _pack_array(info, dtype, rows, columns, shape, output, size):
    parts = [ARRAY_HEADER.pack(info["format"].encode(), TYPE_CODES[dtype], info["parameter"], rows, columns)]
    if shape is not None:
        parts.append(struct.pack(f"<B{len(shape)}Q", len(shape), *shape))
    return b"".join((*parts, (C.c_uint8 * size).from_address(C.addressof(output))))


def _pack_field(address, size, dtype, mode, parameter, rows, columns, field_shape):
    if mode == "expert":
        return C.string_at(address, size)
    if field_shape:
        dims = len(field_shape)
        header = struct.pack(f"<3sBBdQQB{dims}Q", b"ZPN", TYPE_CODES[dtype], MODE_CODES[mode],
                             parameter, rows, columns, dims, *field_shape)
    elif columns == 1:
        header = struct.pack("<3sBBdQ", b"ZP1", TYPE_CODES[dtype], MODE_CODES[mode], parameter, rows)
    else:
        header = struct.pack("<3sBBdQQ", b"ZP2", TYPE_CODES[dtype], MODE_CODES[mode], parameter, rows, columns)
    return b"".join((header, (C.c_uint8 * size).from_address(address)))


class Array:
    def __init__(self, root):
        lib = library(root, "zfp-native", "libbasebench_zfp.so")
        p, z = C.c_void_p, C.c_size_t
        self._create = bind(lib, "zn_array_create", [C.POINTER(Config), p, z, C.POINTER(p)])
        self._destroy = bind(lib, "zn_array_destroy", [p], None)
        self._size = bind(lib, "zn_array_compressed_size", [p], z)
        self._rate = bind(lib, "zn_array_rate", [p], C.c_double)
        self._cache = bind(lib, "zn_array_cache_size", [p], z)
        self._set = bind(lib, "zn_array_set", [p, z, p])
        self._read = bind(lib, "zn_array_get_range", [p, z, z, p])
        self._flush = bind(lib, "zn_array_flush", [p], None)
        self._export = bind(lib, "zn_array_export", [p, p, z])
        self._import = bind(lib, "zn_array_import", [C.POINTER(Config), p, z, C.POINTER(p)])
        self._decode = bind(lib, "zn_array_decode", [p, p])

    @staticmethod
    def _config(dtype, rows, columns, rate, field_shape):
        shape = tuple(field_shape) if field_shape is not None else (rows,) if columns == 1 else (columns, rows)
        return Config(TYPE_CODES[dtype], len(shape), shape + (1,) * (4 - len(shape)), MODE_CODES["rate"], rate)

    def encode(self, raw, dtype, rows, columns, info):
        shape = info["field_shape"]
        config = self._config(dtype, rows, columns, info["parameter"], shape)
        handle = C.c_void_p()
        rc, timing = measure(self._create, C.byref(config), raw, info["cache_bytes"], C.byref(handle))
        require_success(rc, "ZFP array creation")
        fmt = "<" + PACK_CODES[dtype]
        width = struct.calcsize(fmt)
        try:
            sizes = {"cache_bytes": self._cache(handle), "effective_rate": self._rate(handle)}
            if info["updates"]:
                wall = cpu = 0
                for index, value in info["updates"]:
                    rc, sample = measure(self._set, handle, index, struct.pack(fmt, value))
                    require_success(rc, "ZFP array update")
                    wall += sample.wall_ns
                    cpu += sample.cpu_ns
                _, flush = measure(self._flush, handle)
                sizes["update"] = {"calls": len(info["updates"]), "wall_ns": wall, "cpu_ns": cpu,
                                   "flush_wall_ns": flush.wall_ns, "flush_cpu_ns": flush.cpu_ns}
            readouts = []
            for start, end in info["read_ranges"]:
                output = C.create_string_buffer((end - start) * width)
                rc, sample = measure(self._read, handle, start, end - start, output)
                require_success(rc, "ZFP array read")
                readouts.append({"range": [start, end], "wall_ns": sample.wall_ns, "cpu_ns": sample.cpu_ns,
                                 "output_bytes": len(output),
                                 "values": [v for v, in struct.iter_unpack(fmt, output.raw)]})
            if readouts:
                sizes["read_ranges"] = readouts
            size = self._size(handle)
            output = C.create_string_buffer(size)
            rc, exported = measure(self._export, handle, output, size)
            require_success(rc, "ZFP array export")
            sizes.update(workers=1, native_payload_bytes=size,
                         export={"wall_ns": exported.wall_ns, "cpu_ns": exported.cpu_ns, "copied_bytes": size})
            frame, packed = measure(_pack_array, info, dtype, rows, columns, shape, output, size)
            sizes["frame_header_bytes"] = len(frame) - size
            sizes["adapter_stages"] = (("zfp_array_export", exported, size, size, size),
                                       ("zfp_frame_pack", packed, size, len(frame), 2 * len(frame) - size))
            return BufferResult(frame, timing, size + sizes["cache_bytes"], sizes)
        finally:
            self._destroy(handle)

    @staticmethod
    def _array_header(frame):
        if len(frame) <= ARRAY_HEADER.size:
            raise ValueError("invalid ZFP array frame")
        magic, type_code, rate, rows, columns = ARRAY_HEADER.unpack_from(frame)
        dtype = next((k for k in ("float32", "float64") if TYPE_CODES[k] == type_code), None)
        if magic not in (b"ZPA1", b"ZPA2") or dtype is None or min(rows, columns) == 0:
            raise ValueError("invalid ZFP array frame")
        offset, shape = ARRAY_HEADER.size, None
        if magic == b"ZPA2":
            dims = frame[offset]
            offset += 1
            if not 1 <= dims <= 4 or len(frame) <= offset + 8 * dims:
                raise ValueError("invalid ZFP array shape header")
            shape = list(struct.unpack_from(f"<{dims}Q", frame, offset))
            configured_shape({"field_shape": shape}, rows, columns)
            offset += 8 * dims
        return dtype, rows, columns, rate, shape, *_borrow(frame, offset)

    def decode(self, frame):
        (dtype, rows, columns, rate, shape, raw, size), framing = measure(self._array_header, frame)
        config = self._config(dtype, rows, columns, rate, shape)
        handle = C.c_void_p()
        rc, loaded = measure(self._import, C.byref(config), raw, size, C.byref(handle))
        require_success(rc, "ZFP array import")
        try:
            out = C.create_string_buffer(rows * columns * struct.calcsize(PACK_CODES[dtype]))
            rc, timing = measure(self._decode, handle, out)
            require_success(rc, "ZFP array decode")
            settings = {"dtype": dtype, "rows": rows, "columns": columns, "mode": "rate", "parameter": rate, "field_shape": shape,
                        "import": {"wall_ns": loaded.wall_ns, "cpu_ns": loaded.cpu_ns, "copied_bytes": size},
                        "native_payload_bytes": size}
            data, copied = measure(C.string_at, out, len(out))
            settings["adapter_stages"] = (("zfp_frame_unpack", framing, len(frame), size, 0),
                                          ("zfp_array_import", loaded, size, size, None),
                                          ("zfp_copy_output", copied, len(out), len(out), len(out)))
            return BufferResult(data, timing, len(out), settings)
        finally:
            self._destroy(handle)


class Zfp:
    def __init__(self, root):
        lib = library(root, "zfp-native", "libbasebench_zfp.so")
        vp, sz = C.c_void_p, C.c_size_t
        self.create = bind(lib, "zn_create_ex", [C.POINTER(Config), C.POINTER(Options), C.POINTER(vp)])
        self.create_expert = bind(lib, "zn_create_expert", [C.POINTER(Config), C.POINTER(ExpertParams),
                                                             C.POINTER(Options), C.POINTER(vp)])
        self.read_expert = bind(lib, "zn_read_expert_header", [vp, sz, C.POINTER(Config), C.POINTER(ExpertParams)])
        self.destroy = bind(lib, "zn_destroy", [vp], None)
        self.capacity = bind(lib, "zn_capacity", [vp], sz)
        self.data = bind(lib, "zn_data", [vp], vp)
        self.prepare_field = bind(lib, "zn_prepare_field", [vp, vp, sz, vp, sz, sz])
        self.encode_field = bind(lib, "zn_encode_field", [vp, vp, sz, sz, C.POINTER(sz)])
        self.stage_decode_input = bind(lib, "zn_stage_field_decode", [vp, vp, sz])
        self.decode_field = bind(lib, "zn_decode_staged_field", [vp, sz, vp, sz, sz])
        self.workers = bind(lib, "zn_last_encode_workers", [], C.c_uint)
        self.cuda_built = bind(lib, "zn_cuda_built", [])
        self.cuda_available = bind(lib, "zn_cuda_available", [])

    def check_backend(self, backend):
        if backend == "cuda":
            if not self.cuda_built():
                raise ValueError("ZFP CUDA requires a build configured with ZN_WITH_CUDA=ON")
            if not self.cuda_available():
                raise ValueError("ZFP CUDA requires an available device and a compatible NVIDIA driver")

    def _context(self, dtype, rows, columns, mode, parameter, backend, threads=1, chunk_size=0,
                 field_shape=None, field_strides=None):
        shape = tuple(field_shape) if field_shape else ((rows,) if columns == 1 else (columns, rows))
        dims = len(shape)
        opts = Options(EXECUTION_CODES[backend], threads, chunk_size)
        if field_strides is not None:
            opts.stride[:dims] = field_strides
        ctx = C.c_void_p()
        extents = (*shape, *((1,) * (4 - dims)))
        if mode == "expert":
            cfg = Config(TYPE_CODES[dtype], dims, extents, EXPERT_MODE, 0)
            settings = ExpertParams(*(parameter[k] for k in EXPERT_KEYS))
            rc = self.create_expert(C.byref(cfg), C.byref(settings), C.byref(opts), C.byref(ctx))
        else:
            cfg = Config(TYPE_CODES[dtype], dims, extents, MODE_CODES[mode], parameter)
            rc = self.create(C.byref(cfg), C.byref(opts), C.byref(ctx))
        require_success(rc, "ZFP context creation")
        return ctx

    def encode(self, raw, dtype, rows, columns, mode, parameter, threads=1, chunk_size=0, *,
               backend=None, field_shape=None, field_strides=None, field_span_bytes=None, field_origin=0):
        backend = backend or ("openmp" if threads > 1 else "serial")
        ctx = self._context(dtype, rows, columns, mode, parameter, backend, threads, chunk_size,
                            field_shape, field_strides)
        try:
            used = C.c_size_t()
            stage = None
            backing, span = raw, len(raw)
            if field_strides is not None:
                shape = field_shape or ([rows] if columns == 1 else [columns, rows])
                if needs_field_staging(shape, field_strides):
                    def stage_field():
                        dst = C.create_string_buffer(field_span_bytes)
                        require_success(self.prepare_field(ctx, raw, len(raw), dst, field_span_bytes, field_origin),
                                        "ZFP field layout preparation")
                        return dst
                    backing, stage = measure(stage_field)
                    span = field_span_bytes
            rc, timing = measure(self.encode_field, ctx, backing, span, field_origin, C.byref(used))
            require_success(rc, "ZFP encode")
            size = used.value
            frame, packed = measure(_pack_field, self.data(ctx), size, dtype, mode, parameter, rows, columns, field_shape)
            name = "zfp_copy_encoded_frame" if mode == "expert" else "zfp_frame_pack"
            return BufferResult(frame, timing, self.capacity(ctx),
                                {"workers": self.workers(), "backend": backend, "native_payload_bytes": size,
                                 "field_prepare": stage,
                                 "adapter_stages": ((name, packed, size, len(frame), 2 * len(frame) - size),)})
        finally:
            self.destroy(ctx)

    def _field_header(self, frame):
        field_shape = None
        if frame.startswith(b"zfp"):
            cfg, expert = Config(), ExpertParams()
            rc = self.read_expert(frame, len(frame), C.byref(cfg), C.byref(expert))
            require_success(rc, "ZFP expert header")
            dtype = next((k for k, v in TYPE_CODES.items() if v == cfg.type), None)
            field_shape = tuple(cfg.size[:cfg.dims])
            mode, rows, columns, offset = "expert", math.prod(field_shape), 1, 0
            parameter = {key: getattr(expert, key) for key in EXPERT_KEYS}
        else:
            magic = frame[:3]
            offset = {b"ZP1": 21, b"ZP2": 29, b"ZPN": 5 + SHAPED_HEADER.size}.get(magic)
            if offset is None or len(frame) <= offset:
                raise ValueError("invalid ZFP frame")
            dtype = next((k for k, v in TYPE_CODES.items() if v == frame[3]), None)
            mode = MODE_NAMES.get(frame[4])
            if magic == b"ZPN":
                parameter, rows, columns, dims = SHAPED_HEADER.unpack_from(frame, 5)
                if not 1 <= dims <= 4 or len(frame) <= offset + dims * 8:
                    raise ValueError("invalid ZFP field shape")
                field_shape = struct.unpack_from(f"<{dims}Q", frame, offset)
                if math.prod(field_shape) != rows * columns:
                    raise ValueError("ZFP field shape does not match the window")
                offset += dims * 8
            else:
                parameter, rows = FIELD_HEADER.unpack_from(frame, 5)
                columns = struct.unpack_from("<Q", frame, 21)[0] if magic == b"ZP2" else 1
        if dtype is None or mode is None or not rows or not columns:
            raise ValueError("invalid ZFP frame metadata")
        return dtype, rows, columns, mode, parameter, field_shape, *_borrow(frame, offset)

    def decode(self, frame, *, backend="serial"):
        (dtype, rows, columns, mode, parameter, field_shape, source, size), framing = measure(self._field_header, frame)
        ctx = self._context(dtype, rows, columns, mode, parameter, backend, field_shape=field_shape)
        try:
            out = C.create_string_buffer(rows * columns * struct.calcsize(PACK_CODES[dtype]))
            capacity = self.capacity(ctx)
            rc, staged = measure(self.stage_decode_input, ctx, source, size)
            require_success(rc, "ZFP field input preparation")
            rc, timing = measure(self.decode_field, ctx, size, out, len(out), 0)
            require_success(rc, "ZFP decode")
            data, copied = measure(C.string_at, out, len(out))
            return BufferResult(data, timing, len(out), {"dtype": dtype, "rows": rows, "columns": columns,
                                "mode": mode, "parameter": parameter, "backend": backend, "field_shape": field_shape,
                                "native_payload_bytes": size,
                                "adapter_stages": (("zfp_frame_unpack", framing, len(frame), size, 0),
                                                   ("zfp_stage_field_input", staged, size, capacity, 0),
                                                   ("zfp_copy_output", copied, len(out), len(out), len(out)))})
        finally:
            self.destroy(ctx)


def encode(raw, root, dtype, rows, mode="reversible", parameter=0.0):
    return Zfp(root).encode(raw, dtype, rows, 1, mode, parameter).data


def decode(frame, root):
    decoded = (Array(root) if frame.startswith((b"ZPA1", b"ZPA2")) else Zfp(root)).decode(frame)
    return decoded.data, *(decoded.options[key] for key in ("dtype", "rows", "mode", "parameter"))
