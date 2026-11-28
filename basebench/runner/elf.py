from __future__ import annotations
import ctypes
import math
import struct
from pathlib import Path
from ..inputs.assessment import SourceInputReject
from .native import bind, library, measure, require_success


PROJECT = "xor/elf-selfstar-native"


def block_values_max(mode, dtype):
    return 1001 if mode == 2 and dtype == "float32" else 10000


def validate_values(values, dtype, selection, block):
    word = {"float32": "<f", "float64": "<d"}[dtype]
    for row, (value,) in enumerate(struct.iter_unpack(word, values)):
        if not math.isnan(value):
            continue
        if selection == "4" and dtype == "float64" and row < block:
            if struct.unpack_from("<Q", values, row * 8)[0] == 0xfff8000000000000:
                continue
        raise SourceInputReject(f"ELF lossless input does not support this NaN (window row {row})")


def _api(project_root: Path):
    lib = library(project_root, PROJECT, "libbasebench_elf.so")
    size = ctypes.c_size_t
    ptr = ctypes.c_void_p
    lib.bb_elf_encode.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ptr, size, size, ptr, size, ctypes.POINTER(size), ptr, size, ctypes.POINTER(size), ctypes.POINTER(size)]
    lib.bb_elf_encode.restype = ctypes.c_int
    lib.bb_elf_decode.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ptr, size, size, size, ptr, size, ptr, size, ctypes.POINTER(size), ctypes.POINTER(size)]
    lib.bb_elf_decode.restype = ctypes.c_int
    return lib


def encode(project_root: Path, mode: int, dtype: str, values: bytes, count: int, block_values: int, *, incremental=False, stages=None):
    lib = _api(project_root)
    width = {"float32": 4, "float64": 8}[dtype]
    blocks = max(1, (count + block_values - 1) // block_values)
    capacity = 12 * count + 320 * blocks
    wire = ctypes.create_string_buffer(capacity)
    bits = (ctypes.c_size_t * blocks)()
    wire_size = ctypes.c_size_t()
    wall_ns, cpu_ns = ctypes.c_size_t(), ctypes.c_size_t()
    src = ctypes.c_char_p(values)
    rc = lib.bb_elf_encode(mode, width * 8, int(incremental), src, count, block_values, wire, capacity,
                           ctypes.byref(wire_size), bits, blocks, ctypes.byref(wall_ns), ctypes.byref(cpu_ns))
    if rc:
        raise RuntimeError(f"ELF encode failed with native status {rc}")
    frame, directory = _export_frame(wire, wire_size.value, bits, stages, "elf_export_bit_lengths")
    return frame, directory, wall_ns.value, cpu_ns.value


def _export_frame(wire, used, lengths, stages, name):
    frame, copied = measure(ctypes.string_at, wire, used)
    directory, converted = measure(tuple, lengths)
    if stages is not None:
        size = ctypes.sizeof(lengths)
        stages.extend((("elf_copy_encoded_payload", copied, used, used, used),
                       (name, converted, size, size, None)))
    return frame, directory


def decode(project_root: Path, mode: int, dtype: str, wire: bytes, count: int,
           block_values: int, bit_lengths: tuple[int, ...], *, incremental=False, stages=None) -> tuple[bytes, int, int]:
    lib = _api(project_root)
    width = {"float32": 4, "float64": 8}[dtype]
    src = ctypes.c_char_p(wire)
    output = ctypes.create_string_buffer(count * width)
    bits, prepared = measure(ctypes.c_size_t * len(bit_lengths), *bit_lengths)
    wall_ns, cpu_ns = ctypes.c_size_t(), ctypes.c_size_t()
    rc = lib.bb_elf_decode(mode, width * 8, int(incremental), src, len(wire), count, block_values,
                           bits, len(bit_lengths), output, count, ctypes.byref(wall_ns), ctypes.byref(cpu_ns))
    if rc:
        raise RuntimeError(f"ELF decode failed with native status {rc}")
    decoded, copied = measure(ctypes.string_at, output, len(output))
    if stages is not None:
        size = ctypes.sizeof(bits)
        stages.extend((("elf_prepare_bit_lengths", prepared, size, size, size),
                       ("elf_copy_output", copied, len(output), len(output), len(output))))
    return decoded, wall_ns.value, cpu_ns.value


class Transport:
    def __init__(self, project_root, mode):
        self.mode = mode
        lib = library(project_root, PROJECT, "libbasebench_elf.so")
        p, z, u = ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint64
        counters = [ctypes.POINTER(u)] * 2
        self._encode = bind(lib, "bb_elf_transport_encode", [ctypes.c_int, p, z, z, p, z, ctypes.POINTER(z), p,
                                                           *counters, ctypes.POINTER(u)])
        self._decode = bind(lib, "bb_elf_transport_decode", [ctypes.c_int, p, z, z, z, p, p, *counters])

    def encode(self, values, rows, block, *, stages=None):
        wire = ctypes.create_string_buffer(rows * 256)
        lengths = (ctypes.c_uint16 * rows)()
        used, wall, cpu, first = ctypes.c_size_t(), ctypes.c_uint64(), ctypes.c_uint64(), ctypes.c_uint64()
        require_success(self._encode(self.mode, values, rows, block, wire, len(wire), ctypes.byref(used), lengths,
                                     ctypes.byref(wall), ctypes.byref(cpu), ctypes.byref(first)), "ELF transport encode")
        frame, directory = _export_frame(wire, used.value, lengths, stages, "elf_export_packet_lengths")
        return frame, directory, wall.value, cpu.value, first.value

    def decode(self, wire, rows, block, lengths, *, stages=None):
        if not 1 <= block <= rows or len(lengths) != rows:
            raise ValueError("invalid ELF transport dimensions")
        size, prepared = measure(ctypes.c_uint16 * rows, *lengths)
        values = ctypes.create_string_buffer(rows * 8)
        wall, cpu = ctypes.c_uint64(), ctypes.c_uint64()
        require_success(self._decode(self.mode, wire, len(wire), rows, block, size, values,
                                     ctypes.byref(wall), ctypes.byref(cpu)), "ELF transport decode")
        decoded, copied = measure(ctypes.string_at, values, len(values))
        if stages is not None:
            directory = ctypes.sizeof(size)
            stages.extend((("elf_prepare_packet_lengths", prepared, directory, directory, directory),
                           ("elf_copy_output", copied, len(values), len(values), len(values))))
        return decoded, wall.value, cpu.value
