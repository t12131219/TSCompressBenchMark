from __future__ import annotations

import ctypes as C
from dataclasses import dataclass
from pathlib import Path
from ..metrics.stages import adapter_stage
from .native import Timing as StageTiming, bind, int_option, library, measure, require_success
from typing import NamedTuple
import struct

CODECS = {
    "18": "Sprintz-Delta", "19": "Sprintz-FIRE",
    "20": "Sprintz-Delta-Huffman", "21": "Sprintz-FIRE-Huffman",
}
ALGORITHMS = dict(zip(CODECS, range(4)))
WIDTHS = {"uint8": 8, "uint16": 16}
LOWDIM_COLUMNS = {"uint8": 4, "uint16": 2}
PATHS = {"auto": 0, "generic": 1, "lowdim": 2}
HEADER = struct.Struct("<4sBBBBIQ")
LENGTH = struct.Struct("<I")
BLOCK_BYTES = 65536
MAX_MESSAGE_BYTES = 16 * 1024 * 1024


class Timing(C.Structure):
    _fields_ = [("wall_ns", C.c_uint64), ("cpu_ns", C.c_uint64)]


class Measurements(C.Structure):
    _fields_ = [("workspace", Timing), ("input_prepare", Timing), ("codec", Timing), ("output_copy", Timing),
                ("workspace_bytes", C.c_size_t)]


@dataclass
class Preparation:
    blocks: int = 0
    workspace_wall: int = 0
    workspace_cpu: int = 0
    workspace_total: int = 0
    workspace_peak: int = 0
    input_wall: int = 0
    input_cpu: int = 0
    input_bytes: int = 0

    def add(self, measurement, input_bytes=0):
        self.blocks += 1
        self.workspace_wall += measurement.workspace.wall_ns
        self.workspace_cpu += measurement.workspace.cpu_ns
        self.workspace_total += measurement.workspace_bytes
        self.workspace_peak = max(self.workspace_peak, measurement.workspace_bytes)
        self.input_wall += measurement.input_prepare.wall_ns
        self.input_cpu += measurement.input_prepare.cpu_ns
        self.input_bytes += input_bytes


def block_observations(stage, counts, measurement="median_per_repetition"):
    stage["measurement"] = measurement
    stage["calls"] = sum(counts)
    for sample, count in zip(stage["samples"], counts, strict=True):
        sample["calls"] = count


def preparation_stages(rounds, direction, measurement="median_per_repetition"):
    workspace = adapter_stage("sprintz_allocate_workspace", direction,
        ((r.workspace_wall, r.workspace_cpu, 0, 0, r.workspace_total, r.workspace_peak) for r in rounds),
        copied_bytes=0, in_place=False)
    stages = [workspace]
    if direction != "query":
        stages.append(adapter_stage("sprintz_prepare_block_input", direction,
            ((r.input_wall, r.input_cpu, r.input_bytes, r.input_bytes, 0) for r in rounds),
            copied_bytes=rounds[-1].input_bytes, in_place=False))
    for stage in stages:
        block_observations(stage, [r.blocks for r in rounds], measurement)
    return stages


class Decoded(NamedTuple):
    data: bytes
    timing: StageTiming
    payload_bytes: int
    blocks: int
    max_block_bytes: int
    framing: StageTiming
    preparation: Preparation
    native_copy: StageTiming
    copy: StageTiming
    join: StageTiming | None


def block_rows(width, columns, message_bytes=BLOCK_BYTES):
    return message_bytes // (columns * (width // 8))


def column_limit(dtype, params, selection=None):
    if dtype not in WIDTHS:
        raise ValueError("Sprintz requires uint8 or uint16 input values")
    path = params.get("path", "auto")
    if type(path) is not str or path not in PATHS:
        raise ValueError("Sprintz path must be auto, generic, or lowdim")
    if selection in ("20", "21") and path != "auto":
        raise ValueError("Sprintz Huff0 requires path: auto")
    return LOWDIM_COLUMNS[dtype] if path == "lowdim" else 128


