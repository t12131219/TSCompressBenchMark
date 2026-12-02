from __future__ import annotations

import ctypes as C
from dataclasses import dataclass

from .delivery import Layout as TableLayout
from .native import Timing, bind, library, measure


@dataclass(frozen=True)
class LayoutTiming(Timing):
    vector_bytes: int


class Layout(TableLayout):
    def __init__(self, root, requested='auto'):
        super().__init__(root, requested)
        lib = library(root, "layout", "libbasebench_layout.so")
        axis_args = [C.c_void_p, C.c_size_t, C.c_void_p, C.c_int64]
        self._coordinates = bind(lib, "bb_piecewise_coordinates", axis_args, None)
        self._timestamps = bind(lib, "bb_piecewise_timestamps", axis_args, None)

    def extract_column(self, raw, rows, stride, width, offset):
        def extract():
            output = C.create_string_buffer(rows * width)
            source = C.cast(raw, C.c_void_p).value
            vector = self.column(source + offset, output, rows, stride, width, self.simd)
            return output.raw, vector
        return measure(extract)

    def _transpose(self, raw, rows, columns, width, reverse):
        stride, lane_bytes = columns * width, rows * width
        output = C.create_string_buffer(rows * stride)
        source = C.cast(raw, C.c_void_p).value
        vector = 0
        if reverse:
            for col in range(0, columns - 1, 2):
                vector += self.pair(source + col * lane_bytes, source + (col + 1) * lane_bytes,
                                    C.byref(output, col * width), rows, stride, width, self.simd)
            if columns % 2:
                col = columns - 1
                self.insert(source + col * lane_bytes, C.byref(output, col * width), rows, stride, width)
        else:
            for col in range(columns):
                vector += self.column(source + col * width, C.byref(output, col * lane_bytes),
                                      rows, stride, width, self.simd)
        return output, vector

    def convert(self, raw, rows, columns, width, *, reverse=False):
        if rows <= 1 or columns <= 1:
            return raw, None
        count = rows * columns * width
        (output, vector), timing = measure(self._transpose, raw, rows, columns, width, reverse)
        return output, (LayoutTiming(timing.wall_ns, timing.cpu_ns, vector), count, count, count)

    def piecewise_coordinates(self, rows, timestamps, origin):
        def convert():
            x = (C.c_double * rows)()
            self._coordinates(timestamps, rows, x, origin)
            return x
        value, timing = measure(convert)
        return value, LayoutTiming(timing.wall_ns, timing.cpu_ns, 0)

    def split_piecewise_columns(self, values, rows, x):
        size = rows * 8
        output, vector = self._transpose(values, rows, 2, 8, False)
        address = C.addressof(output)
        return (C.string_at(address + x * size, size), C.string_at(address + (1 - x) * size, size)), vector

    def piecewise_timestamps(self, rows, x, origin):
        def convert():
            timestamps = C.create_string_buffer(rows * 8)
            self._timestamps(x, rows, timestamps, origin)
            return timestamps.raw
        value, timing = measure(convert)
        return value, LayoutTiming(timing.wall_ns, timing.cpu_ns, 0)
