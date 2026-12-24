from __future__ import annotations

import ctypes as C
from .native import BufferResult, bind, configured_field_shape, int_option, library, measure

CODECS = {"90": "FPZIP"}
MAX_AXIS = (1 << (8 * C.sizeof(C.c_int) - 1)) - 1
TYPE_CODES = {"float32": 0, "float64": 1}


def options(dtype, params):
    unknown = params.keys() - {"prec", "operation", "backend", "field_shape"}
    if unknown:
        raise ValueError(f"unknown FPZIP parameters: {', '.join(sorted(unknown))}")
    if params.get("operation", "batch") != "batch":
        raise ValueError("FPZIP operation must be batch")
    prec = int_option(params, "prec", 0, 0, 32 if dtype == "float32" else 64)
    if prec and (prec < 2 or (dtype == "float64" and (prec < 4 or prec % 2))):
        raise ValueError("FPZIP precision must be 0 or 2..32 for float32, or 0 or an even number in 4..64 for float64")
    return {"format": "fpzip", "operation": "batch", "prec": prec, "numerical_quality": prec > 0}


def _dimensions(rows, columns, field_shape):
    if field_shape is not None:
        shape = tuple(configured_field_shape({"field_shape": field_shape}, rows, columns,
                                             "FPZIP", maximum=MAX_AXIS))
    else:
        shape = (rows,) if columns == 1 else (columns, rows)
    if any(not 1 <= n <= MAX_AXIS for n in shape):
        raise ValueError("FPZIP axis length is out of range")
    return shape + (1,) * (3 - len(shape))


class Codec:
    def __init__(self, root):
        lib = library(root, "fpzip-fxrz-native", "libtscb_fpzip_fxrz.so")
        p, i, s = C.c_void_p, C.c_int, C.c_size_t
        self._encode = bind(lib, "fpzip_fxrz_encode", [p, i, i, i, i, i, C.POINTER(p), C.POINTER(s)])
        self._decode = bind(lib, "fpzip_fxrz_decode", [p, s, i, i, i, i, C.POINTER(p)])
        self._free = bind(lib, "fpzip_fxrz_free", [p], None)

    def encode(self, values, dtype, rows, columns, prec=0, *, field_shape=None):
        if len(values) != rows * columns * (4 if dtype == "float32" else 8):
            raise ValueError("FPZIP input size does not match its shape")
        dims = _dimensions(rows, columns, field_shape)
        out, size = C.c_void_p(), C.c_size_t()
        status, timing = measure(self._encode, values, TYPE_CODES[dtype], *dims, prec, C.byref(out), C.byref(size))
        if status:
            raise ValueError(f"FPZIP encode failed ({status})")
        try:
            data, copied = measure(C.string_at, out, size.value)
        finally:
            self._free(out)
        return BufferResult(data, timing, None, {"adapter_stages": (("fpzip_copy_encoded", copied, size.value, size.value, size.value),)})

    def decode(self, frame, dtype, rows, columns, *, field_shape=None):
        dims = _dimensions(rows, columns, field_shape)
        out = C.c_void_p()
        status, timing = measure(self._decode, frame, len(frame), TYPE_CODES[dtype], *dims, C.byref(out))
        if status:
            raise ValueError(f"FPZIP decode failed ({status})")
        size = rows * columns * (4 if dtype == "float32" else 8)
        try:
            data, copied = measure(C.string_at, out, size)
        finally:
            self._free(out)
        return BufferResult(data, timing, size, {"adapter_stages": (("fpzip_copy_decoded", copied, size, size, size),)})
