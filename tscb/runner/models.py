from __future__ import annotations

import ctypes as C
import math
import struct
import sys
from dataclasses import replace

from . import apca, spline
from .table import Layout
from .native import BufferResult, bind, copy_decoded_values, float_option, int_option, library, measure, pack_buffer, require_success

CODECS = {
    "63": "Greedy PLR", "64": "Optimal PLR", "65": "APCA (Adaptive Predictive)",
    "66": "SplineOP", "67": "SplineOP / pruning-v1", "68": "SplineOP / pruning-v2",
    "69": "SplineOP / iterated", "70": "SplineOP / iterated-pruning-v1",
    "71": "SplineOP / iterated-pruning-v2", "72": "SplineOP / constrained",
    "73": "PiecewiseLinearTimeSeriesApproximation DP", "74": "PiecewiseLinearTimeSeriesApproximation Heuristic1",
    "75": "PiecewiseLinearTimeSeriesApproximation Heuristic2", "76": "PiecewiseLinearTimeSeriesApproximation TopDown",
    "77": "PiecewiseLinearTimeSeriesApproximation Alternate Flat", "78": "PiecewiseLinearTimeSeriesApproximation Alternate Linear",
}
LIMIT = 10_000_000
PLR_SELECTIONS = {"63", "64"}
PIECEWISE_MODES = dict(zip((str(i) for i in range(73, 79)), (0, 4, 5, 1, 2, 3), strict=True))


class Segment(C.Structure):
    _fields_ = [(k, C.c_double) for k in ("start", "stop", "slope", "intercept")]


class PiecewiseOptions(C.Structure):
    _fields_ = [(k, C.c_int) for k in ("mode", "degree_min", "degree_max", "budget")]


class PiecewiseSegment(C.Structure):
    _fields_ = [(name, C.c_uint32) for name in ("start", "end", "degree")] + [("coefficients", C.c_double * 3)]


class Blob(C.Structure):
    _fields_ = [("data", C.c_void_p), ("size", C.c_size_t)]


