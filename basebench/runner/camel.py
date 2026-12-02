from __future__ import annotations

import ctypes as C
import math
import struct

from ..inputs.assessment import SourceInputReject
from .native import BufferResult, bind, int_option, library, measure

CODECS = {"89": "Camel"}
MAGIC = b"CML1"
HEADER = struct.Struct("<4sQI")
FRAME_PACK = "camel_frame_pack"
FRAME_UNPACK = "camel_frame_unpack"
ENCODE_COPY = "camel_copy_encoded_payload"
DECODE_COPY = "camel_copy_decoded_values"
INT32_MAX = (1 << 31) - 1


def options(params, values):
    unknown = params.keys() - {"operation", "block_values", "backend"}
    if unknown:
        raise ValueError(f"unknown Camel parameters: {', '.join(sorted(unknown))}")
    if params.get("operation", "batch") != "batch":
        raise ValueError("Camel operation must be batch")
    block = int_option(params, "block_values", 1000, 1, (1 << 32) - 1)
    if not values:
        raise SourceInputReject("Camel requires at least one value")
    stored = 0
    for i, (value,) in enumerate(struct.iter_unpack("<d", values)):
        if not math.isfinite(value) or abs(value) > INT32_MAX:
            raise SourceInputReject(f"Camel row {i + 1} requires a finite value with magnitude <= INT32_MAX")
        integer = int(value)
        if i % block and abs(integer - stored) >= 65536:
            raise SourceInputReject(f"Camel row {i + 1} has an integer delta with magnitude >= 65536")
        stored = integer
    return {"format": MAGIC.decode(), "operation": "batch", "block_values": block,
            "first_output": "block end", "numerical_quality": True}


def _require_success(status):
    if status == 5:
        raise MemoryError("Camel buffer allocation failed")
    if status:
        message = {2: "Camel requires finite values with magnitude <= INT32_MAX",
                   3: "Camel integer delta has magnitude >= 65536",
                   4: "invalid Camel payload"}
        raise ValueError(message.get(status, "invalid Camel arguments"))


def _pack(payload, count, block_size):
    return HEADER.pack(MAGIC, count, block_size) + payload


def _unpack(frame, rows):
    if len(frame) < HEADER.size:
        raise ValueError("truncated Camel frame header")
    magic, count, block_size = HEADER.unpack_from(frame)
    if magic != MAGIC or not block_size or count != rows:
        raise ValueError("invalid Camel frame header")
    return frame[HEADER.size:], block_size


class Codec:
    def __init__(self, root):
        lib = library(root, "camel-native", "libbasebench_camel.so")
        pointer, size = C.c_void_p, C.c_size_t
        self._encode = bind(lib, "camel_encode_f64", [pointer, size, size, C.POINTER(pointer), C.POINTER(size)])
        self._decode = bind(lib, "camel_decode_f64", [pointer, size, size, size, C.POINTER(pointer)])
        self._free = bind(lib, "camel_free", [pointer], None)

    def encode(self, values, rows, block_size):
        if len(values) != rows * 8:
            raise ValueError("Camel input size differs from its row count")
        int_option({"block_values": block_size}, "block_values", 1000, 1, (1 << 32) - 1)
        out, size = C.c_void_p(), C.c_size_t()
        status, timing = measure(self._encode, values, rows, block_size, C.byref(out), C.byref(size))
        _require_success(status)
        try:
            payload, copied = measure(C.string_at, out, size.value)
        finally:
            self._free(out)
        frame, packed = measure(_pack, payload, rows, block_size)
        return BufferResult(frame, timing, None, {"payload_bytes": size.value, "adapter_stages": (
            (ENCODE_COPY, copied, size.value, size.value, size.value),
            (FRAME_PACK, packed, size.value, len(frame), len(frame)),
        )})

    def decode(self, frame, rows):
        (payload, block_size), unpacked = measure(_unpack, frame, rows)
        out = C.c_void_p()
        status, timing = measure(self._decode, payload, len(payload), rows, block_size, C.byref(out))
        _require_success(status)
        size = 8 * rows
        try:
            values, copied = measure(C.string_at, out, size)
        finally:
            self._free(out)
        return BufferResult(values, timing, size, {"blocks": (rows + block_size - 1) // block_size,
            "payload_bytes": len(payload), "adapter_stages": (
                (FRAME_UNPACK, unpacked, len(frame), len(payload), len(payload)),
                (DECODE_COPY, copied, size, size, size),
            )})
