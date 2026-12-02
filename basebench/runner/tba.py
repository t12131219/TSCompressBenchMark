from __future__ import annotations

import ctypes as C
import math
import struct
from dataclasses import replace

from ..inputs.assessment import SourceInputReject
from ..metrics.stages import adapter_stage

from .native import BufferResult, bind, copy_decoded_values, float_option, int_option, library, measure
from .table import Layout

CODECS = {"86": "Kangaroo", "87": "PBEPLA-RR", "88": "ACTSD"}
BIT_PATTERN_DTYPES = {"86": "float64", "88": "float32"}
ACTSD_ENUMS = {"sfc": ("z", "c", "num"), "rule": ("front", "ham"), "profile": ("paper", "author2023")}


class Buffer(C.Structure):
    _fields_ = [("data", C.c_void_p), ("bytes", C.c_size_t), ("count", C.c_size_t)]


class KangarooOptions(C.Structure):
    _fields_ = [("history_window", C.c_size_t), ("use_erasure", C.c_int), ("reference_mode", C.c_int)]


class PbeplaOptions(C.Structure):
    _fields_ = [("eps", C.POINTER(C.c_double)), ("layers", C.c_size_t), ("resolutions", C.POINTER(C.c_uint)),
                ("has_source_range", C.c_int), ("source_min", C.c_double), ("source_max", C.c_double),
                ("max_delay", C.c_uint64), ("connected", C.c_int), ("symmetric_band", C.c_int)]


class PbeplaInfo(C.Structure):
    _fields_ = [(name, C.c_size_t) for name in ("value_count", "header_bytes", "payload_bytes")] + [
        ("layer_count", C.c_uint), ("layer_present", C.c_uint), ("max_delay", C.c_uint64),
        ("connected", C.c_int), ("symmetric_band", C.c_int), ("grid_min", C.c_double), ("grid_max", C.c_double),
        ("effective_eps", C.c_double * 16), ("resolutions", C.c_uint * 16), ("payload_bits", C.c_uint64 * 16),
        ("version", C.c_uint), ("flags", C.c_uint)]


class PbeplaReplayStats(C.Structure):
    _fields_ = [(name, C.c_size_t) for name in ("value_count", "buffer_slots", "source_passes", "numerical_retries")] + [
        ("effective_eps", C.c_double * 16), ("resolutions", C.c_uint * 16)]


def prepare_actsd_csv(root, prepared, policy, stages, keep_mask):
    missing = prepared.missing
    if not any(missing["before"]):
        return prepared if keep_mask else replace(prepared, missing={k: v for k, v in missing.items() if k != "mask"})
    if policy == "reject":
        raise SourceInputReject("ACTSD CSV contains an empty coordinate")
    values, timestamps = prepared.values, prepared.time_axis
    rows, columns = prepared.shape
    drop = policy == "drop"
    if columns == 2:
        mx, my = missing["mask"]
        prepare_missing = bind(library(root, "tsbenchmark-algorithms-native", "libtba_native.so"),
                               "tba_actsd_prepare_missing", [C.c_void_p, C.c_void_p, C.c_size_t,
                               C.c_void_p, C.c_void_p, C.c_int, C.c_void_p, C.c_void_p], C.c_size_t)

        def convert():
            out = C.create_string_buffer(len(values))
            out_time = C.create_string_buffer(len(timestamps)) if drop and timestamps is not None else None
            count = prepare_missing(values, timestamps, rows, mx, my, drop, out, out_time)
            return out[:8 * count], timestamps if out_time is None else out_time[:8 * count], count
    else:
        masks = missing["mask"]
        stride = columns * 4

        def convert():
            if drop:
                retained = [i for i, flags in enumerate(zip(*masks, strict=True)) if not any(flags)]
                result = b"".join(values[i * stride:(i + 1) * stride] for i in retained)
                axis = None if timestamps is None else b"".join(timestamps[i * 8:(i + 1) * 8] for i in retained)
                return result, axis, len(retained)
            out = bytearray(values)
            for col, mask in enumerate(masks):
                for row, is_missing in enumerate(mask):
                    if is_missing:
                        struct.pack_into("<I", out, row * stride + 4 * col, 0x7fc00000)
            return bytes(out), timestamps, rows

    (result, axis, count), timing = measure(convert)
    if stages is not None:
        time_bytes = len(timestamps) if drop and timestamps is not None else 0
        produced = len(result) + (len(axis) if time_bytes else 0)
        allocated = len(values) + time_bytes + produced if columns == 2 else None
        stage = adapter_stage(f"actsd_missing_{policy}", "forward",
                              [(timing.wall_ns, timing.cpu_ns, len(values) + time_bytes + columns * rows,
                                produced, allocated, allocated)], copied_bytes=2 * produced if columns == 2 else None, in_place=False)
        stage.update(scope="input_transform", measurement="once_per_window", reused_by="all_repetitions")
        stages.append(stage)
    missing = {k: v for k, v in missing.items() if k != "mask"}
    missing["after"] = (0,) * columns
    if keep_mask:
        missing["mask"] = (bytes(count),) * columns
    provenance = dict(prepared.provenance, actsd_missing_preparation=policy, actsd_dropped_rows=rows-count)
    provenance.pop("values_sha256", None)
    if drop:
        provenance.pop("time_sha256", None)
    return replace(prepared, values=result, time_axis=axis, shape=(count, columns), missing=missing, provenance=provenance)


