from __future__ import annotations
import ctypes
import math
import struct
from dataclasses import dataclass
from pathlib import Path

from basebench.inputs.assessment import SourceInputReject
from basebench.metrics.stages import adapter_stage

from .native import Timing, int_option, library, measure

CODECS = {"11": "pcodec / pco"}
TYPE_CODES = {
    "float32": 5, "float64": 6,
    "int32": 3, "int64": 4,
    "uint32": 1, "uint64": 2,
    "uint16": 7, "int16": 8, "float16": 9, "uint8": 10, "int8": 11,
}
MODES = {"auto": -1, "classic": 0, "int_mult": 1, "float_mult": 2, "float_quant": 3, "dict": 4}
DELTAS = {"auto": -1, "none": 0, "consecutive": 1, "lookback": 2, "conv1": 3}
ROUTES = {"standalone": 0, "dict": 1, "conv1": 2, "wrapped": 3}
WIDTHS = {"float32": 4, "float64": 8,
          "int32": 4, "int64": 8, "uint32": 4, "uint64": 8,
          "float16": 2, "int16": 2, "uint16": 2, "int8": 1, "uint8": 1}
DEFAULT_COMPRESSION_LEVEL = 8
DEFAULT_PAGE_ROWS = 1 << 18
MAX_CHUNK_ROWS = 1 << 24
DEFAULT_CONV1_ORDER = 6
MAX_CONV1_ORDER = 32
HEADER = struct.Struct("<4sBQ")
FRAME_HEADER = HEADER.size
WRAPPED_HEADER = 24
WRAPPED_PAGE_ENTRY = 8

def options(params, dtype, rows):
    route = params.get("route", "standalone")
    if route not in ROUTES:
        raise ValueError(f"unknown Pcodec route: {route}")
    mode = params.get("mode", "dict" if route == "dict" else "auto")
    delta = params.get("delta", "conv1" if route == "conv1" or "conv1_order" in params else "auto")
    if not isinstance(mode, str) or mode not in MODES:
        raise ValueError("unknown Pcodec mode")
    if not isinstance(delta, str) or delta not in DELTAS:
        raise ValueError("unknown Pcodec delta")
    if (route == "dict" and mode != "dict") or (route == "conv1" and delta != "conv1"):
        raise ValueError(f"Pcodec {route} route conflicts with requested mode or delta")
    fields = {"route", "mode", "delta", "compression_level", "enable_8_bit", "page_rows", "page_counts"}
    if route != "wrapped":
        fields.add("uniform_type")
    mode_parameter = {"float_mult": "float_base", "float_quant": "quant_bits", "int_mult": "int_base"}.get(mode)
    if mode_parameter:
        fields.add(mode_parameter)
        if mode_parameter not in params:
            raise ValueError(f"Pcodec {mode} requires {mode_parameter}")
    if delta == "consecutive":
        fields.add("delta_order")
        if "delta_order" not in params:
            raise ValueError("Pcodec consecutive requires delta_order")
    if delta == "conv1" and (route in {"wrapped", "conv1"} or "delta" in params):
        fields.add("conv1_order")
    unknown = params.keys() - fields
    if unknown:
        raise ValueError(f"unknown Pcodec parameters for {route}: {', '.join(sorted(unknown))}")
    info = {"format": "PCF1", "native_type": TYPE_CODES[dtype], "route": route,
            "mode_policy": "native-c11-auto" if mode == "auto" else "explicit", "mode": mode, "delta": delta}
    level = int_option(params, "compression_level", DEFAULT_COMPRESSION_LEVEL, 0, 12)
    enable_8_bit = params.get("enable_8_bit", False)
    if type(enable_8_bit) is not bool:
        raise ValueError("Pcodec enable_8_bit must be a boolean")
    if WIDTHS[dtype] == 1 and not enable_8_bit:
        raise SourceInputReject("Pcodec requires enable_8_bit=true for int8 or uint8 input")
    info.update(compression_level=level, enable_8_bit=enable_8_bit)
    if "uniform_type" in params:
        if type(params["uniform_type"]) is not bool:
            raise ValueError("Pcodec uniform_type must be a boolean")
        info["uniform_type"] = params["uniform_type"]
    width = WIDTHS[dtype]
    if mode in {"float_mult", "float_quant"} and not dtype.startswith("float"):
        raise ValueError(f"Pcodec {mode} requires floating-point input")
    if mode == "float_mult":
        base = params["float_base"]
        if type(base) not in (int, float) or not (-float("inf") < base < float("inf")):
            raise ValueError("Pcodec float_base must be finite and nonzero in the input type")
        code = {2: "e", 4: "f", 8: "d"}[width]
        try:
            narrowed = struct.unpack(code, struct.pack(code, base))[0]
        except (OverflowError, struct.error):
            narrowed = math.inf
        if not math.isfinite(narrowed) or not narrowed:
            raise ValueError("Pcodec float_base must be finite and nonzero in the input type")
        info["float_base"] = float(base)
    elif mode == "float_quant":
        info["quant_bits"] = int_option(params, "quant_bits", None, 1, {2: 10, 4: 23, 8: 52}[width])
    elif mode == "int_mult":
        if dtype.startswith("float"):
            raise ValueError("Pcodec int_mult requires integer input")
        base = int_option(params, "int_base", None, 1, (1 << 64) - 1)
        if not (base & ((1 << (width * 8)) - 1)):
            raise ValueError("Pcodec int_base must be nonzero after conversion to the input width")
        info["int_base"] = base
    if delta == "consecutive":
        info["delta_order"] = int_option(params, "delta_order", None, 0, 7)
    if delta == "conv1":
        order = int_option(params, "conv1_order", DEFAULT_CONV1_ORDER, 0, MAX_CONV1_ORDER)
        if width > 4:
            raise ValueError("Pcodec Conv1 requires a value width of at most 32 bits")
        info["conv1_order"] = order
    if route == "wrapped" and not rows:
        raise SourceInputReject("Pcodec wrapped requires a nonempty chunk")
    if route == "wrapped" and rows > MAX_CHUNK_ROWS:
        raise ValueError(f"Pcodec wrapped accepts at most {MAX_CHUNK_ROWS} values per chunk")
    if "page_counts" in params:
        if "page_rows" in params:
            raise ValueError("Pcodec page_rows and page_counts are mutually exclusive")
        counts = params["page_counts"]
        if (not isinstance(counts, list) or any(type(n) is not int or not 1 <= n <= MAX_CHUNK_ROWS for n in counts)
                or sum(counts) != rows):
            raise ValueError("Pcodec page_counts must contain positive counts that sum to the number of rows")
        info.update(page_counts=counts, page_count=len(counts))
    elif route == "wrapped" or "page_rows" in params:
        info["page_rows"] = int_option(params, "page_rows", DEFAULT_PAGE_ROWS, 1, MAX_CHUNK_ROWS)
        info["page_count"] = (rows + info["page_rows"] - 1) // info["page_rows"]
    return info