def column_groups(columns, limit, dtype, params):
    edges = list(range(0, columns, limit)) + [columns]
    if len(edges) > 2 and params.get("path", "auto") == "auto" and params.get("native_query") is True:
        # Leave enough columns in the last group for native generic packing.
        edges[-2] = min(edges[-2], columns - LOWDIM_COLUMNS[dtype] - 1)
    return [tuple(range(start, stop)) for start, stop in zip(edges[:-1], edges[1:], strict=True)]


def options(dtype, columns, params, selection=None):
    limit = column_limit(dtype, params, selection)
    width, path = WIDTHS[dtype], params.get("path", "auto")
    if not 1 <= columns <= 128:
        raise ValueError("Sprintz requires 1 to 128 synchronized value columns")
    lowdim_max = LOWDIM_COLUMNS[dtype]
    if path == "lowdim" and columns > limit:
        raise ValueError(f"Sprintz lowdim supports at most {lowdim_max} columns for {width}-bit input")
    packing = "lowdim" if path == "lowdim" or (path == "auto" and columns <= lowdim_max) else "generic"
    unknown = params.keys() - {"path", "message_bytes", "native_query"}
    if unknown:
        raise ValueError(f"Unsupported Sprintz parameters: {', '.join(sorted(unknown))}")
    native_query = params.get("native_query", False)
    if type(native_query) is not bool:
        raise ValueError("Sprintz native_query must be a boolean")
    if native_query:
        if selection not in ("18", "19"):
            raise ValueError("Sprintz native_query is available for selections 18 and 19")
        if packing != "generic":
            raise ValueError("Sprintz native_query requires generic packing")
    message_bytes = int_option(params, "message_bytes", BLOCK_BYTES, BLOCK_BYTES, MAX_MESSAGE_BYTES)
    if message_bytes > BLOCK_BYTES and path != "auto":
        raise ValueError("Sprintz messages above 64 KiB require path: auto")
    return {"format": "SFB3" if message_bytes > BLOCK_BYTES else "SFB2", "message_bytes": message_bytes, "path": path, "packing": packing, "native_query": native_query,
            "block_rows": block_rows(width, columns, message_bytes), "backend": "avx2",
            "native_threads": 1, "input_layout": "row-major"}


