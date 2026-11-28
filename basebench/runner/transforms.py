from __future__ import annotations

import ctypes as C
from dataclasses import replace
import math
import struct

from .native import BufferResult, Timing, bind, copy_decoded_values, float_option, int_option, library, measure, require_success

CODECS = {"52": "DFT", "54": "DWT", "55": "WaveletPacket", "56": "DWT-hard", "57": "DWT-soft",
          "58": "DST-II", "59": "Hartley", "60": "PMC-MR", "61": "PAA", "62": "Swing"}
LIMIT = 10_000_000
MODES = dict(zip(CODECS, (3, 5, 7, 8, 9, 10, 11, 1, 2, 6), strict=True))
NORMS = {"backward": 0, "ortho": 1, "forward": 2}

HAAR_MODES = (5, 7, 8, 9)
SPECTRUM_MODES = (3, 10, 11)
MODEL_MODES = (1, 6)
HAAR_SELECTIONS = {key for key, mode in MODES.items() if mode in HAAR_MODES}
SPECTRUM_SELECTIONS = {key for key, mode in MODES.items() if mode in SPECTRUM_MODES}
BOUNDARIES = {mode: i for i, mode in enumerate((
    "zero", "constant", "symmetric", "periodic", "smooth", "periodization",
    "reflect", "antisymmetric", "antireflect",
))}


class Options(C.Structure):
    _fields_ = [("block_size", C.c_uint32), ("keep_fraction", C.c_double),
                ("level", C.c_int), ("norm", C.c_int), ("epsilon", C.c_double)]


class StageTime(C.Structure):
    _fields_ = [("wall_ns", C.c_uint64), ("cpu_ns", C.c_uint64)]

    def timing(self):
        return Timing(self.wall_ns, self.cpu_ns)


class StageReport(C.Structure):
    _fields_ = [(name, StageTime) for name in ("codec", "frame", "prepare")] + [
        (name, C.c_size_t) for name in ("workspace_bytes", "coefficient_bytes", "retained_bytes", "adapted_bytes")]


def options(selection, params, values=None, dtype="float64"):
    mode = MODES[selection]
    frame = params.get("format", "TSF2")
    if frame != "TSF2":
        raise ValueError("transform format must be TSF2")
    if "segments" in params:
        if mode != 2:
            raise ValueError("segments is a PAA option")
        if params.keys() - {"format", "segments", "block_rows"}:
            raise ValueError("PAA with a fixed segment count accepts segments, block_rows and format")
        segments = int_option(params, "segments", 1, 1, LIMIT)
        rows = len(values) // 8 if values is not None else LIMIT
        block = int_option(params, "block_rows", rows, 1, LIMIT)
        if values is not None and segments > (rows % block or min(rows, block)):
            raise ValueError("PAA segments cannot exceed the row count of any block, including the tail")
        return {"format": frame, "native_threads": 1, "segments": segments, "block_rows": block}
    wavelet = mode in HAAR_MODES
    norm = params.get("norm", "ortho" if wavelet else "backward")
    if type(norm) is not str or norm not in NORMS or (wavelet and norm != "ortho"):
        raise ValueError("use ortho for Haar wavelets; other transforms support backward, ortho and forward")
    boundary = params.get("boundary", "symmetric")
    if "boundary" in params and (not wavelet or not isinstance(boundary, str) or boundary not in BOUNDARIES):
        raise ValueError("boundary is a Haar mode: " + ", ".join(BOUNDARIES))
    epsilon_max = 1e20
    if mode in (8, 9):
        epsilon_max = float.fromhex("0x1.fffffep127") if dtype == "float32" else None
    settings = {"format": "TSF2", "native_threads": 1,
            "block_rows": int_option(params, "block_rows", 256, 1, 65536),
            "keep_fraction": float_option(params, "keep_fraction", .125, low=0, high=1),
            "level": int_option(params, "level", -1, -1, 16), "norm": norm,
            "epsilon": float_option(params, "epsilon", .001, low=0, high=epsilon_max)}

    orthogonalize = params.get("orthogonalize", norm == "ortho")
    if "orthogonalize" in params and (mode != 10 or type(orthogonalize) is not bool):
        raise ValueError("orthogonalize is a boolean option for DST-II")
    if mode == 10:
        settings["orthogonalize"] = orthogonalize
    if wavelet:
        settings["boundary"] = boundary
        if values is not None and boundary in ("reflect", "antireflect") and settings["level"] > 0:
            rows = len(values) // (4 if dtype == "float32" else 8)
            block = settings["block_rows"]
            shortest = rows % block or min(rows, block)
            if shortest <= 1 << (settings["level"] - 1):
                raise ValueError(f"Haar {boundary} requires at least two values at every decomposition step")
    return settings


def validate(selection, values, settings, dtype="float64"):
    numbers = struct.iter_unpack("<f" if dtype == "float32" else "<d", values)
    if selection in (SPECTRUM_SELECTIONS | HAAR_SELECTIONS | {"61"}):
        if any(not math.isfinite(x) for x, in numbers):
            raise ValueError(f"transform input requires finite {dtype} values")
    elif any(not abs(x) <= 1e20 for x, in numbers):
        raise ValueError(f"transform input requires finite {dtype} with magnitude at most 1e20")


