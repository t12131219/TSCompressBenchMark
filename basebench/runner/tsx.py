from __future__ import annotations

import ctypes as C
import struct
from typing import NamedTuple

from ..inputs.assessment import SourceInputReject
from .native import Timing, bind, int_option, library, measure, require_success

CODECS = {"17": "TSXor"}
HEADER = struct.Struct("<4sBBBQ")
NATIVE_DIMENSIONS = struct.Struct("<QQ")
MAX_INLINE_COLUMNS = 255
MAX_COLUMNS = 2**31 - 1
WINDOW = 127
FIRST_DELTA_END = (1 << 14) - 1


class Stage(NamedTuple):
    name: str
    timing: Timing
    source: int
    produced: int
    allocated: int
    copied: int
    scope: str = "adapter"


class OnlineTimings(C.Structure):
    _fields_ = [("append_ns", C.c_uint64), ("finish_ns", C.c_uint64)]


def options(params, columns, timestamps, *, allow_only_v=False):
    operation = params.get("operation", "batch")
    if operation not in ("batch", "online"):
        raise ValueError("TSXor operation must be batch or online")
    int_option(params, "window", WINDOW, WINDOW, WINDOW)
    if not 1 <= columns <= MAX_COLUMNS:
        raise ValueError(f"TSXor requires between 1 and {MAX_COLUMNS} value columns")
    if timestamps is None:
        if not allow_only_v:
            raise SourceInputReject("TSXor requires one timestamp per input row")
        if "block_timestamp" in params or operation != "batch":
            raise SourceInputReject("TSXor only-V supports batch; block_timestamp and online require a time axis")
        return {"format": "TSV1", "window": WINDOW, "columns": columns, "operation": operation,
                "first_output": "finish", "timestamp": False, "block_timestamp": None, "native_time_unit": None}
    block_timestamp = None
    if "block_timestamp" in params:
        block_timestamp = int_option(params, "block_timestamp", None, -(2**63), 2**63 - 1)
    previous = delta = None
    for (millis,) in struct.iter_unpack("<q", timestamps):
        seconds, remainder = divmod(millis, 1000)
        if remainder or not seconds:
            raise SourceInputReject("TSXor requires nonzero timestamps at exact Unix seconds")
        if previous is None:
            if block_timestamp is None:
                block_timestamp = seconds
            delta = seconds - block_timestamp
            if not 0 <= delta < 2**32 or delta == FIRST_DELTA_END:
                raise SourceInputReject("TSXor first timestamp delta must be uint32 and must not equal 16383")
        else:
            step = seconds - previous
            second_difference = step - delta
            if not -(2**31 - 1) <= second_difference <= 2**31 - 1:
                raise SourceInputReject("TSXor timestamp delta-of-delta is outside the native format range")
            delta = step
        previous = seconds
    return {"format": "TSX2", "window": WINDOW, "columns": columns, "operation": operation,
            "first_output": "finish",
            "timestamp": True, "block_timestamp": block_timestamp,
            "native_time_unit": "unix_s"}


