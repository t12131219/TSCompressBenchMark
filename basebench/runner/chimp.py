from __future__ import annotations
import ctypes
from pathlib import Path
from ..inputs.assessment import SourceInputReject
from .native import Timing, library, measure


END_MARKERS = {"float32": bytes.fromhex("0000c07f"), "float64": bytes.fromhex("000000000000f87f")}


def validate_values(values, dtype):
    marker = END_MARKERS[dtype]
    width = len(marker)
    offset = values.find(marker)
    while offset >= 0:
        if offset % width == 0:
            raise SourceInputReject(f"Chimp canonical positive NaN is the end marker (window row {offset // width})")
        offset = values.find(marker, offset + 1)


def _api(root: Path):
    lib = library(root, "chimp-native-v2", "libbasebench_chimp.so")
    size, ptr = ctypes.c_size_t, ctypes.c_void_p
    u64p = ctypes.POINTER(ctypes.c_uint64)
    lib.bb_chimp_encode.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ptr, size, ctypes.POINTER(ptr), ctypes.POINTER(size), u64p, u64p]
    lib.bb_chimp_encode.restype = ctypes.c_int
    lib.bb_chimp_decode.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ptr, size, size, ctypes.POINTER(ptr), ctypes.POINTER(size), u64p, u64p]
    lib.bb_chimp_decode.restype = ctypes.c_int
    lib.bb_chimp_free.argtypes = [ptr]
    lib.bb_chimp_free.restype = None
    return lib


def _encode_address(root: Path, algorithm: int, dtype: str, window: int,
                    address: int, count: int, incremental: bool = False, *, copies=None) -> tuple[bytes, int, int]:
    lib = _api(root)
    width = {"float32": 32, "float64": 64}[dtype]
    frame, size = ctypes.c_void_p(), ctypes.c_size_t()
    wall_ns, cpu_ns = ctypes.c_uint64(), ctypes.c_uint64()
    source = ctypes.c_void_p(address)
    status = lib.bb_chimp_encode(algorithm, width, window, incremental, source, count, ctypes.byref(frame), ctypes.byref(size), ctypes.byref(wall_ns), ctypes.byref(cpu_ns))
    if status:
        raise RuntimeError(f"Chimp encode failed with native status {status}")
    try:
        data, copied = measure(ctypes.string_at, frame, size.value)
        if copies is not None:
            copies.append(copied)
        return data, wall_ns.value, cpu_ns.value
    finally:
        lib.bb_chimp_free(frame)


def encode(root: Path, algorithm: int, dtype: str, window: int, values: bytes, count: int) -> tuple[bytes, int, int]:
    source = ctypes.c_char_p(values)
    address = ctypes.cast(source, ctypes.c_void_p).value
    return _encode_address(root, algorithm, dtype, window, address, count)


def _decode_address(root: Path, algorithm: int, dtype: str, window: int,
                    address: int, frame_size: int, count: int, incremental: bool = False, *, copies=None) -> tuple[bytes, int, int]:
    lib = _api(root)
    width = {"float32": 32, "float64": 64}[dtype]
    output, output_count = ctypes.c_void_p(), ctypes.c_size_t()
    wall_ns, cpu_ns = ctypes.c_uint64(), ctypes.c_uint64()
    source = ctypes.c_void_p(address)
    status = lib.bb_chimp_decode(algorithm, width, window, incremental, source, frame_size, count,
                                 ctypes.byref(output), ctypes.byref(output_count), ctypes.byref(wall_ns), ctypes.byref(cpu_ns))
    if status:
        raise RuntimeError(f"Chimp decode failed with native status {status}")
    try:
        if output_count.value != count:
            raise RuntimeError(f"Chimp decoded {output_count.value} values; expected {count}")
        decoded, copied = measure(ctypes.string_at, output, count * (width // 8))
        if copies is not None:
            copies.append(copied)
        return decoded, wall_ns.value, cpu_ns.value
    finally:
        lib.bb_chimp_free(output)


def decode(root: Path, algorithm: int, dtype: str, window: int, frame: bytes, count: int) -> tuple[bytes, int, int]:
    source = ctypes.c_char_p(frame)
    address = ctypes.cast(source, ctypes.c_void_p).value
    return _decode_address(root, algorithm, dtype, window, address, len(frame), count)


def encode_column(root: Path, algorithm: int, dtype: str, window: int, values: bytes,
                  count: int, block_values: int = 512, incremental: bool = False, *, stages=None) -> tuple[bytes, tuple[int, ...], int, int]:
    width = {"float32": 4, "float64": 8}[dtype]
    frames, sizes, wall_total, cpu_total = [], [], 0, 0
    copies = [] if stages is not None else None
    source = ctypes.c_char_p(values)
    address = ctypes.cast(source, ctypes.c_void_p).value
    for offset in range(0, max(1, count), block_values):
        rows = min(block_values, count - offset)
        frame, wall_ns, cpu_ns = _encode_address(root, algorithm, dtype, window,
                                                 address + offset * width, rows, incremental, copies=copies)
        frames.append(frame)
        sizes.append(len(frame))
        wall_total += wall_ns
        cpu_total += cpu_ns
    if copies:
        copied = Timing(sum(t.wall_ns for t in copies), sum(t.cpu_ns for t in copies))
        size = sum(sizes)
        stages.append(("chimp_copy_encoded_blocks", copied, size, size, size))
    if len(frames) == 1:
        return frames[0], tuple(sizes), wall_total, cpu_total
    frame, joined = measure(b"".join, frames)
    if stages is not None:
        stages.append(("chimp_join_encoded_blocks", joined, len(frame), len(frame), len(frame)))
    return frame, tuple(sizes), wall_total, cpu_total


def decode_column(root: Path, algorithm: int, dtype: str, window: int, frame: bytes,
                  count: int, chunk_sizes: tuple[int, ...], block_values: int = 512,
                  incremental: bool = False, *, stages=None) -> tuple[bytes, int, int]:
    width = {"float32": 4, "float64": 8}[dtype]
    source = ctypes.c_char_p(frame)
    address = ctypes.cast(source, ctypes.c_void_p).value
    offset = 0
    output, wall_total, cpu_total = [], 0, 0
    copies = [] if stages is not None else None
    expected_chunks = max(1, (count + block_values - 1) // block_values)
    if len(chunk_sizes) != expected_chunks or sum(chunk_sizes) != len(frame):
        raise ValueError("Chimp frame chunk directory is inconsistent")
    for index, chunk_bytes in enumerate(chunk_sizes):
        rows = min(block_values, count - index * block_values)
        decoded, wall_ns, cpu_ns = _decode_address(root, algorithm, dtype, window,
                                                   address + offset, chunk_bytes, rows, incremental, copies=copies)
        output.append(decoded)
        wall_total += wall_ns
        cpu_total += cpu_ns
        offset += chunk_bytes
    if stages is not None and copies:
        copied = Timing(sum(t.wall_ns for t in copies), sum(t.cpu_ns for t in copies))
        size = count * width
        stages.append(("chimp_copy_blocks", copied, size, size, size))
    if len(output) == 1:
        return output[0], wall_total, cpu_total
    decoded, joined = measure(b"".join, output)
    if stages is not None:
        stages.append(("chimp_join_blocks", joined, len(decoded), len(decoded), len(decoded)))
    return decoded, wall_total, cpu_total
