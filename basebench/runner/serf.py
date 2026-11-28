from __future__ import annotations

import ctypes as C
import math
import struct
from contextlib import contextmanager
from dataclasses import dataclass, field

from basebench.metrics.stages import adapter_stage

from .native import Timing, bind, float_option, int_option, library, measure

CODECS = {"12": "Serf-XOR", "13": "Serf-Qt"}
WIDTHS = {"float32": 4, "float64": 8}
MAX_BLOCK = 65535
QT_BLOCK_ROWS = struct.Struct(">H")
HEADERS = {"12": (b"SFX1", struct.Struct("<dIQqI")), "13": (b"SQT1", struct.Struct("<dQI"))}


def address(data):
    return C.cast(C.c_char_p(data), C.c_void_p).value


class QtConfig(C.Structure):
    _fields_ = [("width", C.c_uint), ("epsilon", C.c_double)]


class XorConfig(C.Structure):
    _fields_ = QtConfig._fields_ + [("window", C.c_uint), ("adjustment", C.c_long)]


def options(selection, dtype, params):
    fields = {"epsilon", "append_values", "block_values"}
    if selection == "12":
        fields.update(("window", "adjustment"))
    if unknown := params.keys() - fields:
        raise ValueError(f"unknown {CODECS[selection]} parameters: {', '.join(sorted(unknown))}")
    result = {"format": HEADERS[selection][0].decode(),
              "epsilon": float_option(params, "epsilon", 0.001, positive=True)}
    if selection == "12":
        adjustment = int_option(params, "adjustment", 0, -(1 << 63), (1 << 63) - 1)
        if dtype == "float32" and adjustment:
            raise ValueError("Serf-XOR adjustment is supported only for float64")
        result.update(window=int_option(params, "window", 4096, 1, MAX_BLOCK), adjustment=adjustment)
    result["block_values"] = int_option(params, "block_values", MAX_BLOCK, 1, MAX_BLOCK)
    if "append_values" in params:
        result["append_values"] = int_option(params, "append_values", None, 1, MAX_BLOCK)
    return result


@dataclass
class Measurement:
    native: Timing = Timing(0, 0)
    native_calls: int = 0
    stages: dict = field(default_factory=dict)
    effective_epsilon: float = 0.0
    payload_bytes: int = 0
    blocks: int = 0
    block_bits: list[int] = field(default_factory=list)

    def invoke(self, fn, *args):
        status, elapsed = measure(fn, *args)
        self.native = Timing(self.native.wall_ns + elapsed.wall_ns, self.native.cpu_ns + elapsed.cpu_ns)
        self.native_calls += 1
        return status

    def stage(self, name, elapsed, source=None, result=None, *, allocated=None, copied=None, peak=None):
        entry = self.stages.setdefault(name, Stage())
        t = entry.timing
        entry.timing = Timing(t.wall_ns + elapsed.wall_ns, t.cpu_ns + elapsed.cpu_ns)
        entry.calls += 1
        entry.source = (entry.source or 0) + source if source is not None else None
        entry.result = (entry.result or 0) + result if result is not None else None
        entry.allocated = (entry.allocated or 0) + allocated if allocated is not None else None
        entry.copied = (entry.copied or 0) + copied if copied is not None else None
        if peak is not None:
            entry.peak = max(entry.peak or 0, peak)


@dataclass
class Stage:
    timing: Timing = Timing(0, 0)
    calls: int = 0
    source: int | None = None
    result: int | None = None
    allocated: int | None = None
    copied: int | None = None
    peak: int | None = None


def stage_records(direction, rounds, *, recovery=False):
    for name in rounds[0].stages:
        entries = [m.stages[name] for m in rounds]
        last = entries[-1]
        record = adapter_stage(name, direction,
            ((s.timing.wall_ns, s.timing.cpu_ns, s.source, s.result, s.allocated, s.peak) for s in entries),
            copied_bytes=last.copied, in_place=False if last.copied is not None else None)
        for sample, entry in zip(record["samples"], entries, strict=True):
            sample.update(calls=entry.calls, copied_bytes=entry.copied)
        record.update(calls=sum(e.calls for e in entries), scope="framing" if name == "serf_frame" else "adapter",
                      measurement="once_per_recovery" if recovery else "median_per_repetition")
        yield record


