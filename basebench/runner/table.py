from __future__ import annotations

import ctypes as C

from .native import bind, library, measure


class Layout:
    def __init__(self, root):
        lib = library(root, "layout", "libbasebench_layout.so")
        self.transpose = bind(lib, "bb_transpose", [C.c_void_p] * 2 + [C.c_size_t] * 3, None)
        axis_args = [C.c_void_p, C.c_size_t, C.c_void_p, C.c_int64]
        self._coordinates = bind(lib, "bb_piecewise_coordinates", axis_args, None)
        self._timestamps = bind(lib, "bb_piecewise_timestamps", axis_args, None)

    def convert(self, raw, rows, columns, width):
        if rows <= 1 or columns <= 1:
            return raw, None
        count = rows * columns * width
        def transpose():
            output = C.create_string_buffer(count)
            self.transpose(raw, output, rows, columns, width)
            return output

        output, timing = measure(transpose)
        return output, (timing, count, count, count)

    def piecewise_coordinates(self, rows, timestamps, origin):
        def convert():
            x = (C.c_double * rows)()
            self._coordinates(timestamps, rows, x, origin)
            return x
        return measure(convert)

    def split_piecewise_columns(self, values, rows, x):
        size = rows * 8
        output = C.create_string_buffer(size * 2)
        self.transpose(values, output, rows, 2, 8)
        address = C.addressof(output)
        return C.string_at(address + x * size, size), C.string_at(address + (1 - x) * size, size)

    def piecewise_timestamps(self, rows, x, origin):
        def convert():
            timestamps = C.create_string_buffer(rows * 8)
            self._timestamps(x, rows, timestamps, origin)
            return timestamps.raw
        return measure(convert)
