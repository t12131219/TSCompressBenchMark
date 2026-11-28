from __future__ import annotations

import ctypes as C
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from .native import Timing, bind, library, measure
from ..metrics.stages import adapter_stage

CODECS = {
    "32": (0, "Brotli"), "33": (1, "Bzip2"), "34": (2, "DEFLATE"),
    "35": (3, "LZ4"), "36": (4, "LZSSE2"), "37": (5, "LZSSE8"),
    "38": (6, "Snappy"), "39": (7, "XZ"), "40": (8, "Zstandard"),
}
MAX_BLOCK = 65536
DEFAULT_LEVELS = (5, 6, 6, 0, 5, 5, 0, 6, 3)
LEVEL_RANGES = ((0, 11), (1, 9), (1, 12), (0, 0), (0, 17), (0, 17), (0, 0), (0, 9), (1, 22))


def level_for(selection, value):
    codec, name = CODECS[selection]
    low, high = LEVEL_RANGES[codec]
    if value is None:
        return DEFAULT_LEVELS[codec]
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} block level must be an integer in [{low}, {high}]")
    return value


@dataclass(frozen=True)
class BufferStage:
    name: str
    timing: Timing
    size: int | None = None
    allocated: int | None = None
    copied: int | None = None
    calls: int = 1


def buffer_stages(direction, rounds):
    for samples in zip(*rounds):
        step = samples[-1]
        source = 0 if step.copied == 0 else step.size
        stage = adapter_stage(step.name, direction,
                              ((s.timing.wall_ns, s.timing.cpu_ns, source, s.size, s.allocated) for s in samples),
                              copied_bytes=step.copied, in_place=False if step.allocated is not None else None)
        stage['calls'] = sum(s.calls for s in samples)
        for sample, step in zip(stage['samples'], samples):
            sample['calls'] = step.calls
        yield stage


def add(left, right):
    return Timing(left.wall_ns + right.wall_ns, left.cpu_ns + right.cpu_ns)


def byte_address(data):
    return C.cast(C.c_char_p(data), C.c_void_p).value


class Blocks:
    def __init__(self, root: Path, selection: str, level=None):
        self.codec, self.name = CODECS[selection]
        self.level = level_for(selection, level)
        lib = library(root, "lzbench-native", "libbasebench_lzbench.so")
        P = C.c_void_p
        N = C.c_size_t
        out = C.POINTER(N)
        self.create = bind(lib, "ln_create", [C.c_int, C.c_int, C.POINTER(P)])
        self.destroy = bind(lib, "ln_destroy", [P], None)
        self.bound = bind(lib, "ln_compress_bound", [C.c_int, N], N)
        self.compress = bind(lib, "ln_compress", [P, P, N, P, N, out])
        self.decompress = bind(lib, "ln_decompress", [P, P, N, P, N, N, out])

    @contextmanager
    def context(self, stages=None):
        ptr = C.c_void_p()
        status, initialized = measure(self.create, self.codec, self.level, C.byref(ptr))
        if status == 5:
            raise ValueError(f"{self.name} requires SSE4.1")
        if status:
            raise RuntimeError(f"{self.name} context creation failed ({status})")
        if stages is not None:
            stages.append(BufferStage('byte_block_context', initialized))
        try:
            yield ptr
        finally:
            self.destroy(ptr)

    def _call(self, fn, *args):
        used = C.c_size_t()
        status, timing = measure(fn, *args, C.byref(used))
        if status:
            raise RuntimeError(f"{self.name} {fn.__name__} failed ({status})")
        return used.value, timing

    def _buffer(self, capacity, stages):
        buffer, timing = measure(C.create_string_buffer, capacity)
        if stages is not None:
            stages.append(BufferStage('byte_block_output_buffer', timing, capacity, capacity, 0))
        return buffer

    def _copy_output(self, buffer, size, stages):
        result, timing = measure(C.string_at, buffer, size)
        if stages is not None:
            stages.append(BufferStage('byte_block_copy_output', timing, size, size, size))
        return result

    def encode(self, raw: bytes, *, stages=None):
        if not raw:
            raise ValueError("byte block input requires at least one byte")
        with self.context(stages) as ctx:
            full, tail = divmod(len(raw), MAX_BLOCK)
            full_bound = self.bound(self.codec, MAX_BLOCK) if full else 0
            tail_bound = self.bound(self.codec, tail) if tail else 0
            buffer = self._buffer(max(full_bound, tail_bound), stages)
            origin = byte_address(raw)
            parts = []
            timing = copied = Timing(0, 0)
            for start in range(0, len(raw), MAX_BLOCK):
                size = min(MAX_BLOCK, len(raw) - start)
                capacity = full_bound if size == MAX_BLOCK else tail_bound
                used, elapsed = self._call(self.compress, ctx, origin + start, size, buffer, capacity)
                part, copy = measure(C.string_at, buffer, used)
                parts.append(part)
                timing, copied = add(timing, elapsed), add(copied, copy)
        lengths = tuple(map(len, parts))
        size = sum(lengths)
        if stages is not None:
            stages.append(BufferStage('byte_block_copy_output', copied, size, size, size, len(parts)))
        if len(parts) == 1:
            return parts[0], lengths, timing
        frame, joined = measure(b''.join, parts)
        if stages is not None:
            stages.append(BufferStage('byte_block_join', joined, size, size, size))
        return frame, lengths, timing

    def decode(self, frame: bytes, lengths, size: int, *, stages=None):
        if (size <= 0 or len(lengths) != (size + MAX_BLOCK - 1) // MAX_BLOCK
                or any(type(length) is not int or length <= 0 for length in lengths)
                or sum(lengths) != len(frame)):
            raise ValueError("invalid lzbench frame block lengths")
        timing = Timing(0, 0)
        origin = byte_address(frame)
        with self.context(stages) as ctx:
            buffer = self._buffer(size, stages)
            target = C.addressof(buffer)
            offset = 0
            for index, length in enumerate(lengths):
                start = index * MAX_BLOCK
                expected = min(MAX_BLOCK, size - start)
                _, elapsed = self._call(self.decompress, ctx, origin + offset, length,
                                        target + start, expected, expected)
                timing = add(timing, elapsed)
                offset += length
        return self._copy_output(buffer, size, stages), timing


def encode(data, project_root, selection, level=None):
    codec = Blocks(project_root, selection, level)
    frame, lengths, _ = codec.encode(data)
    return frame, lengths, codec.name


def decode(frame, project_root, selection, lengths, original_size, level=None):
    return Blocks(project_root, selection, level).decode(frame, lengths, original_size)[0]