def native_payload_size(frame: bytes, route: str) -> int:
    size = len(frame) - FRAME_HEADER
    if route == "wrapped":
        size -= WRAPPED_HEADER
        if frame[FRAME_HEADER + 4] == 2:
            size -= WRAPPED_PAGE_ENTRY * struct.unpack_from("<I", frame, FRAME_HEADER + 20)[0]
    return size


class _Config(ctypes.Structure):
    _fields_ = [(name, ctypes.c_int) for name in ("level", "mode", "delta", "order", "quant_k", "enable_8_bit")] + [
        ("int_base", ctypes.c_uint64), ("float_base", ctypes.c_double), ("max_page_n", ctypes.c_size_t)]


class _Timing(ctypes.Structure):
    _fields_ = [("wall_ns", ctypes.c_uint64), ("cpu_ns", ctypes.c_uint64)]


class _Measurements(ctypes.Structure):
    _fields_ = [("codec", _Timing), ("framing", _Timing), ("frame_buffer_bytes", ctypes.c_size_t)]


@dataclass(frozen=True)
class Stage:
    name: str
    scope: str
    timing: Timing
    input_bytes: int
    output_bytes: int
    allocated_bytes: int
    copied_bytes: int


@dataclass(frozen=True)
class Result:
    data: bytes
    timing: Timing
    stages: tuple[Stage, ...]


def stage_records(direction, rounds, *, recovery=False):
    for samples in zip(*rounds, strict=True):
        latest = samples[-1]
        stage = adapter_stage(latest.name, direction,
                              ((s.timing.wall_ns, s.timing.cpu_ns, s.input_bytes, s.output_bytes,
                                s.allocated_bytes) for s in samples),
                              copied_bytes=latest.copied_bytes, in_place=False)
        stage["scope"] = latest.scope
        if recovery:
            stage["measurement"] = "once_per_recovery"
        yield stage


def _pack(ptr, size, type_id, rows):
    header = HEADER.pack(b"PCF1", type_id, rows)
    return b"".join((header, (ctypes.c_uint8 * size).from_address(ptr.value)))


def _unpack(frame, type_id, rows):
    if len(frame) < FRAME_HEADER or HEADER.unpack_from(frame) != (b"PCF1", type_id, rows):
        raise ValueError("invalid pcodec frame header")
    # The caller retains the frame through the native read.
    return ctypes.cast(ctypes.c_char_p(frame), ctypes.c_void_p).value + FRAME_HEADER