class Sprintz:
    def __init__(self, root: Path):
        self.lib = library(root, "Sprintz-family", "libbasebench_sprintz.so")
        self.lib.sprintz_supported.argtypes = []
        self.lib.sprintz_supported.restype = C.c_int
        if not self.lib.sprintz_supported():
            raise ValueError("Sprintz requires AVX2, BMI, BMI2, LZCNT and POPCNT")
        self.lib.sprintz_bound.argtypes = [C.c_size_t]
        self.lib.sprintz_bound.restype = C.c_size_t
        signature = [C.c_int, C.c_int, C.c_int, C.c_size_t,
                     C.c_void_p, C.c_size_t, C.c_void_p, C.c_size_t]
        self.lib.sprintz_encode.argtypes = [*signature, C.POINTER(C.c_size_t), C.POINTER(Measurements)]
        self.lib.sprintz_encode.restype = C.c_int
        self.lib.sprintz_decode.argtypes = [*signature, C.POINTER(Measurements)]
        self.lib.sprintz_decode.restype = C.c_int
        self._query = bind(self.lib, "sprintz_query", [C.c_int, C.c_int, C.c_int, C.c_size_t,
                           C.c_void_p, C.c_size_t, C.c_size_t, C.POINTER(C.c_int32),
                           C.POINTER(C.c_uint32), C.POINTER(Measurements)])

    def encode_block(self, raw, size, width, columns, algorithm, path):
        capacity = self.lib.sprintz_bound(size)
        out = C.create_string_buffer(capacity)
        used = C.c_size_t()
        timing = Measurements()
        rc = self.lib.sprintz_encode(width, algorithm, path, columns, raw, size,
                                     out, capacity, C.byref(used), C.byref(timing))
        if rc == -4:
            raise ValueError("Sprintz Huff0 intermediate exceeds 128 KiB; reduce params.message_bytes")
        require_success(rc, "Sprintz encode")
        return out, used.value, timing

    def decode_block(self, payload, length, size, width, columns, algorithm, path):
        out = C.create_string_buffer(size)
        timing = Measurements()
        rc = self.lib.sprintz_decode(width, algorithm, path, columns, payload, length,
                                     out, size, C.byref(timing))
        if rc:
            raise RuntimeError(f"Sprintz decode failed ({rc})")
        return out, timing

    def encode(self, raw, dtype, rows, columns, selection, path, message_bytes=BLOCK_BYTES, *, stages=None, preparations=None):
        settings = options(dtype, columns, {"path": path, "message_bytes": message_bytes}, selection)
        width = WIDTHS[dtype]
        algorithm = ALGORITHMS[selection]
        path = PATHS[path]
        row_bytes = columns * (width // 8)
        if len(raw) != rows * row_bytes:
            raise ValueError("Sprintz input size disagrees with shape")
        stride = settings["block_rows"] * row_bytes
        magic = settings["format"].encode()
        source = C.cast(C.c_char_p(raw), C.c_void_p).value
        payloads = []
        wall_ns = cpu_ns = payload_bytes = copy_wall = copy_cpu = native_copy_wall = native_copy_cpu = 0
        preparation = Preparation()
        for offset in range(0, len(raw), stride):
            size = min(stride, len(raw) - offset)
            out, length, timing = self.encode_block(source + offset, size, width, columns, algorithm, path)
            preparation.add(timing, size)
            payload, copied = measure(C.string_at, out, length)
            payloads.append(payload)
            wall_ns += timing.codec.wall_ns
            cpu_ns += timing.codec.cpu_ns
            native_copy_wall += timing.output_copy.wall_ns
            native_copy_cpu += timing.output_copy.cpu_ns
            copy_wall += copied.wall_ns
            copy_cpu += copied.cpu_ns
            payload_bytes += length
            del out
        frame, packed = measure(self._pack, magic, width, algorithm, path, columns, rows, message_bytes, payloads)
        if stages is not None:
            stages.extend((("sprintz_copy_native_encoded_blocks", StageTiming(native_copy_wall, native_copy_cpu),
                            payload_bytes, payload_bytes, 0),
                           ("sprintz_copy_encoded_blocks", StageTiming(copy_wall, copy_cpu),
                            payload_bytes, payload_bytes, payload_bytes),
                           ("sprintz_frame_pack", packed, payload_bytes, len(frame), 2 * len(frame) - payload_bytes)))
        if preparations is not None:
            preparations.append(preparation)
        return frame, wall_ns, cpu_ns, payload_bytes

    @staticmethod
    def _pack(magic, width, algorithm, path, columns, rows, message_bytes, payloads):
        parts = [HEADER.pack(magic, width, algorithm, path, 0, columns, rows)]
        if magic == b"SFB3":
            parts.append(LENGTH.pack(message_bytes))
        for payload in payloads:
            parts.extend((LENGTH.pack(len(payload)), payload))
        return b"".join(parts)

    @staticmethod
    def _blocks(frame, rows, columns, width, algorithm, path):
        if len(frame) < HEADER.size:
            raise ValueError("Sprintz frame and metadata disagree")
        magic, *fields = HEADER.unpack_from(frame)
        if magic not in (b"SFB2", b"SFB3") or fields != [width, algorithm, path, 0, columns, rows]:
            raise ValueError("Sprintz frame and metadata disagree")
        offset = HEADER.size
        message_bytes = BLOCK_BYTES
        if magic == b"SFB3":
            if len(frame) < offset + LENGTH.size:
                raise ValueError("Sprintz frame is missing the message size")
            message_bytes, = LENGTH.unpack_from(frame, offset)
            if path != PATHS["auto"] or not BLOCK_BYTES < message_bytes <= MAX_MESSAGE_BYTES:
                raise ValueError("invalid Sprintz extended message size or path")
            offset += LENGTH.size
        step = block_rows(width, columns, message_bytes)
        for row in range(0, rows, step):
            if offset + LENGTH.size > len(frame):
                raise ValueError("Sprintz frame is missing a block length")
            (length,) = LENGTH.unpack_from(frame, offset)
            offset += LENGTH.size
            stop = offset + length
            if not length or stop > len(frame):
                raise ValueError("Sprintz frame is missing a block payload")
            size = min(step, rows - row) * columns * width // 8
            yield offset, length, size
            offset = stop
        if offset != len(frame):
            raise ValueError("Sprintz frame has bytes after the last block")

    def decode(self, frame, dtype, rows, columns, selection, path):
        width, algorithm, path = WIDTHS[dtype], ALGORITHMS[selection], PATHS[path]
        restored = []
        wall_ns = cpu_ns = framing_wall = framing_cpu = copy_wall = copy_cpu = native_copy_wall = native_copy_cpu = 0
        payload_bytes = max_block = 0
        source = C.cast(C.c_char_p(frame), C.c_void_p).value
        preparation = Preparation()
        blocks = self._blocks(frame, rows, columns, width, algorithm, path)
        while True:
            block, framed = measure(next, blocks, None)
            framing_wall += framed.wall_ns
            framing_cpu += framed.cpu_ns
            if block is None:
                break
            offset, length, size = block
            payload_bytes += length
            max_block = max(max_block, size)
            output, timing = self.decode_block(source + offset, length, size, width, columns, algorithm, path)
            preparation.add(timing, length)
            raw, copied = measure(C.string_at, output, size)
            restored.append(raw)
            wall_ns += timing.codec.wall_ns
            cpu_ns += timing.codec.cpu_ns
            native_copy_wall += timing.output_copy.wall_ns
            native_copy_cpu += timing.output_copy.cpu_ns
            copy_wall += copied.wall_ns
            copy_cpu += copied.cpu_ns
            del output
        data, joined = measure(b"".join, restored) if len(restored) > 1 else (restored[0] if restored else b"", None)
        return Decoded(data, StageTiming(wall_ns, cpu_ns), payload_bytes, len(restored), max_block,
                       StageTiming(framing_wall, framing_cpu), preparation, StageTiming(native_copy_wall, native_copy_cpu),
                       StageTiming(copy_wall, copy_cpu), joined)

    def query(self, frame, dtype, rows, columns, selection, path):
        width, algorithm, path = WIDTHS[dtype], ALGORITHMS[selection], PATHS[path]
        sums, maxima = (C.c_int32 * columns)(), (C.c_uint32 * columns)()
        messages = []
        wall_ns = cpu_ns = calls = native_copy_wall = native_copy_cpu = 0
        source = C.cast(C.c_char_p(frame), C.c_void_p).value
        preparation = Preparation()
        for offset, length, size in self._blocks(frame, rows, columns, width, algorithm, path):
            timing = Measurements()
            rc = self._query(width, algorithm, path, columns, source + offset, length, size,
                             sums, maxima, C.byref(timing))
            require_success(rc, "Sprintz query")
            preparation.add(timing)
            messages.append({"rows": size // (columns * (width // 8)),
                             "sum": list(sums), "max": list(maxima)})
            calls += 1
            wall_ns += timing.codec.wall_ns
            cpu_ns += timing.codec.cpu_ns
            native_copy_wall += timing.output_copy.wall_ns
            native_copy_cpu += timing.output_copy.cpu_ns
        copied_bytes = calls * (C.sizeof(sums) + C.sizeof(maxima))
        copy = adapter_stage("sprintz_copy_native_query_results", "query",
                             [(native_copy_wall, native_copy_cpu, copied_bytes, copied_bytes, 0)],
                             copied_bytes=copied_bytes, in_place=False)
        block_observations(copy, [calls], "once_per_query")
        return {"messages": messages, "backend": "avx2", "calls": calls,
                "wall_ns": wall_ns, "cpu_ns": cpu_ns,
                "stages": [*preparation_stages([preparation], "query", "once_per_query"), copy]}
