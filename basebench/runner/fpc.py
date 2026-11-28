from __future__ import annotations

import ctypes as C
import struct
from dataclasses import dataclass

from ..metrics.stages import adapter_stage

from .native import Timing, bind, library, measure, require_success

CODECS = {"16": "FPC (Burtscher 1.1)"}
HEADER = struct.Struct("<4sBQ")


@dataclass(frozen=True)
class Stage:
    name: str
    timing: Timing
    input_bytes: int | None = None
    output_bytes: int | None = None
    allocated: int | None = None
    copied: int | None = None
    scope: str = "adapter"


@dataclass(frozen=True)
class Result:
    data: bytes
    timing: Timing
    stages: tuple[Stage, ...]


class NativeTime(C.Structure):
    _fields_ = [("wall_ns", C.c_uint64), ("cpu_ns", C.c_uint64)]

    def timing(self):
        return Timing(self.wall_ns, self.cpu_ns)


class FileMeasurement(C.Structure):
    _fields_ = [(name, NativeTime) for name in ("open", "codec", "close")]


def stage_records(direction, rounds, *, recovery=False):
    for samples in zip(*rounds, strict=True):
        last = samples[-1]
        record = adapter_stage(last.name, direction,
            ((s.timing.wall_ns, s.timing.cpu_ns, s.input_bytes, s.output_bytes, s.allocated) for s in samples),
            copied_bytes=last.copied, in_place=False if last.copied is not None else None)
        record["scope"] = last.scope
        if recovery:
            record["measurement"] = "once_per_recovery"
        yield record


def pack_frame(payload, level, rows):
    return HEADER.pack(b"FPC1", level, rows) + payload


def unpack_frame(frame, rows):
    if len(frame) <= HEADER.size:
        raise ValueError("invalid FPC frame")
    magic, level, count = HEADER.unpack_from(frame)
    if magic != b"FPC1" or count != rows or level != frame[HEADER.size] or level > 24:
        raise ValueError("invalid FPC frame")
    # The frame remains live until the read-only native stream is closed.
    return C.cast(C.c_char_p(frame), C.c_void_p).value + HEADER.size


class FPC:
    def __init__(self, root):
        lib = library(root, "fpc-burtscher", "libbasebench_fpc_adapter.so")
        p, z = C.c_void_p, C.c_size_t
        tail = [C.POINTER(p), C.POINTER(z), C.POINTER(FileMeasurement)]
        self._enc = bind(lib, "fpc_encode_frame_level", [p, z, C.c_int, *tail])
        self._dec = bind(lib, "fpc_decode_frame", [p, z, *tail])
        self._free = bind(lib, "fpc_release", [p], None)

    @staticmethod
    def _copy(out, used, name, scope="adapter"):
        data, copied = measure(C.string_at, out, used)
        return data, Stage(name, copied, used, used, used, used, scope)

    def _stream(self, operation, *args, encode):
        out, used = C.c_void_p(), C.c_size_t()
        measured = FileMeasurement()
        rc = operation(*args, C.byref(out), C.byref(used), C.byref(measured))
        require_success(rc, "FPC stream operation")
        try:
            data, copied = self._copy(out, used.value, "fpc_copy_encoded_payload" if encode else "fpc_copy_output",
                                     "framing" if encode else "adapter")
            stages = (Stage("fpc_open_streams", measured.open.timing()),
                      Stage("fpc_close_streams", measured.close.timing()), copied)
            return Result(data, measured.codec.timing(), stages)
        finally:
            self._free(out)

    def encode(self, raw, rows, level):
        encoded = self._stream(self._enc, raw, rows, level, encode=True)
        frame, timing = measure(pack_frame, encoded.data, level, rows)
        framing = Stage("fpc_frame", timing, len(encoded.data), len(frame), len(frame), len(encoded.data), "framing")
        return Result(frame, encoded.timing, (*encoded.stages, framing))

    def decode(self, frame, rows):
        payload, timing = measure(unpack_frame, frame, rows)
        payload_bytes = len(frame) - HEADER.size
        framing = Stage("fpc_frame", timing, len(frame), payload_bytes, 0, 0, "framing")
        decoded = self._stream(self._dec, payload, payload_bytes, encode=False)
        if len(decoded.data) != rows * 8:
            raise ValueError("FPC restored an unexpected number of values")
        return Result(decoded.data, decoded.timing, (framing, *decoded.stages))