class Pcodec:
    def __init__(self, root: Path):
        self.lib = library(root, "pcodec-native", "libbasebench_pcodec_adapter.so")
        L = self.lib
        L.bb_pcodec_encode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.POINTER(_Config), ctypes.c_int,
                                       ctypes.POINTER(ctypes.c_size_t), ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_size_t),
                                       ctypes.POINTER(_Measurements)]
        L.bb_pcodec_encode.restype = ctypes.c_int
        L.bb_pcodec_decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_size_t,
                                       ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_size_t),
                                       ctypes.POINTER(_Measurements)]
        L.bb_pcodec_decode.restype = ctypes.c_int
        L.bb_pcodec_free.argtypes = [ctypes.c_void_p]
        L.bb_pcodec_free.restype = None
        self.last_error = L.bb_pcodec_error
        self.last_error.argtypes = [ctypes.c_int]
        self.last_error.restype = ctypes.c_char_p

    def encode(self, values: bytes, dtype: str, rows: int, route="standalone", *,
               page_rows=DEFAULT_PAGE_ROWS, page_counts=None, conv1_order=None,
               compression_level=DEFAULT_COMPRESSION_LEVEL, enable_8_bit=False,
               mode=None, delta=None, delta_order=None, int_base=0, float_base=1.0, quant_bits=0,
               uniform_type=False):
        if len(values) != rows * WIDTHS[dtype]:
            raise ValueError("Pcodec input size differs from its dtype and row count")
        ptr, size, measured = ctypes.c_void_p(), ctypes.c_size_t(), _Measurements()
        type_id = TYPE_CODES[dtype]
        mode = mode if mode is not None else "dict" if route == "dict" else "auto"
        delta = delta if delta is not None else "conv1" if route == "conv1" or conv1_order is not None else "auto"
        order = ((DEFAULT_CONV1_ORDER if conv1_order is None else conv1_order) if delta == "conv1"
                 else (delta_order or 0))
        cfg = _Config(compression_level, MODES[mode], DELTAS[delta], order, quant_bits, enable_8_bit,
                      int_base & ((1 << (WIDTHS[dtype] * 8)) - 1), float_base, page_rows)
        counts = (ctypes.c_size_t * len(page_counts))(*page_counts) if page_counts else None
        rc = self.lib.bb_pcodec_encode(values, rows, type_id, ROUTES[route], ctypes.byref(cfg), uniform_type, counts,
                                       len(page_counts) if page_counts is not None else 0,
                                       ctypes.byref(ptr), ctypes.byref(size), ctypes.byref(measured))
        if rc:
            raise RuntimeError(f"pcodec encode failed ({rc}): {self.last_error(rc).decode()}")
        try:
            frame, packed = measure(_pack, ptr, size.value, type_id, rows)
        finally:
            self.lib.bb_pcodec_free(ptr)
        stages = []
        if route == "wrapped":
            native_size = native_payload_size(frame, route)
            stages.append(Stage("pcodec_wrapped_pages", "framing",
                                Timing(measured.framing.wall_ns, measured.framing.cpu_ns),
                                native_size, size.value, measured.frame_buffer_bytes, native_size))
        stages.append(Stage("pcodec_frame", "framing", packed, size.value, len(frame),
                            len(frame) + FRAME_HEADER, len(frame)))
        return Result(frame, Timing(measured.codec.wall_ns, measured.codec.cpu_ns), tuple(stages))

    def decode(self, frame: bytes, dtype: str, rows: int, route="standalone"):
        type_id = TYPE_CODES[dtype]
        payload, parsed = measure(_unpack, frame, type_id, rows)
        ptr, count, measured = ctypes.c_void_p(), ctypes.c_size_t(), _Measurements()
        payload_size = len(frame) - FRAME_HEADER
        rc = self.lib.bb_pcodec_decode(payload, payload_size, type_id, ROUTES[route], rows,
                                       ctypes.byref(ptr), ctypes.byref(count), ctypes.byref(measured))
        if rc:
            raise RuntimeError(f"pcodec decode failed ({rc}): {self.last_error(rc).decode()}")
        try:
            if count.value != rows:
                raise ValueError("Pcodec recovered an unexpected number of values")
            restored, copied = measure(ctypes.string_at, ptr, count.value * WIDTHS[dtype])
        finally:
            self.lib.bb_pcodec_free(ptr)
        stages = [Stage("pcodec_frame", "framing", parsed, len(frame), payload_size, 0, 0)]
        if route == "wrapped":
            stages.append(Stage("pcodec_wrapped_pages", "framing",
                                Timing(measured.framing.wall_ns, measured.framing.cpu_ns),
                                payload_size, len(restored), measured.frame_buffer_bytes, len(restored)))
        stages.append(Stage("pcodec_copy_output", "adapter", copied, len(restored), len(restored),
                            len(restored), len(restored)))
        return Result(restored, Timing(measured.codec.wall_ns, measured.codec.cpu_ns), tuple(stages))
