from __future__ import annotations

import ctypes as C
import struct
from dataclasses import replace

from .native import (BufferResult, Timing, bind, copy_decoded_values, float_option, int_option,
                     library, measure, pack_buffer, require_success, restore_samples)

CODECS = {
    "44": "CAMEO", "45": "CAMEO-AGG", "46": "CAMEO-FG", "47": "CAMEO-FG-AGG",
    "48": "VW", "49": "PIP", "50": "TP", "51": "SWAB", "53": "DCT",
}
PREFIX_SELECTIONS = {"44", "48", "49", "50", "51"}
LINE_PREFIX = "cameo_line_prefix"
LIMIT = 65536
DCT_HEADER = 32
DCT_LIMIT = (1 << 32) - 1
DCT_TYPES = {"float32": "<f", "float64": "<d"}
MODES = {"44": 0, "45": 1, "46": 2, "47": 3, "48": 0, "49": 1, "50": 2, "51": 3, "53": 5}


class CameoOptions(C.Structure):
    _fields_ = [(name, C.c_int) for name in ("variant", "lags", "hops", "kappa", "threads")] + [("threshold", C.c_double)]


class OtherOptions(C.Structure):
    _fields_ = [("algorithm", C.c_int), ("lags", C.c_int)] + [
        (name, C.c_double) for name in ("acf_threshold", "swab_error", "fraction")]


class Execution(C.Structure):
    _fields_ = [(name, C.c_int) for name in (
        "requested_threads", "configured_threads", "max_team_threads", "nested_level", "kernel_entered")]
    _fields_ += [(name, C.c_uint64) for name in ("parallel_regions", "parallel_tasks", "serial_neighbor_tasks", "worker_mask")]
    _fields_ += [("worker_tasks", C.c_uint64 * 64), ("workspace_peak_bytes", C.c_uint64)]


def options(selection, params):
    if int(selection) <= 47:
        limit = 64 if selection in ("46", "47") else 1
        grouping = {}
        if selection in ("45", "47"):
            grouping["kappa"] = int_option(params, "kappa", 4, 1, 64)
        elif selection == "44" and "kappa" in params:
            grouping["kappa"] = int_option(params, "kappa", 0, 0, LIMIT)
        elif "kappa" in params:
            raise ValueError("kappa is not supported by CAMEO-FG")
        return {"format": "CAM1", "native_threads": int_option(params, "native_threads", 1, 1, limit),
                "lags": int_option(params, "lags", 16, 1, 64),
                "hops": int_option(params, "hops", 8, 0, 64), **grouping,
                "threshold": float_option(params, "threshold", 0.01, positive=True, high=2)}
    operation = params.get("operation", "swab")
    if selection == "51" and operation not in ("swab", "bottom_up"):
        raise ValueError("SWAB operation must be swab or bottom_up")
    if selection != "51" and "operation" in params:
        raise ValueError("operation is only available for SWAB")
    prefix = {}
    if "kappa" in params:
        if selection not in PREFIX_SELECTIONS or operation == "bottom_up":
            raise ValueError("kappa is available for VW, PIP, TP and the SWAB sliding window")
        prefix["kappa"] = int_option(params, "kappa", 0, 0, LIMIT)
    return {"format": "COF1", "native_threads": 1,
            **({"operation": operation} if selection == "51" else {}), **prefix,
            "lags": int_option(params, "lags", 16, 1, 64),
            "acf_threshold": float_option(params, "acf_threshold", 0.01, positive=True, high=2),
            "swab_error": float_option(params, "swab_error", 0.5, low=0, positive=operation != "bottom_up"),
            "fraction": float_option(params, "fraction", 0.9, low=0, high=1)}


def line_prefix_rows(rows, info):
    kappa = info.get("kappa", 0)
    prefix = rows - rows % kappa if kappa else rows
    if not prefix:
        raise ValueError("kappa leaves no complete group in the line simplification window")
    return prefix