def options(selection, params, values, rows, timestamps=None, columns=1, *, coordinates=None):
    n = int(selection)
    if not 1 <= rows <= LIMIT:
        raise ValueError(f"{CODECS[selection]} requires 1 to {LIMIT} rows per window")
    maximum = None if n >= 73 else 1e150 if 66 <= n <= 72 else 1e100
    if any(not math.isfinite(x) or (maximum is not None and abs(x) > maximum)
           for x, in struct.iter_unpack("<d", values)):
        bound = "" if maximum is None else f" with magnitude up to {maximum:g}"
        raise ValueError(f"{CODECS[selection]} requires finite float64 values{bound}")
    if n < 65:
        explicit = timestamps is not None or coordinates is not None
        if coordinates is not None:
            if len(coordinates) != rows * 8:
                raise ValueError("PLR requires one float64 coordinate per value")
            last = None
            for x, in struct.iter_unpack("<d", coordinates):
                if not math.isfinite(x) or x == sys.float_info.max or (last is not None and x <= last):
                    raise ValueError("PLR coordinates must be finite, strictly increasing and less than the largest float64 value")
                last = x
        if timestamps is not None:
            if len(timestamps) != rows * 8:
                raise ValueError("PLR requires one timestamp per value")
            last = None
            for tick, in struct.iter_unpack("<q", timestamps):
                if tick % 1000 or abs(tick // 1000) > 10**12 or (last is not None and tick <= last):
                    raise ValueError("PLR requires strictly increasing whole Unix seconds with magnitude up to 1e12")
                last = tick
        operation = params.get("operation", "batch")
        if operation not in ("batch", "stream"):
            raise ValueError("PLR operation must be batch or stream")
        form = "PLRXY2" if explicit else "plr-model-v1"
        result = {"format": form, "operation": operation, "explicit_axis": explicit, "axis_origin_seconds": 0,
                  "gamma": float_option(params, "gamma", 0.0, low=0, high=1e100)}
        if result["gamma"]:
            gamma = result["gamma"]
            if any(x + gamma == x or x - gamma == x for x, in struct.iter_unpack("<d", values)):
                raise ValueError("PLR gamma is too small to change a float64 input value")
    elif n == 65:
        result = apca.options(params)
    elif selection in spline.SELECTIONS:
        result = spline.options(selection, params, rows, columns)
    else:
        if rows > 65535:
            raise ValueError("PiecewiseLinearTimeSeriesApproximation window is too large for this version")
        origin = 0
        if coordinates is not None and (len(coordinates) != rows * 8 or any(
                not math.isfinite(x) for x, in struct.iter_unpack("<d", coordinates))):
            raise ValueError("Piecewise requires one finite float64 coordinate per row")
        if timestamps is not None:
            origin = struct.unpack_from("<q", timestamps)[0] // 1000
            for tick, in struct.iter_unpack("<q", timestamps):
                seconds = tick // 1000 - origin
                if tick % 1000 or int(float(seconds)) != seconds:
                    raise ValueError("Piecewise requires whole-second timestamps with exactly representable coordinates")
        mode = PIECEWISE_MODES[selection]
        if mode in (0, 1):
            low = int_option(params, "degree_min", 0, 0, 2)
            high = int_option(params, "degree_max_exclusive", max(low + 1, 2), low + 1, 3)
        else:
            low, high = (0, 1) if mode == 2 else (1, 2) if mode == 3 else (0, 2)
        budget_min = max(low + 1, 2 if mode in (3, 4) else 1)
        explicit = timestamps is not None or coordinates is not None
        result = {"format": "PLX2" if explicit else "piecewise-model-v1", "degree_min": low,
                  "degree_max_exclusive": high,
                  "budget": int_option(params, "budget", 8, budget_min, 65535),
                  "work_bytes": int_option(params, "work_bytes", 256 << 20, 1, sys.maxsize),
                  "explicit_axis": explicit, "axis_origin_seconds": origin}
        if coordinates is not None:
            result["coordinate_axis_dtype"] = "float64"
    return {"native_threads": 1, **result}


class Codec:
    def __init__(self, root, selection):
        self.selection, self.name = selection, CODECS[selection]
        self.n = int(selection)
        if self.n < 65 or self.n >= 73:
            self.axis = Layout(root)
        p, z, d, i = C.c_void_p, C.c_size_t, C.c_double, C.c_int
        native_out = [p, z, C.POINTER(z)]
        if self.n < 65:
            lib = library(root, "plr-native", "libplr_c.so")
            self._fit = bind(lib, "plr_c_fit",
                             [p, z, d, i, C.POINTER(Segment), z, C.POINTER(z)])
            self._pack = bind(lib, "plr_pack", [z, C.POINTER(Segment), z, *native_out])
            self._decode = bind(lib, "plr_decode", [p, z, p, z, z, C.POINTER(z)])
            self._fit_xy = bind(lib, "plr_c_fit_xy", [p, p, z, d, i, C.POINTER(Segment), z, C.POINTER(z)])
            self._fit_events = bind(lib, "plr_c_fit_events",
                [p, p, z, d, i, C.POINTER(Segment), z, C.POINTER(z), C.POINTER(z)])
            self._pack_xy = bind(lib, "plr_pack_xy", [p, z, C.POINTER(Segment), z, *native_out])
            self._decode_xy = bind(lib, "plr_decode_xy", [p, z, p, p, z, z, C.POINTER(z)])
        elif self.n == 65:
            self.apca = apca.Codec(root)
        elif selection in spline.SELECTIONS:
            self.spline = spline.Codec(root, selection)
        else:
            lib = library(root, "piecewise-linear-native", "libpl_cpp.so")
            self._fit = bind(lib, "pl_cpp_fit_ex", [p, p, z, C.POINTER(PiecewiseOptions), z, p, z, C.POINTER(z)])
            self._store = bind(lib, "pl_store_ex", [p, z, z, p, C.POINTER(Blob)])
            self._estimate = bind(lib, "pl_work_estimate", [z, C.POINTER(PiecewiseOptions)], z)
            self._decode = bind(lib, "pl_decode_ex", [p, z, p, z, z, C.POINTER(z)])
            self._free = bind(lib, "pl_free", [p], None)

    def _piecewise_options(self, info):
        return PiecewiseOptions(PIECEWISE_MODES[self.selection], info["degree_min"], info["degree_max_exclusive"], info["budget"])

    def check_workspace(self, rows, info):
        required = self._estimate(rows, C.byref(self._piecewise_options(info)))
        if required > info["work_bytes"]:
            raise ValueError(f"{self.name} needs an estimated {required} work bytes; work_bytes is {info['work_bytes']}")
        return required

    def gamma(self, values, requested):
        if requested > 0:
            return requested
        low, high = math.inf, -math.inf
        for x, in struct.iter_unpack("<d", values):
            low, high = min(low, x), max(high, x)
        return max((high - low) * .01, max(1., abs(low), abs(high)) * sys.float_info.epsilon * 4)

    def encode(self, values, rows, info, timestamps=None, *, coordinates=None):
        if self.n < 65:
            gamma, preparation = measure(self.gamma, values, info["gamma"])
            models, count = (Segment * rows)(), C.c_size_t()
            stages = [("gamma_prepare", preparation, len(values) if not info["gamma"] else 8, 8, 0)]
            fit_args = (values, rows, gamma, self.n - 63, models, rows, C.byref(count))
            x = coordinates
            if info["explicit_axis"]:
                if x is None:
                    x, axis_time = self.axis.piecewise_coordinates(rows, timestamps, 0)
                    stages.append(("prepare_float64_coordinates", axis_time, len(timestamps), rows * 8, rows * 8))
            emissions = None
            if info["operation"] == "stream":
                emissions = (C.c_size_t * rows)()
                rc, timing = measure(self._fit_events, x, *fit_args, emissions)
            elif x is not None:
                rc, timing = measure(self._fit_xy, x, *fit_args)
            else:
                rc, timing = measure(self._fit, *fit_args)
            require_success(rc, f"{self.name} fit")
            operation = f"{self.name} model storage"
            if x is not None:
                packed = pack_buffer(24 + 32 * count.value + 8 * rows, operation,
                                     self._pack_xy, x, rows, models, count.value)
            else:
                capacity = 8 + 24 * count.value
                packed = pack_buffer(capacity, operation, self._pack, rows, models, count.value)
            storage_bytes = count.value * C.sizeof(Segment) + (rows * 8 if x is not None else 0)
            stages.append(("model_storage", packed.timing, storage_bytes, len(packed.data), packed.buffer_bytes))
            details = {"effective_gamma": gamma, "segments": count.value, "adapter_stages": stages}
            if emissions is not None:
                details["segment_emission_rows"] = emissions[:count.value]
            return replace(packed, timing=timing, options=details)
        if self.n == 65:
            return self.apca.encode(values, rows, info)
        if self.selection in spline.SELECTIONS:
            return self.spline.encode(values, rows, info)
        opts = self._piecewise_options(info)
        stages = []
        x = coordinates
        if x is None:
            x, axis_time = self.axis.piecewise_coordinates(rows, timestamps, info["axis_origin_seconds"])
            stages.append(("prepare_float64_coordinates", axis_time, len(timestamps or b""), rows * 8, rows * 8))
        capacity = max(rows, info["budget"] + 1)
        model, count = (PiecewiseSegment * capacity)(), C.c_size_t()
        rc, timing = measure(self._fit, x, values, rows, C.byref(opts), info["work_bytes"], model, capacity, C.byref(count))
        require_success(rc, f"{self.name} fit")
        saved_axis = x if info["explicit_axis"] else None

        def store():
            out = Blob()
            require_success(self._store(model, count.value, rows, saved_axis, C.byref(out)), f"{self.name} model storage")
            try:
                return C.string_at(out.data, out.size)
            finally:
                self._free(out.data)

        frame, storage_time = measure(store)
        model_bytes = count.value * C.sizeof(PiecewiseSegment) + (rows * 8 if saved_axis is not None else 0)
        stages.append(("piecewise_model_storage", storage_time, model_bytes, len(frame), 2 * len(frame)))
        return BufferResult(frame, timing, C.sizeof(model), {"adapter_stages": stages, "segments": count.value})

    def decode(self, frame, rows, info):
        if self.n == 65:
            return self.apca.decode(frame, rows, info)
        if self.selection in spline.SELECTIONS:
            return self.spline.decode(frame, rows, info.get("value_columns", 1))
        out, count = (C.c_double * rows)(), C.c_size_t()
        args = (frame, len(frame), out, rows, rows, C.byref(count))
        fn = self._decode
        explicit = info.get("explicit_axis", False)
        x = (C.c_double * rows)() if self.n < 65 and explicit else None
        if x is not None:
            fn = self._decode_xy
            args = (*args[:3], x, *args[3:])
        rc, timing = measure(fn, *args)
        require_success(rc, f"{self.name} decode")
        if count.value != rows:
            raise RuntimeError(f"{self.name} recovered {count.value} rows; expected {rows}")
        options = {}
        if self.n >= 73 and explicit:
            if not frame.startswith(b"PLX2"):
                raise ValueError("Piecewise explicit coordinates require a PLX2 frame")
            offset = len(frame) - rows * 8
            x, elapsed = measure(lambda: frame[offset:offset + rows * 8])
            options["adapter_stages"] = (("extract_float64_coordinates", elapsed, rows * 8, rows * 8, rows * 8),)
        native_output_bytes = C.sizeof(out) + (rows * 8 if self.n < 65 and x is not None else 0)
        if x is not None:
            if info.get("coordinate_axis_dtype") == "float64":
                if self.n < 65:
                    x, elapsed = measure(C.string_at, x, rows * 8)
                    options["adapter_stages"] = (("copy_float64_coordinates", elapsed, rows * 8, rows * 8, rows * 8),)
                options["restored_coordinates"] = x
            else:
                axis, elapsed = self.axis.piecewise_timestamps(rows, x, info.get("axis_origin_seconds", 0))
                options["restored_axis"] = axis
                options["adapter_stages"] = (*options.get("adapter_stages", ()),
                                             ("restore_int64_coordinates", elapsed, len(axis), len(axis), 2 * len(axis)))
        result = copy_decoded_values(out, C.sizeof(out), timing, native_output_bytes)
        options["adapter_stages"] = (*options.get("adapter_stages", ()), *result.options["adapter_stages"])
        return replace(result, options=options)