class Codec:
    def __init__(self, root, selection):
        self.selection = selection
        family = "xor" if selection == "12" else "qt"
        lib = library(root, f"serf-{family}-fixed", f"libbasebench_serf_{family}.so")
        self.config_type = XorConfig if selection == "12" else QtConfig
        pointer, size = C.c_void_p, C.c_size_t
        out = [C.POINTER(pointer), C.POINTER(size)]
        encoded = [*out, C.POINTER(C.c_uint64)]
        def symbol(op, args, result=C.c_int):
            return bind(lib, f"serf_{family}_{op}", args, result)
        self.create = symbol("create", [C.POINTER(self.config_type), C.POINTER(pointer)])
        self.destroy = symbol("destroy", [pointer], None)
        self.get_config = symbol("get_config", [pointer, C.POINTER(self.config_type)])
        self.encode_block = symbol("encode", [pointer, pointer, size, *encoded])
        self.decode_block = symbol("decode", [pointer, pointer, size, size, *out])
        self.begin = symbol("begin", [pointer, size])
        self.append = symbol("append", [pointer, pointer, size])
        self.finish = symbol("finish", [pointer, *encoded])
        self.last_error = symbol("last_error", [], C.c_char_p)

    def require(self, status):
        if status:
            raise RuntimeError(self.last_error().decode())

    @contextmanager
    def context(self, width, settings, stats):
        ctx = C.c_void_p()
        config = self.config_type(width * 8, settings["epsilon"],
                                  *([settings["window"], settings["adjustment"]] if self.selection == "12" else []))
        status, elapsed = measure(self.create, C.byref(config), C.byref(ctx))
        self.require(status)
        stats.stage("serf_context_create", elapsed)
        try:
            effective = self.config_type()
            status, elapsed = measure(self.get_config, ctx, C.byref(effective))
            self.require(status)
            stats.stage("serf_effective_config", elapsed)
            stats.effective_epsilon = effective.epsilon
            yield ctx
        finally:
            _, elapsed = measure(self.destroy, ctx)
            stats.stage("serf_context_destroy", elapsed)

    def encode(self, values, dtype, rows, settings):
        width = WIDTHS[dtype]
        stats = Measurement()
        parts = []
        retained = 0
        append_values = settings.get("append_values")
        block_values = settings.get("block_values", MAX_BLOCK)
        source = address(values)
        with self.context(width, settings, stats) as ctx:
            for start in range(0, rows, block_values):
                count = min(block_values, rows - start)
                out, size, bits = C.c_void_p(), C.c_size_t(), C.c_uint64()
                args = C.byref(out), C.byref(size), C.byref(bits)
                if append_values is not None:
                    self.require(stats.invoke(self.begin, ctx, count))
                step = append_values or count
                for first in range(start, start + count, step):
                    n = min(step, start + count - first)
                    block, elapsed = measure(lambda: source + first * width)
                    stats.stage("serf_input_blocks", elapsed, n * width, n * width,
                                allocated=0, copied=0, peak=0)
                    if append_values is None:
                        self.require(stats.invoke(self.encode_block, ctx, block, n, *args))
                    else:
                        self.require(stats.invoke(self.append, ctx, block, n))
                if append_values is not None:
                    self.require(stats.invoke(self.finish, ctx, *args))
                part, elapsed = measure(C.string_at, out, size.value)
                parts.append(part)
                stats.block_bits.append(bits.value)
                retained += len(part)
                stats.stage("serf_output_blocks", elapsed, len(part), len(part),
                            allocated=len(part), copied=len(part), peak=retained)
        stats.payload_bytes = retained
        stats.blocks = len(parts)
        magic, header = HEADERS[self.selection]
        fields = ((settings["epsilon"], settings["window"], rows, settings["adjustment"], len(parts))
                  if self.selection == "12" else (settings["epsilon"], rows, len(parts)))
        def pack_frame():
            segments = [struct.pack("<4sB" + header.format[1:], magic, width, *fields)]
            for part in parts:
                segments.extend((struct.pack("<I", len(part)), part))
            return b"".join(segments)
        frame, elapsed = measure(pack_frame)
        allocated = 2 * len(frame) - stats.payload_bytes
        stats.stage("serf_frame", elapsed, stats.payload_bytes, len(frame),
                    allocated=allocated, copied=stats.payload_bytes, peak=allocated)
        return frame, stats

    def decode(self, frame, dtype, rows):
        width = WIDTHS[dtype]
        magic, header = HEADERS[self.selection]
        stats = Measurement()
        def unpack_frame():
            at = 5 + header.size
            if len(frame) < at or not frame.startswith(magic) or frame[4] != width:
                raise ValueError("invalid Serf frame header")
            fields = header.unpack_from(frame, 5)
            if self.selection == "12":
                epsilon, window, stored_rows, adjustment, count = fields
                settings = {"epsilon": epsilon, "window": window, "adjustment": adjustment}
            else:
                epsilon, stored_rows, count = fields
                settings = {"epsilon": epsilon}
            if stored_rows != rows or not (rows + MAX_BLOCK - 1) // MAX_BLOCK <= count <= rows:
                raise ValueError("Serf frame row or block count differs")
            spans = []
            remaining = rows
            for _ in range(count):
                if at + 4 > len(frame):
                    raise ValueError("truncated Serf block directory")
                size, = struct.unpack_from("<I", frame, at)
                at += 4
                if size > len(frame) - at:
                    raise ValueError("truncated Serf block")
                if self.selection == "13":
                    if size < QT_BLOCK_ROWS.size:
                        raise ValueError("truncated Serf-Qt block row count")
                    block_rows, = QT_BLOCK_ROWS.unpack_from(frame, at)
                    if not 1 <= block_rows <= remaining:
                        raise ValueError("Serf frame row or block count differs")
                    remaining -= block_rows
                else:
                    block_rows = None
                spans.append((slice(at, at + size), block_rows))
                at += size
            if self.selection == "13" and remaining:
                raise ValueError("Serf frame row or block count differs")
            if at != len(frame):
                raise ValueError("trailing Serf frame bytes")
            return settings, spans
        (settings, spans), elapsed = measure(unpack_frame)
        stats.blocks = len(spans)
        stats.payload_bytes = sum(span.stop - span.start for span, _ in spans)
        stats.stage("serf_frame", elapsed, len(frame), stats.payload_bytes,
                    allocated=0, copied=0, peak=0)
        source = address(frame)
        parts = []
        retained = 0
        remaining = rows
        with self.context(width, settings, stats) as ctx:
            for span, count in spans:
                limit = count if count is not None else min(MAX_BLOCK, remaining)
                if not limit:
                    raise ValueError("Serf frame row or block count differs")
                block, elapsed = measure(lambda: source + span.start)
                length = span.stop - span.start
                stats.stage("serf_input_blocks", elapsed, length, length, allocated=0, copied=0, peak=0)
                out, size = C.c_void_p(), C.c_size_t()
                self.require(stats.invoke(self.decode_block, ctx, block, length, limit,
                                          C.byref(out), C.byref(size)))
                if not 1 <= size.value <= limit or (count is not None and size.value != count):
                    raise ValueError("Serf decoded block count differs")
                remaining -= size.value
                part, elapsed = measure(C.string_at, out, size.value * width)
                parts.append(part)
                retained += len(part)
                stats.stage("serf_output_blocks", elapsed, len(part), len(part),
                            allocated=len(part), copied=len(part), peak=retained)
        if remaining:
            raise ValueError("Serf frame row or block count differs")
        restored, elapsed = measure(b"".join, parts)
        copied = len(restored) if len(parts) > 1 else 0
        stats.stage("serf_join_values", elapsed, len(restored), len(restored),
                    allocated=copied, copied=copied, peak=copied)
        return restored, stats


def quality(values, restored, dtype, epsilon, effective):
    fmt = "<f" if dtype == "float32" else "<d"
    maximum = 0.0
    nonfinite = 0
    for (before,), (after,) in zip(struct.iter_unpack(fmt, values), struct.iter_unpack(fmt, restored), strict=True):
        if math.isfinite(after):
            maximum = max(maximum, abs(before - after))
        else:
            nonfinite += 1
    return {"requested_epsilon": epsilon, "effective_epsilon": effective,
            "max_abs_error": maximum if not nonfinite and math.isfinite(maximum) else None,
            "nonfinite_recovered_values": nonfinite, "bitwise_exact": values == restored}