class Codec:
    def __init__(self, root, selection, dtype="float64"):
        self.name = CODECS[selection]
        self.mode = MODES[selection]
        self.cameo = int(selection) <= 47
        self.prefix_grouping = selection in PREFIX_SELECTIONS
        p, z = C.c_void_p, C.c_size_t
        project, prefix = ("cameo-native", "cameo") if self.cameo else ("cameo-other", "co")
        name = "libcameo_c.so" if self.cameo else "libcameo_other_c.so"
        lib = library(root, project, name)
        self.dct = selection == "53"
        if self.dct:
            binary32 = dtype == "float32"
            self.sample_type = C.c_float if binary32 else C.c_double
            suffix = "f32" if binary32 else "f64"
            self._bound = bind(lib, "co_dct_bound_f32" if binary32 else "co_dct_bound", [z], z)
            self._forward = bind(lib, f"co_dct_forward_{suffix}", [p, z, C.c_double, p, C.POINTER(z)])
            self._header = bind(lib, "co_dct_frame_header", [p, z, z, C.c_double, C.c_int], z)
            self._unpack = bind(lib, f"co_dct_unpack_{suffix}", [p, z, p, z, C.POINTER(z)])
            self._inverse = bind(lib, f"co_dct_inverse_{suffix}", [p, z])
            return
        self._bound = bind(lib, f"{prefix}_bound", [z], z)
        if self.cameo:
            self._model = bind(lib, "cameo_build_model", [p, z, C.POINTER(CameoOptions), p, p, C.POINTER(Execution)])
            self._pack = bind(lib, "cameo_pack", [p, z, C.POINTER(CameoOptions), p, p, z, C.POINTER(z)])
            self._unpack = bind(lib, "cameo_unpack", [p, z, z, p, p, z, C.POINTER(z)])
            self._interpolate = bind(lib, "cameo_interpolate", [p, p, z, p])
        else:
            self._decode = bind(lib, "co_decode", [p, z, p, z, C.POINTER(z)])
            self._encode = bind(lib, "co_encode", [p, z, C.POINTER(OtherOptions), p, z, C.POINTER(z)])

    def encode(self, values, rows, info):
        if self.dct:
            return self._encode_dct(values, rows, info["fraction"])
        stages = ()
        prefix = line_prefix_rows(rows, info) if self.prefix_grouping else rows
        if prefix != rows:
            original_bytes = len(values)
            values, trimmed = measure(lambda: values[:prefix * 8])
            size = len(values)
            stages = ((LINE_PREFIX, trimmed, original_bytes, size, size),)
            rows = prefix
        if not self.cameo:
            mode = 6 if self.name == "SWAB" and info["operation"] == "bottom_up" else self.mode
            opts = OtherOptions(mode, info["lags"], info["acf_threshold"], info["swab_error"], info["fraction"])
            result = pack_buffer(self._bound(rows), f"{self.name} encode", self._encode, values, rows, C.byref(opts),
                                 copy_stage="cof_copy_encoded_frame")
            if not stages:
                return result
            return replace(result, options={**result.options,
                           "adapter_stages": stages + result.options["adapter_stages"]})
        group_rows = info["kappa"] if self.mode & 1 else 1
        opts = CameoOptions(self.mode, info["lags"], info["hops"], group_rows, info["native_threads"], info["threshold"])
        execution = Execution()
        count = self._bound(rows)
        if not count:
            raise ValueError(f"{self.name} has no supported buffer size for this input")
        keep, model = (C.c_uint8 * rows)(), (C.c_double * rows)()
        model_bytes = C.sizeof(keep) + C.sizeof(model)
        rc, timing = measure(self._model, values, rows, C.byref(opts), keep, model, C.byref(execution),
                             multithreaded=info["native_threads"] > 1)
        require_success(rc, f"{self.name} build model")

        def pack():
            out, used = C.create_string_buffer(count), C.c_size_t()
            rc = self._pack(model, rows, C.byref(opts), keep, out, count, C.byref(used))
            require_success(rc, f"{self.name} pack CAM1")
            return out, used.value

        (out, size), packed = measure(pack)
        frame, copied = measure(C.string_at, out, size)
        return BufferResult(frame, timing, model_bytes, {
            **{key: getattr(execution, key) for key in ("configured_threads", "max_team_threads", "parallel_tasks")},
            "workspace_peak_bytes": execution.workspace_peak_bytes + C.sizeof(keep),
            "adapter_stages": stages + (("cameo_frame_pack", packed, model_bytes, size, count),
                               ("cameo_copy_encoded_frame", copied, size, size, size)),
        })

    def decode(self, frame, rows):
        if self.dct:
            return self._decode_dct(frame, rows)
        if not self.cameo:
            return restore_samples(self._decode, self.name, frame, rows,
                                   variable_length=self.name == "SWAB" and frame[4:5] == b"\x03")

        def unpack():
            if len(frame) < 24:
                raise RuntimeError(f"{self.name} CAM1 header is incomplete")
            dense = frame[5] == 1
            kept = min(rows, struct.unpack_from("<I", frame, 12)[0])
            values = (C.c_double * kept)()
            indices = None if dense else (C.c_uint32 * kept)()
            count = C.c_size_t()
            rc = self._unpack(frame, len(frame), rows, indices, values, kept, C.byref(count))
            require_success(rc, f"{self.name} unpack CAM1")
            return values, indices, count.value

        (kept, indices, count), unpacked = measure(unpack)
        model_bytes = C.sizeof(kept) + (0 if indices is None else C.sizeof(indices))
        if indices is None:
            out, timing, codec_bytes = kept, unpacked, model_bytes
        else:
            out = (C.c_double * rows)()
            rc, timing = measure(self._interpolate, indices, kept, count, out)
            require_success(rc, f"{self.name} interpolate")
            codec_bytes = C.sizeof(out)
        restored = copy_decoded_values(out, C.sizeof(out), timing, codec_bytes)
        return replace(restored, options={
            "adapter_stages": (("cameo_frame_unpack", unpacked, len(frame), model_bytes, model_bytes),
                               *restored.options["adapter_stages"]),
        })

    def _encode_dct(self, values, rows, fraction):
        capacity = self._bound(rows)
        if not capacity:
            raise ValueError("DCT has no supported buffer size for this input")
        frame, kept = C.create_string_buffer(capacity), C.c_size_t()
        rc, native = measure(self._forward, values, rows, fraction, C.byref(frame, DCT_HEADER), C.byref(kept))
        require_success(rc, "DCT encode")
        size, packed = measure(self._header, frame, rows, kept.value, fraction, self.sample_type is C.c_float)
        output, copied = measure(C.string_at, frame, size)
        return BufferResult(output, native, capacity, {"adapter_stages": (
            ("dct_frame_pack", packed, size - DCT_HEADER, size, 0),
            ("cof_copy_encoded_frame", copied, size, size, size),
        )})

    def _decode_dct(self, frame, rows):
        def unpack():
            coeff, count = (self.sample_type * rows)(), C.c_size_t()
            rc = self._unpack(frame, len(frame), coeff, rows, C.byref(count))
            require_success(rc, "DCT decode frame")
            if count.value != rows:
                raise RuntimeError(f"DCT recovered {count.value} rows; expected {rows}")
            return coeff

        coeff, unpacked = measure(unpack)
        size = C.sizeof(coeff)
        timing = unpacked
        if frame[5]:
            rc, timing = measure(self._inverse, coeff, rows)
            require_success(rc, "DCT decode")
        restored = copy_decoded_values(coeff, size, timing, 0)
        return replace(restored, options={"adapter_stages": (
            ("dct_frame_unpack", unpacked, len(frame), size, size),
            *restored.options["adapter_stages"],
        )})