def options(selection, params, values, rows, columns, timestamps):
    if not (1 if selection == "87" else 0) <= rows <= 16_000_000:
        raise ValueError("input row count is outside the supported range (up to 16000000 rows)")
    if selection == "88":
        if columns != 2:
            raise ValueError("ACTSD requires exactly two value columns")
        unexpected = params.keys() - ACTSD_ENUMS.keys() - {"phi", "theta", "sample_size", "block_rows", "segmentation", "seg_fallback", "missing"}
        if unexpected:
            raise ValueError(f"unsupported ACTSD parameter: {min(unexpected)}")
        native = {key: params.get(key, names[0]) for key, names in ACTSD_ENUMS.items()}
        for key, names in ACTSD_ENUMS.items():
            if native[key] not in names:
                raise ValueError(f"ACTSD {key} must be one of {', '.join(names)}")
        for key in ("phi", "theta"):
            native[key] = int_option(params, key, -1, -1, 65)
        if (native["phi"] == -1) != (native["theta"] == -1):
            raise ValueError("ACTSD phi and theta must both be automatic (-1) or both be in [0, 65]")
        for key, default in (("sample_size", 1000), ("block_rows", 8192)):
            native[key] = int_option(params, key, default, 0, 2**64 - 1)
        for key in ("segmentation", "seg_fallback"):
            native[key] = int_option(params, key, 1, 0, 1)
        return {"format": "ACTS", "native_threads": 1,
                "native_time_axis": timestamps is not None, "native_parameters": native}
    if selection == "86":
        mode = params.get("reference_mode", "fast")
        if mode not in ("fast", "compact"):
            raise ValueError("Kangaroo reference_mode must be fast or compact")
        return {"format": "KANG", "native_threads": 1, "reference_mode": mode,
                "use_erasure": int_option(params, "use_erasure", 1, 0, 1),
                "history_window": int_option(params, "history_window", 32, 1, 65536)}
    if any(not math.isfinite(v) for v, in struct.iter_unpack("<d", values)):
        raise ValueError("PBEPLA-RR requires finite float64 values")
    symmetric_band = int_option(params, "symmetric_band", 0, 0, 1)
    if "epsilons" in params and "percent" in params:
        raise ValueError("choose either epsilons or percent for PBEPLA-RR")
    key = "epsilons" if "epsilons" in params else "percent"
    bounds = params.get(key, [5.0] if symmetric_band else [5.0, 1.0, 0.5])
    if not isinstance(bounds, list) or not 1 <= len(bounds) <= 16:
        raise ValueError(f"{key} must contain 1 to 16 decreasing positive bounds")
    bounds = [float_option({key: value}, key, None, positive=True) for value in bounds]
    if any(a <= b for a, b in zip(bounds, bounds[1:])):
        raise ValueError(f"{key} must be strictly decreasing")
    count = len(bounds)
    if symmetric_band and count != 1:
        raise ValueError("symmetric_band requires exactly one PBEPLA-RR error bound")
    stored_layers = int_option(params, "stored_layers", count, 1, count)
    target_epsilon = None
    if "target_epsilon" in params:
        if "layers" in params:
            raise ValueError("choose either layers or target_epsilon for PBEPLA-RR recovery")
        target_epsilon = float_option(params, "target_epsilon", None, positive=True)
    layers = int_option(params, "layers", stored_layers, 1, stored_layers) if target_epsilon is None else None
    resolutions = params.get("resolutions")
    if resolutions is not None and (not isinstance(resolutions, list) or len(resolutions) != count or
                                     any(type(r) is not int or not 0 <= r <= 30 for r in resolutions)):
        raise ValueError("resolutions must contain one integer in [0, 30] per encoded PBEPLA-RR layer")
    source_range = params.get("source_range")
    if source_range is not None:
        if not isinstance(source_range, list) or len(source_range) != 2:
            raise ValueError("source_range must contain the PBEPLA-RR source minimum and maximum")
        lo, hi = (float_option({"source_range": x}, "source_range", None) for x in source_range)
        if lo >= hi:
            raise ValueError("PBEPLA-RR source range must be strictly increasing")
        if any(not lo <= v <= hi for v, in struct.iter_unpack("<d", values)):
            raise ValueError("input values leave the declared PBEPLA-RR source range")
        source_range = [lo, hi]
    mode = params.get("mode", "batch")
    if mode not in ("batch", "stream"):
        raise ValueError("PBEPLA-RR mode must be batch or stream")
    return {"format": "PBEP", "mode": mode, "native_threads": 1, "numerical_quality": True,
            key: bounds, "layers": layers, "stored_layers": stored_layers, "target_epsilon": target_epsilon,
            "resolutions": resolutions, "source_range": source_range,
            "max_delay": int_option(params, "max_delay", 64, 1, 65536),
            "connected": int_option(params, "connected", 0, 0, 1),
            "symmetric_band": symmetric_band}


