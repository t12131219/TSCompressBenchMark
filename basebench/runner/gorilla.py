from __future__ import annotations

import ctypes as C
import struct

from ..metrics.stages import adapter_stage
from .native import bind, int_option, library, measure, require_success


VALUE_FORMATS = {"7": "GOV1", "8": "X2V1"}


class ValueChunk:
    def __init__(self, root, selection):
        prefix = "gorilla" if selection == "7" else "xor2"
        lib = library(root, f"gorilla{'-xor2' if selection == '8' else ''}-native", f"libbasebench_{prefix}.so")
        ptr, size = C.c_void_p, C.c_size_t
        self.compress = bind(lib, "bb_values_encode", [ptr, size, ptr, size, C.POINTER(size)])
        self.decompress = bind(lib, "bb_values_decode", [ptr, size, size, ptr])

    def encode(self, values, rows, copies):
        capacity = 6 + ((64 + (rows - 1) * 78 + 7) // 8 if rows else 0)
        buffer = C.create_string_buffer(capacity)
        used = C.c_size_t()
        status, timing = measure(self.compress, values, rows, buffer, capacity, C.byref(used))
        require_success(status, "Gorilla only-V encode")
        wire, copied = measure(C.string_at, buffer, used.value)
        copies.append((copied, used.value))
        return wire, timing

    def decode(self, wire, rows, copies):
        buffer = C.create_string_buffer(rows * 8)
        status, timing = measure(self.decompress, wire, len(wire), rows, buffer)
        require_success(status, "Gorilla only-V decode")
        restored, copied = measure(C.string_at, buffer, rows * 8)
        copies.append((copied, rows * 8))
        return restored, timing


def options(params, timestamps, start_axis):
    operation = params.get("operation", "batch")
    if operation not in ("batch", "resume-seek"):
        raise ValueError("Gorilla operation must be batch or resume-seek")
    result = {"operation": operation, "timestamp_unit": "unix_ms", "start_timestamp": start_axis is not None}
    if operation == "resume-seek":
        rows = len(timestamps) // 8
        if rows < 2:
            raise ValueError("Gorilla resume-seek requires at least two rows")
        split = int_option(params, "split_row", rows // 2, 1, rows - 1)
        axis = [t for t, in struct.iter_unpack("<q", timestamps)]
        if any(right < left for left, right in zip(axis, axis[1:])):
            raise ValueError("Gorilla resume-seek requires nondecreasing timestamps")
        result["split_row"] = split
        if "seek_unix_ms" in params:
            if "seek_row" in params:
                raise ValueError("seek_unix_ms and seek_row are mutually exclusive")
            targets = params["seek_unix_ms"]
            if (not isinstance(targets, list) or not targets or
                    any(type(t) is not int or not -(1 << 63) <= t < (1 << 63) for t in targets)):
                raise ValueError("seek_unix_ms must be a nonempty list of int64 Unix-millisecond timestamps")
            result["seek_unix_ms"] = targets
        else:
            result["seek_row"] = int_option(params, "seek_row", split, 0, rows - 1)
    elif {"split_row", "seek_row", "seek_unix_ms"} & params.keys():
        raise ValueError("split_row, seek_row and seek_unix_ms require Gorilla operation=resume-seek")
    return result


def output_copy_stage(direction, rounds):
    size = rounds[-1][1]
    return adapter_stage('gorilla_copy_frame' if direction == 'forward' else 'gorilla_copy_columns', direction,
                         ((t.wall_ns, t.cpu_ns, n, n, n) for t, n in rounds),
                         copied_bytes=size, in_place=False)


class Gorilla:
    def __init__(self, root, xor2=False):
        self.xor2 = xor2
        prefix, implementation = ("xor2", "x2") if xor2 else ("gorilla", "g")
        lib = library(root, f"gorilla{'-xor2' if xor2 else ''}-native", f"libbasebench_{prefix}.so")
        ptr, size = C.c_void_p, C.c_size_t
        ptr_p, size_p, ns_p = C.POINTER(ptr), C.POINTER(size), C.POINTER(C.c_uint64)
        timings = [ns_p, ns_p, ns_p, ns_p, size_p]
        self.compress = bind(lib, f"bb_{prefix}_encode", [ptr, ptr, *([ptr] if xor2 else []),
                              size, size, size_p, ptr_p, size_p, *timings])
        self._append_saved = bind(lib, f"bb_{prefix}_append_saved", [ptr, size, ptr, ptr,
                                  *([ptr] if xor2 else []), size, ptr_p, size_p, *timings])
        self._error = bind(lib, f"{implementation}_strerror", [C.c_int], C.c_char_p)
        self.decompress = bind(lib, f"bb_{prefix}_decode", [ptr, size, size, ptr_p, ptr_p,
                                *([ptr_p] if xor2 else []), *timings])
        self.free = bind(lib, f"bb_{prefix}_free", [ptr], None)
        self.buffer_free = bind(lib, f"bb_{prefix}_buffer_free", [ptr], None)
        self.iterator = bind(lib, f"{implementation}_iterator_create", [ptr, size, size, ptr_p])
        self.iterator_seek = bind(lib, f"{implementation}_iterator_seek", [ptr, C.c_int64, ptr, C.POINTER(C.c_int)])
        self.iterator_free = bind(lib, f"{implementation}_iterator_destroy", [ptr], None)

    def encode(self, timestamps, values, rows, start_axis=None, split=0, *, copies=None):
        frame, size, prefix = C.c_void_p(), C.c_size_t(), C.c_size_t()
        timings = tuple(C.c_uint64() for _ in range(4)) + (C.c_size_t(),)
        clocks = (start_axis,) if self.xor2 else ()
        status = self.compress(timestamps, values, *clocks, rows, split, C.byref(prefix), C.byref(frame),
                               C.byref(size), *(C.byref(t) for t in timings))
        require_success(status, "Gorilla encode")
        try:
            packed, copied = measure(C.string_at, frame, size.value)
            if copies is not None:
                copies.append((copied, len(packed)))
            return packed, *(t.value for t in timings), prefix.value
        finally:
            self.buffer_free(frame)

    def append_saved(self, frame, timestamps, values, rows, start_axis):
        encoded, size = C.c_void_p(), C.c_size_t()
        timings = tuple(C.c_uint64() for _ in range(4)) + (C.c_size_t(),)
        clocks = (start_axis,) if self.xor2 else ()
        status = self._append_saved(frame, len(frame), timestamps, values, *clocks, rows,
                                    C.byref(encoded), C.byref(size), *(C.byref(t) for t in timings))
        if status:
            raise RuntimeError(f"Gorilla append saved chunk: {self._error(status).decode()}")
        try:
            wire, copied = measure(C.string_at, encoded, size.value)
            return wire, *(t.value for t in timings), copied
        finally:
            self.buffer_free(encoded)

    def decode(self, frame, rows, with_start_axis=False, *, copies=None):
        timestamps, values, start_axis = C.c_void_p(), C.c_void_p(), C.c_void_p()
        timings = tuple(C.c_uint64() for _ in range(4)) + (C.c_size_t(),)
        clocks = ((C.byref(start_axis) if with_start_axis else None),) if self.xor2 else ()
        status = self.decompress(frame, len(frame), rows, C.byref(timestamps), C.byref(values),
                                 *clocks, *(C.byref(t) for t in timings))
        require_success(status, "Gorilla decode")
        try:
            columns, copied = measure(lambda: (C.string_at(timestamps, rows * 8), C.string_at(values, rows * 8),
                                               C.string_at(start_axis, rows * 8) if with_start_axis else None))
            if copies is not None:
                copies.append((copied, rows * (24 if with_start_axis else 16)))
            return (*columns, *(t.value for t in timings))
        finally:
            for pointer in (timestamps, values, start_axis):
                self.free(pointer)

    def seek_many(self, frame, rows, targets):
        iterator = C.c_void_p()
        source = C.c_char_p(frame)
        require_success(self.iterator(source, len(frame), rows, C.byref(iterator)), "Gorilla iterator")
        try:
            found = C.create_string_buffer(24 if self.xor2 else 16)
            present = C.c_int()
            results = []
            for target in targets:
                status, timing = measure(self.iterator_seek, iterator, target, found, C.byref(present))
                require_success(status, "Gorilla seek")
                results.append((found.raw if present.value else None, timing))
            return results
        finally:
            self.iterator_free(iterator)