class Tsx:
    def __init__(self, root):
        lib = library(root, "tsx-native", "libbasebench_tsx.so")
        size, ptr = C.c_size_t, C.c_void_p
        size_ptr = C.POINTER(size)
        self.bound = bind(lib, "tsx_bound", [size, size], size)
        encode_args = [ptr, ptr, size, size, C.c_int64, ptr, size, size_ptr]
        self.compress = bind(lib, "tsx_c_encode", encode_args)
        self.compress_online = bind(lib, "tsx_encode_online", [*encode_args, C.POINTER(OnlineTimings)])
        self.decompress = bind(lib, "tsx_c_decode", [ptr, size, ptr, ptr, size, size_ptr, size_ptr])
        self.compress_values = bind(lib, "tsx_encode_values", [ptr, size, size, ptr, size, size_ptr])
        self.decompress_values = bind(lib, "tsx_decode_values", [ptr, size, ptr, size, size])
        self.seconds = bind(lib, "tsx_axis_to_seconds", [ptr, size, ptr])
        self.millis = bind(lib, "tsx_axis_to_milliseconds", [ptr, size, ptr])

    def encode(self, values, timestamps, rows, columns, block_timestamp, online=None):
        if timestamps is None:
            raise SourceInputReject("TSXor requires one timestamp per input row")
        axis, timing = measure(self._convert_axis, self.seconds, timestamps, rows, len(timestamps))
        stages = [Stage("unix_ms_to_unix_s", timing, len(timestamps), len(axis), len(axis), 0)]
        (out, capacity), timing = measure(self._encode_buffer, rows, columns)
        stages.append(Stage("tsx_allocate_encoded_buffer", timing, 0, len(out), len(out), 0))
        used = C.c_size_t()
        compress = self.compress if online is None else self.compress_online
        args = (values, axis, rows, columns, block_timestamp,
                C.byref(out, HEADER.size), capacity, C.byref(used))
        if online is not None:
            args += (C.byref(online),)
        status, native = measure(compress, *args)
        require_success(status, "TSXor encode")
        frame, timing = measure(self._pack_frame, out, used.value, columns, rows)
        stages.append(Stage("tsx_frame_pack", timing, used.value, len(frame), len(frame), len(frame), "framing"))
        return frame, native, stages

    def encode_values(self, values, rows, columns):
        (out, capacity), elapsed = measure(self._encode_buffer, rows, columns)
        stages = [Stage("tsx_allocate_encoded_buffer", elapsed, 0, len(out), len(out), 0)]
        used = C.c_size_t()
        status, elapsed = measure(self.compress_values, values, rows, columns, C.byref(out, HEADER.size),
                                  capacity, C.byref(used))
        require_success(status, "TSXor only-V encode")
        frame, packed = measure(self._pack_frame, out, used.value, columns, rows, b"TSV1")
        stages.append(Stage("tsx_frame_pack", packed, used.value, len(frame), len(frame), len(frame), "framing"))
        return frame, elapsed, stages

    def decode_values(self, frame, rows, columns):
        def payload():
            if len(frame) < HEADER.size or HEADER.unpack_from(frame) != (b"TSV1", 1, WINDOW,
                    columns if columns <= MAX_INLINE_COLUMNS else 0, rows):
                raise ValueError("invalid TSXor only-V frame")
            return C.cast(C.c_char_p(frame), C.c_void_p).value + HEADER.size, len(frame) - HEADER.size

        (ptr, length), unpacked = measure(payload)
        stages = [Stage("tsx_frame_unpack", unpacked, len(frame), length, 0, 0, "framing")]
        size = rows * columns * 8
        result, allocated = measure(C.create_string_buffer, size)
        stages.append(Stage("tsx_allocate_decoded_buffers", allocated, 0, size, size, 0))
        status, native = measure(self.decompress_values, ptr, length, result, rows, columns)
        require_success(status, "TSXor only-V decode")
        data, copied = measure(C.string_at, result, size)
        stages.append(Stage("tsx_copy_output", copied, size, size, size, size))
        return data, None, native, stages

    def _encode_buffer(self, rows, columns):
        capacity = self.bound(rows, columns)
        if capacity <= 0:
            raise ValueError("TSXor encode has no supported buffer size for this input")
        return C.create_string_buffer(HEADER.size + capacity), capacity

    @staticmethod
    def _decode_buffers(rows, columns):
        output = C.create_string_buffer(rows * columns * 8)
        seconds = C.create_string_buffer(rows * 8)
        return output, seconds

    @staticmethod
    def _convert_axis(convert, source, rows, size):
        target = C.create_string_buffer(size)
        require_success(convert(source, rows, target), "TSXor timestamp conversion")
        return target

    @staticmethod
    def _pack_frame(out, used, columns, rows, magic=b"TSX2"):
        HEADER.pack_into(out, 0, magic, 1, WINDOW,
                         columns if columns <= MAX_INLINE_COLUMNS else 0, rows)
        return C.string_at(out, HEADER.size + used)

    @staticmethod
    def _frame_payload(frame, rows, columns):
        if len(frame) < HEADER.size + NATIVE_DIMENSIONS.size:
            raise ValueError("invalid TSXor frame")
        magic, mode, window, stored_cols, stored_rows = HEADER.unpack_from(frame)
        if magic != b"TSX2" or (mode, window) != (1, WINDOW):
            raise ValueError("invalid TSXor frame")
        inline_columns = columns if columns <= MAX_INLINE_COLUMNS else 0
        if (stored_rows, stored_cols) != (rows, inline_columns):
            raise ValueError("TSXor dimensions differ")
        # Wide frames use the native column count instead of the one-byte TSX2 field.
        if NATIVE_DIMENSIONS.unpack_from(frame, HEADER.size) != (rows, columns):
            raise ValueError("TSXor native payload dimensions differ")
        # The caller holds the immutable frame until the native read returns.
        address = C.cast(C.c_char_p(frame), C.c_void_p).value
        return address + HEADER.size, len(frame) - HEADER.size

    def decode(self, frame, rows, columns):
        (payload, payload_size), timing = measure(self._frame_payload, frame, rows, columns)
        stages = [Stage("tsx_frame_unpack", timing, len(frame), payload_size, 0, 0, "framing")]
        (output, seconds), timing = measure(self._decode_buffers, rows, columns)
        size = len(output) + len(seconds)
        stages.append(Stage("tsx_allocate_decoded_buffers", timing, 0, size, size, 0))
        recovered_rows, recovered_cols = C.c_size_t(), C.c_size_t()
        status, native = measure(self.decompress, payload, payload_size,
                                 output, seconds, rows * columns, C.byref(recovered_rows),
                                 C.byref(recovered_cols))
        require_success(status, "TSXor decode")
        millis, timing = measure(self._convert_axis, self.millis, seconds, rows, len(seconds))
        stages.append(Stage("unix_s_to_unix_ms", timing, len(seconds), len(millis), len(millis), 0))
        (values, axis), timing = measure(self._copy_output, output, millis)
        size = len(values) + len(axis)
        stages.append(Stage("tsx_copy_output", timing, size, size, size, size))
        return values, axis, native, stages

    @staticmethod
    def _copy_output(values, axis):
        return values.raw, axis.raw


def encode(raw, timestamps, root, rows, columns, *, block_timestamp=None):
    if block_timestamp is None and timestamps is not None:
        block_timestamp = struct.unpack_from("<q", timestamps)[0] // 1000
    return Tsx(root).encode(raw, timestamps, rows, columns, block_timestamp)[0]


def decode(frame, root, rows, columns):
    values, timestamps, _, _ = Tsx(root).decode(frame, rows, columns)
    return values, timestamps