class Codec:
    def __init__(self, root, selection, dtype="float64"):
        self.binary32 = dtype == "float32"
        self.name, self.mode = CODECS[selection], MODES[selection]
        lib = library(root, "timeseries-native", "libts_c_core.so")
        p, z = C.c_void_p, C.c_size_t
        self._bound = bind(lib, "ts_bound_ex", [z], z)
        haar_suffix = "_f32" if self.binary32 and self.mode in HAAR_MODES else ""
        self._haar_bound = bind(lib, f"ts_haar_bound{haar_suffix}", [C.c_int, z, C.POINTER(Options), C.c_int], z)
        self._encode_blocks = bind(lib, "ts_c_encode_blocks",
                                   [C.c_int, p, z, C.POINTER(Options), C.c_int, C.c_int, C.c_int,
                                    p, z, C.POINTER(z), C.POINTER(StageReport)])
        self._decode_blocks = bind(lib, "ts_c_decode_blocks",
                                   [p, z, p, z, z, C.POINTER(z), C.c_int, C.c_int, C.POINTER(StageReport)])
        self._paa_bound = bind(lib, "ts_paa_bound", [z, z, z], z)
        self._paa_encode = bind(lib, "ts_c_encode_paa_staged", [p, z, z, z, p, z, C.POINTER(z), C.POINTER(StageReport)])

    def encode(self, values, rows, info):
        if self.mode == 2 and "segments" in info:
            block, segments = info["block_rows"], info["segments"]
            return self._pack_staged(values, self._paa_bound(rows, block, segments), f"{self.name} encode",
                                     self._paa_encode, (values, rows, block, segments))
        opts = Options(info["block_rows"], info["keep_fraction"], info["level"], NORMS[info["norm"]], info["epsilon"])
        if self.mode in HAAR_MODES:
            boundary = BOUNDARIES[info["boundary"]]
            capacity = self._haar_bound(self.mode, rows, C.byref(opts), boundary)
            if not capacity:
                raise ValueError("Haar settings exceed the TSF2 frame size limit")
            label = f"{self.name} encode"
            if self.mode == 9 and not info["epsilon"]:
                label += " (zero threshold requires nonzero detail coefficients)"
            return self._pack_blocks(values, rows, opts, capacity, label, boundary, False)
        return self._pack_blocks(values, rows, opts, self._bound(rows), f"{self.name} encode", -1,
                                 info.get("orthogonalize", False))

    def _pack_blocks(self, values, rows, opts, capacity, label, boundary, orthogonalize):
        args = (self.mode, values, rows, C.byref(opts), self.binary32, boundary, orthogonalize)
        return self._pack_staged(values, capacity, label, self._encode_blocks, args, prepare_haar=boundary >= 0)

    def _pack_staged(self, values, capacity, label, encode, args, *, prepare_haar=False):
        out, allocated = measure(C.create_string_buffer, capacity)
        count, report = C.c_size_t(), StageReport()
        rc = encode(*args, out, capacity, C.byref(count), C.byref(report))
        require_success(rc, label)
        size = count.value
        frame, copied = measure(C.string_at, out, size)
        stages = []
        if prepare_haar:
            stages.append(("tsf2_prepare_haar_input", report.prepare.timing(), len(values), len(values), report.workspace_bytes))
        framed = Timing(report.frame.wall_ns + allocated.wall_ns, report.frame.cpu_ns + allocated.cpu_ns)
        pack_stage = "tsf2_pack_model" if self.mode in MODEL_MODES else "tsf2_pack_coefficients"
        stages.extend(((pack_stage, framed, report.retained_bytes, size, capacity),
                       ("transform_copy_encoded_frame", copied, size, size, size)))
        details = {"adapter_stages": stages, "codec_output_bytes": report.coefficient_bytes}
        if self.mode in MODEL_MODES:
            details["workspace_peak_bytes"] = report.workspace_bytes
        return BufferResult(frame, report.codec.timing(), None, details)

    def decode(self, frame, rows):
        if len(frame) < 40 or frame[:4] != b"TSF2" or struct.unpack_from("<I", frame, 4)[0] != self.mode:
            raise ValueError(f"invalid {self.name} frame")
        element = C.c_float if self.binary32 else C.c_double
        values, used = (element * rows)(), C.c_size_t()
        report = StageReport()
        rc = self._decode_blocks(frame, len(frame), values, rows, rows, C.byref(used), self.binary32,
                                 self.mode in HAAR_MODES, C.byref(report))
        require_success(rc, f"{self.name} decode")
        if used.value != rows:
            raise RuntimeError(f"{self.name} recovered {used.value} rows; expected {rows}")
        restored = copy_decoded_values(values, C.sizeof(values), report.codec.timing(), C.sizeof(values))
        unpack_stage = "tsf2_unpack_model" if self.mode in MODEL_MODES else "tsf2_unpack_coefficients"
        return replace(restored, options={
            "retained_coefficient_bytes": report.retained_bytes,
            "adapter_stages": ((unpack_stage, report.frame.timing(), len(frame),
                                report.coefficient_bytes, report.workspace_bytes),
                               *restored.options["adapter_stages"]),
        })