class Codec:
    def __init__(self, root, selection, layout_simd="auto"):
        self.kind = int(selection) - 86
        self.name = CODECS[selection]
        lib = library(root, "tsbenchmark-algorithms-native", "libtba_native.so")
        p, z, i = C.c_void_p, C.c_size_t, C.c_int
        tail = [C.POINTER(Buffer), p, z]
        self._free = bind(lib, "tba_free", [C.POINTER(Buffer)], None)
        if self.kind == 0:
            self._encode = bind(lib, "tba_kangaroo_encode_ex", [p, z, C.POINTER(KangarooOptions), *tail])
        elif self.kind == 1:
            self._percent_epsilon = bind(lib, "tba_pbepla_percent_epsilon", [p, z, p, z, p, p])
            self._encode = bind(lib, "tba_pbepla_encode_ex", [p, z, C.POINTER(PbeplaOptions), C.POINTER(PbeplaInfo), *tail])
            self._encode_replay = bind(lib, "tba_pbepla_encode_replay", [p, z, C.POINTER(PbeplaOptions),
                                       C.POINTER(PbeplaInfo), C.POINTER(PbeplaReplayStats), *tail])
            self._decode_stream = bind(lib, "tba_pbepla_decode_buffered_stream", [p, z, C.c_uint, C.c_double, z,
                                        C.POINTER(C.c_uint), C.POINTER(i), *tail])
            self._inspect = bind(lib, "tba_pbepla_inspect", [p, z, C.POINTER(PbeplaInfo), p, z])
            self._segments = bind(lib, "tba_pbepla_layer_segments", [p, z, C.c_uint, *tail])
            self._prefix = bind(lib, "tba_pbepla_prefix", [p, z, C.c_uint, *tail])
            self._approximate = bind(lib, "tba_pbepla_approximate", [p, z, C.c_double, z,
                                     C.POINTER(C.c_uint), C.POINTER(i), *tail])
        else:
            self.layout = Layout(root, layout_simd)
            self._encode = bind(lib, "tba_actsd_encode_ex", [p, p, p, z, p, p, *tail])
            self._inspect = bind(lib, "tba_actsd_inspect", [p, z, C.POINTER(z), *tail])
            self._decode_segment = bind(lib, "tba_actsd_decode_segment", [p, z, z, z, *tail])
            self._decode_time = bind(lib, "tba_actsd_decode_ex", [p, z, z, C.POINTER(i), C.POINTER(i), *tail])
        self._decode = bind(lib, "tba_decode", [i, p, z, C.c_uint, z, *tail])

    def _call(self, method, rows, *args, stages=(), copy_output=False, **settings):
        output, error = Buffer(), C.create_string_buffer(256)
        rc, timing = measure(method, *args, C.byref(output), error, C.sizeof(error))
        try:
            if rc:
                raise RuntimeError(f"{self.name}: {error.value.decode()}")
            if rows is not None and output.count != rows:
                raise ValueError(f"{self.name} returned {output.count} records; expected {rows}")
            if copy_output:
                restored = copy_decoded_values(output.data, output.bytes, timing, output.bytes)
                return BufferResult(restored.data, timing, restored.buffer_bytes,
                                    {"adapter_stages": (*stages, *restored.options["adapter_stages"]), **settings})
            return BufferResult(C.string_at(output.data, output.bytes), timing, output.bytes,
                                {"adapter_stages": stages, **settings})
        finally:
            self._free(C.byref(output))

    def _frame_info(self, frame):
        info, error = PbeplaInfo(), C.create_string_buffer(256)
        if self._inspect(frame, len(frame), C.byref(info), error, len(error)):
            raise RuntimeError(f"{self.name}: {error.value.decode()}")
        return info

    def inspect_frame(self, frame, *, segments=False):
        if self.kind == 2:
            rows = C.c_size_t()
            native = self._call(self._inspect, None, frame, len(frame), C.byref(rows))
            containers = []
            for index, first, length, kind, count, offset in struct.iter_unpack("=6Q", native.data):
                if index == len(containers):
                    containers.append([])
                containers[index].append(dict(first=first, len=length, type=kind, count=count, offset=offset))
            return {"rows": rows.value, "containers": containers}
        info = self._frame_info(frame)
        result = {name: getattr(info, name) for name in (
            "version", "flags", "value_count", "layer_count", "layer_present", "max_delay",
            "grid_min", "grid_max", "header_bytes", "payload_bytes")}
        result.update(connected=bool(info.connected), symmetric_band=bool(info.symmetric_band),
                      error_bounds=info.effective_eps[:info.layer_count],
                      resolutions=info.resolutions[:info.layer_count],
                      payload_bits=info.payload_bits[:info.layer_present])
        if segments:
            result["layer_segments"] = [
                list(struct.iter_unpack("=QQQQ", self._call(self._segments, None, frame, len(frame), layer).data))
                for layer in range(1, info.layer_present + 1)]
        return result

    def decode_segment(self, frame, container, segment):
        for name, index in (("container", container), ("segment", segment)):
            int_option({name: index}, name, None, 0, C.c_size_t(-1).value)
        return self._call(self._decode_segment, None, frame, len(frame), container, segment).data

    def extract_prefix(self, frame, layers):
        layers = int_option({"layers": layers}, "layers", None, 1, 16)
        rows = self._frame_info(frame).value_count
        return self._call(self._prefix, rows, frame, len(frame), layers).data

    def encode(self, values, rows, columns, info, timestamps):
        if self.kind == 0:
            native = KangarooOptions(info["history_window"], info["use_erasure"], int(info["reference_mode"] == "compact"))
            return self._call(self._encode, rows, values, rows, C.byref(native))
        if self.kind == 1:
            samples = ()
            source_range = info["source_range"]
            lo, hi = source_range if source_range is not None else (0., 0.)
            if "percent" in info:
                percent = info["percent"]
                requested = (C.c_double * len(percent))(*percent)
                container = (C.c_double * len(percent))()
                declared = (C.c_double * 2)(lo, hi) if source_range is not None else None
                status, timing = measure(self._percent_epsilon, values, rows, requested, len(percent),
                                         declared, container)
                if status:
                    raise ValueError("PBEPLA-RR percent produces invalid absolute error bounds")
                eps = list(container)
                input_bytes = C.sizeof(requested) + (len(values) if declared is None else C.sizeof(declared))
                samples = (("epsilon_prepare", timing, input_bytes, C.sizeof(container), C.sizeof(container)),)
            else:
                eps = info["epsilons"]
                container = (C.c_double * len(eps))(*eps)
            resolution = info["resolutions"]
            resolution_array = (C.c_uint * len(eps))(*resolution) if resolution is not None else None
            native = PbeplaOptions(container, len(eps), resolution_array, source_range is not None, lo, hi,
                                   info["max_delay"], info["connected"], info["symmetric_band"])
            stats = PbeplaInfo()
            args = (rows, values, rows, C.byref(native), C.byref(stats))
            if info["mode"] == "stream":
                replay = PbeplaReplayStats()
                encoded = self._call(self._encode_replay, *args, C.byref(replay), stages=samples, epsilons=eps)
                encoded.options["replay"] = {key: getattr(replay, key) for key in
                                              ("source_passes", "numerical_retries", "buffer_slots")}
            else:
                encoded = self._call(self._encode, *args, stages=samples, epsilons=eps)
            encoded.options["pbepla_layers"] = [
                {"epsilon": stats.effective_eps[i], "resolution": stats.resolutions[i], "payload_bits": stats.payload_bits[i]}
                for i in range(stats.layer_count)]
            if info["stored_layers"] < len(eps):
                prefix, timing = measure(self._call, self._prefix, rows, encoded.data, len(encoded.data), info["stored_layers"])
                stage = ("pbepla_frame_prefix", timing, len(encoded.data), len(prefix.data), None)
                encoded.options.update(adapter_stages=(*samples, stage), full_frame_bytes=len(encoded.data))
                return BufferResult(prefix.data, encoded.timing, encoded.buffer_bytes, encoded.options)
            return encoded
        params = info["native_parameters"]
        native = ActsdOptions(**{**params, **{key: names.index(params[key]) for key, names in ACTSD_ENUMS.items()}})
        pair, stage = self.layout.convert(values, rows, columns, 4)
        base = C.c_char_p(pair) if isinstance(pair, bytes) else pair
        y = C.c_void_p(C.cast(base, C.c_void_p).value + rows * 4)
        stages = (("pair_lane_layout", *stage),) if stage is not None else ()
        stats = ActsdStats()
        encoded = self._call(self._encode, rows, pair, y, timestamps, rows, C.byref(native), C.byref(stats), stages=stages)
        encoded.options["actsd_stats"] = {key: getattr(stats, key) for key in
                                         ("phi", "theta", "containers", "segments", "container_bytes", "timestamp_bytes")}
        return encoded

    def decode(self, frame, rows, columns, info):
        if self.kind == 1 and info.get("mode") == "stream":
            target = info.get("target_epsilon")
            used, met = C.c_uint(), C.c_int()
            result = self._call(self._decode_stream, rows, frame, len(frame), info.get("layers") or 0,
                                target or 0.0, rows, C.byref(used), C.byref(met), copy_output=True)
            if target is not None:
                result.options.update(layers_used=used.value, bound_met=bool(met.value))
            return result, None
        if self.kind == 1 and info.get("target_epsilon") is not None:
            used, met = C.c_uint(), C.c_int()
            result = self._call(self._approximate, rows, frame, len(frame), info["target_epsilon"], rows,
                                C.byref(used), C.byref(met), copy_output=True)
            result.options.update(layers_used=used.value, bound_met=bool(met.value))
            return result, None
        if self.kind != 2:
            return self._call(self._decode, rows, self.kind, frame, len(frame), info.get("layers", 0), rows, copy_output=True), None
        has_axis, sfc = C.c_int(), C.c_int()
        out = self._call(self._decode_time, rows, frame, len(frame), rows, C.byref(has_axis), C.byref(sfc),
                         copy_output=True)
        value_bytes = rows * 8
        if len(out.data) != value_bytes * (2 if has_axis.value else 1):
            raise ValueError("ACTSD restored an unexpected number of bytes")
        stages = out.options["adapter_stages"]
        if has_axis.value:
            (values, axis), split = measure(lambda: (out.data[:value_bytes], out.data[value_bytes:]))
            size = len(values) + len(axis)
            stages += (("actsd_split_values_and_time_axis", split, len(out.data), size, size),)
        else:
            values, axis = out.data, None
        table, layout_stage = self.layout.convert(values, rows, columns, 4, reverse=True)
        if layout_stage is not None:
            values, copied = measure(C.string_at, table, value_bytes)
            stages += (("restore_pair_lane_layout", *layout_stage),
                       ("actsd_copy_row_major_values", copied, value_bytes, value_bytes, value_bytes))
        return BufferResult(values, out.timing, out.buffer_bytes, {"adapter_stages": stages}), axis


class ActsdOptions(C.Structure):
    _fields_ = ([(key, C.c_int) for key in ("sfc", "rule", "profile", "phi", "theta")]
                + [(key, C.c_size_t) for key in ("sample_size", "block_rows")]
                + [(key, C.c_int) for key in ("segmentation", "seg_fallback")])


class ActsdStats(C.Structure):
    _fields_ = [(key, C.c_int) for key in ("phi", "theta")] + [
        ("containers", C.c_size_t), ("segments", C.c_size_t), ("type_hits", C.c_size_t * 9),
        ("container_bytes", C.c_size_t), ("timestamp_bytes", C.c_size_t), ("file_bytes", C.c_size_t)]
