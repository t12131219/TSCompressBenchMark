from __future__ import annotations

import ctypes as C
import math
import struct
from dataclasses import dataclass, replace
from contextlib import contextmanager

from ..inputs.assessment import ReadError, read_artifact
from ..metrics.stages import adapter_stage

from .native import BufferResult, Timing, bind, copy_decoded_values, float_option, int_option, library, measure, pack_buffer, require_success

CODECS = {"41": "ABBA", "42": "fABBA", "43": "QABBA"}
LIMIT = 4096
METHODS = {"agg": 0, "kmeans": 1, "incremental": 2, "sampled-kmeans": 3}
SYMBOL_CODECS = {"fixed": 0, "zlib": 1, "gzip": 2, "bz2": 3, "lzma": 4, "zstd": 5}
SYMBOL_HEADER = struct.Struct("<4sBI")
FILL_METHODS = {"zero": 0, "mean": 1, "median": 2, "ffill": 3, "bfill": 4}
SORTING = {"norm": 0, "pca": 1, "lexi": 2, "1-norm": 3, "2-norm": 4}


@dataclass(frozen=True)
class FillMeasurement:
    size: int
    preparation: Timing
    output_copy: Timing
    workspace_bytes: int
    copied_bytes: int


def fill_stages(name, samples):
    last = samples[-1]
    size = last.size
    yield adapter_stage(name, "forward",
                        ((step.preparation.wall_ns, step.preparation.cpu_ns, size, size, step.workspace_bytes)
                         for step in samples), copied_bytes=last.copied_bytes, in_place=False)
    yield adapter_stage(f"{name}_copy_output", "forward",
                        ((step.output_copy.wall_ns, step.output_copy.cpu_ns, size, size, size)
                         for step in samples), copied_bytes=size, in_place=False)


NORMALIZE = "abba_normalize"
DENORMALIZE = "abba_denormalize"


class Scaling(C.Structure):
    _fields_ = [("mean", C.c_double), ("sd", C.c_double)]


class Options(C.Structure):
    _fields_ = [("size", C.c_uint32), ("version", C.c_uint32)]
    _fields_ += [(name, C.c_double) for name in ("tol", "dtol", "alpha", "scl")]
    _fields_ += [(name, C.c_uint32) for name in ("min_k", "max_k", "max_len", "norm", "sorting", "length_bits", "increment_bits")]


class TrainOptions(C.Structure):
    _fields_ = [("size", C.c_uint32), ("version", C.c_uint32), ("base", Options)]
    _fields_ += [(name, C.c_uint32) for name in ("method", "max_iter", "restarts", "symbols", "weighted", "symmetric")]
    _fields_ += [("seed", C.c_uint64), ("sample_rate", C.c_double)]


def options(selection, params):
    symbol_codec = params.get("symbol_codec", "fixed")
    if "symbol_codec" in params and (selection != "43" or not isinstance(symbol_codec, str) or symbol_codec not in SYMBOL_CODECS):
        raise ValueError("QABBA symbol_codec must be fixed, zlib, gzip, bz2, lzma or zstd")
    symbol_settings = {}
    frame_format = "ABF1/ABF2"
    if selection == "43":
        fill = params.get("fill_value", "ffill")
        if not isinstance(fill, str) or fill not in FILL_METHODS:
            raise ValueError("QABBA fill_value must be zero, mean, median, ffill or bfill")
        symbol_settings = {"symbol_codec": symbol_codec, "fill_value": fill}
        frame_format = "QAF1" if symbol_codec == "fixed" else "QSB1"
    if "model" in params:
        if selection != "43" or params.keys() - {"model", "symbol_codec", "fill_value"}:
            raise ValueError("a QABBA model supplies its encoding options")
        return {"format": frame_format, "model": params["model"], "native_threads": 1, **symbol_settings}
    extra = {}
    reconstruction = params.get("reconstruction", "linear")
    if reconstruction not in ("linear", "patches") or (reconstruction == "patches" and selection not in ("41", "42")):
        raise ValueError("patch reconstruction is available for ABBA and fABBA")
    if reconstruction == "patches":
        extra.update(reconstruction="patches")
    if "fillm" in params:
        method = params["fillm"]
        if selection != "42" or not isinstance(method, str) or method.lower() not in FILL_METHODS:
            raise ValueError("fillm is a fABBA method: zero, mean, median, ffill or bfill")
        extra["fillm"] = method.lower()
    if params.keys() & {"partition", "partition_rate", "native_threads"}:
        if selection != "42":
            raise ValueError("partitioned segmentation is available for fABBA")
        partition = params.get("partition")
        rate = params.get("partition_rate")
        if partition is not None and rate is not None:
            raise ValueError("choose partition or partition_rate")
        if partition is not None:
            if type(partition) is not int or partition < 1:
                raise ValueError("partition must be a positive integer")
            extra["partition"] = partition
        if rate is not None:
            extra["partition_rate"] = float_option(params, "partition_rate", None, positive=True)
        threads = int_option(params, "native_threads", 1, 1, LIMIT)
        if threads != 1 and partition is None and rate is None:
            raise ValueError("fABBA native threads require partition or partition_rate")
        extra["native_threads"] = threads
    if "clustering" in params:
        clustering = params["clustering"]
        if not isinstance(clustering, dict):
            raise ValueError("clustering must be an object")
        method = clustering.get("method")
        allowed = {"41": ("kmeans", "incremental"), "43": ("agg", "kmeans", "sampled-kmeans")}.get(selection, ())
        if method not in allowed:
            raise ValueError("selected algorithm does not support this clustering method")
        fields = ({"method"} if method == "agg" else {"method", "weighted", "symmetric"} if method == "incremental"
                  else {"method", "seed", "max_iter", "restarts"})
        if selection == "43" and method != "agg":
            fields.add("symbols")
            if method == "sampled-kmeans": fields.add("sample_rate")
        if clustering.keys() - fields:
            raise ValueError("clustering parameter does not apply to the selected method")
        weighted, symmetric = clustering.get("weighted", False), clustering.get("symmetric", method == "incremental")
        if type(weighted) is not bool or type(symmetric) is not bool:
            raise ValueError("weighted and symmetric must be booleans")
        extra["clustering"] = {"method": method, "weighted": weighted, "symmetric": symmetric,
                               "max_iter": int_option(clustering, "max_iter", 100 if selection == "43" else 300, 1, 10000),
                               "restarts": int_option(clustering, "restarts", 1 if selection == "43" else 10, 1, 1 if selection == "43" else 100),
                               "symbols": int_option(clustering, "symbols", 2, 1, LIMIT),
                               "seed": int_option(clustering, "seed", 42 if selection == "43" else 0, 0, (1 << 32) - 1),
                               "sample_rate": float_option(clustering, "sample_rate", 0.5, positive=True, high=1)}
    sorting = params.get("sorting", "norm")
    if not isinstance(sorting, str) or sorting not in SORTING or (selection == "43" and SORTING[sorting] > 1):
        raise ValueError("invalid aggregation sorting for this option")
    norm = int_option(params, "norm", 2, 1, 2)
    if selection != "41" and norm != 2:
        raise ValueError("only ABBA supports norm=1")
    min_k = int_option(params, "min_k", 2 if extra.get("clustering", {}).get("method") == "incremental" else 1, 1, LIMIT)
    tol = float_option(params, "tol", {"41": 0.1, "42": 0.01, "43": 0.2}[selection], positive=True, high=1e6)
    scl = ("inf" if selection == "41" and params.get("scl") == "inf" else
           float_option(params, "scl", 0 if selection == "41" else 1, low=0))
    return {"format": frame_format, "native_threads": 1,
            "tol": tol, "dtol": float_option(params, "dtol", 0.1, low=0, positive=selection != "41", high=1e6),
            "alpha": float_option(params, "alpha", 0.5 if selection == "43" else 0.1, positive=True, high=1e6),
            "scl": scl,
            "min_k": min_k, "max_k": int_option(params, "max_k", max(min_k, 100), min_k, LIMIT),
            "max_len": int_option(params, "max_len", 0, 0, LIMIT),
            "norm": norm, "sorting": sorting,
            "length_bits": int_option(params, "length_bits", 8, 1, 64),
            "increment_bits": int_option(params, "increment_bits", 16, 1, 64), **extra, **symbol_settings}


def fabba_partitions(info, rows):
    intervals = max(1, rows - 1)
    if "partition" in info:
        return min(info["partition"], intervals)
    if "partition_rate" in info and rows > 1:
        power = 1 / info["partition_rate"]
        count = rows if power >= math.log(rows) else int(math.exp(power))
        return min(count * info["native_threads"], intervals)
    return 1


def native_options(selection, opt):
    tolerance = opt["tol"] ** 2 if selection == "41" and opt["norm"] == 2 else opt["tol"]
    return Options(C.sizeof(Options), 1, tolerance, opt["dtol"], opt["alpha"], float(opt["scl"]), opt["min_k"],
                   opt["max_k"], opt["max_len"], opt["norm"], SORTING[opt["sorting"]], opt["length_bits"], opt["increment_bits"])


def training_options(selection, info, settings):
    return TrainOptions(C.sizeof(TrainOptions), 1, native_options(selection, info), METHODS[settings["method"]],
                        settings["max_iter"], settings["restarts"], settings["symbols"], int(settings["weighted"]),
                        int(settings["symmetric"]), settings["seed"], settings["sample_rate"])


class Codec:
    def __init__(self, root, selection):
        self.selection = selection
        self.name = CODECS[selection]
        p, z, i = C.c_void_p, C.c_size_t, C.c_int
        lib = library(root, "abba-family-native", "libabba_c.so")
        self._bound = bind(lib, "af_bound", [z], z)
        self._model_bound = bind(lib, "af_model_bound", [z, z], z)
        self._normalize = bind(lib, "af_abba_normalize", [p, z, p, C.POINTER(Scaling)])
        self._denormalize = bind(lib, "af_abba_denormalize", [p, z, C.POINTER(Scaling)])
        self._abba_encode = bind(lib, "af_abba_encode", [p, z, C.POINTER(Options), C.POINTER(TrainOptions),
                                 C.POINTER(Scaling), C.c_uint, p, z, C.POINTER(z)])
        self._patch_bound = bind(lib, "af_patched_bound", [z], z)
        self._decode_patches = bind(lib, "af_decode_patches", [p, z, p, z, C.POINTER(z), C.POINTER(Scaling)])
        self._fabba_encode = bind(lib, "af_fabba_encode", [p, z, C.POINTER(Options), z, C.c_uint,
                                                          C.c_uint, C.POINTER(C.c_uint), p, z, C.POINTER(z)])
        self._fill = bind(lib, "af_fill", [p, z, C.c_uint, i, p, p, C.POINTER(z)])
        self._symbol_ids = bind(lib, "af_qabba_symbol_ids", [p,z,p,z,C.POINTER(z),C.POINTER(z)])
        self._symbol_restore = bind(lib, "af_qabba_symbol_restore", [p,z,p,z,p,z,C.POINTER(z)])
        self._symbol_bytes = bind(lib, "af_qabba_symbol_bytes", [C.c_uint,i,p,z,p,z,C.POINTER(z)])
        self._book_load = bind(lib, "af_qabba_codebook_load", [p, z, C.POINTER(p)])
        self._qabba_encode = bind(lib, "af_qabba_encode", [p, z, C.c_double, C.POINTER(Options),
                                  C.POINTER(TrainOptions), p, z, C.POINTER(z)])
        self._decode = bind(lib, "af_decode", [p, z, C.POINTER(p), C.POINTER(z), C.POINTER(Scaling)])
        self._values_free = bind(lib, "af_values_free", [p], None)
        self._book_fit_series = bind(lib, "af_qabba_codebook_fit_series", [p, C.POINTER(z), z,
                                     C.POINTER(TrainOptions), C.c_uint, C.POINTER(p), C.POINTER(z), C.POINTER(C.c_uint)])
        self._book_free = bind(lib, "af_qabba_codebook_free", [p], None)
        self._book_info = bind(lib, "af_qabba_codebook_info", [p, C.POINTER(Options), C.POINTER(z)])
        self._book_size = bind(lib, "af_qabba_codebook_size", [p], z)
        self._book_save = bind(lib, "af_qabba_codebook_save", [p, p, z, C.POINTER(z)])
        self._book_encode = bind(lib, "af_qabba_codebook_encode_at", [p, p, z, C.c_double, p, z, C.POINTER(z)])
        self._book, self._centers = C.c_void_p(), C.c_size_t()

    @contextmanager
    def model(self, path):
        data, io = measure(read_artifact, path, "QABBA codebook")
        try:
            rc, loaded = measure(self._book_load, data, len(data), C.byref(self._book))
            if rc == -1:
                raise ReadError(f"QABBA codebook is not a valid QCB2 model: {path}")
            require_success(rc, "QABBA codebook load")
            require_success(self._book_info(self._book, C.byref(Options()), C.byref(self._centers)),
                            "QABBA codebook info")
            yield len(data), io, loaded
        finally:
            self.close()

    def close(self):
        if self._book:
            self._book_free(self._book)
            self._book = C.c_void_p()

    def fill(self, values, rows, method):
        def prepare():
            out = C.create_string_buffer(rows * 8)
            scratch = C.create_string_buffer(rows * 8) if method in ("mean", "median") else None
            observed = C.c_size_t()
            rc = self._fill(values, rows, FILL_METHODS[method], self.selection == "43",
                            out, scratch, C.byref(observed))
            require_success(rc, f"{self.name} fill")
            buffers = 2 if scratch is not None else 1
            return out, rows * 8 * buffers, observed.value * 8 * buffers

        (out, workspace, copied), preparation = measure(prepare)
        data, output_copy = measure(lambda: out.raw)
        return data, FillMeasurement(len(data), preparation, output_copy, workspace, copied)

    def encode(self, values, rows, info, *, start=None):
        result = self._encode_base(values, rows, info, start)
        if self.selection != "43" or info.get("symbol_codec", "fixed") == "fixed":
            return result
        storage = info["symbol_codec"]

        def extract_ids():
            raw, size, header = C.create_string_buffer(rows * 2), C.c_size_t(), C.c_size_t()
            rc = self._symbol_ids(result.data, len(result.data), raw, len(raw), C.byref(size), C.byref(header))
            require_success(rc, "QABBA symbol ID storage")
            return raw, size.value, header.value

        (raw, size, header), mapping = measure(extract_ids)
        stages = (*result.options["adapter_stages"],
                  ("qabba_symbol_ids", mapping, len(result.data), size, len(raw)))
        if size:
            coded = pack_buffer(size * 2 + 65536, "QABBA symbol encode", self._symbol_bytes,
                                SYMBOL_CODECS[storage], 1, raw, size, copy_stage="qabba_copy_encoded_symbols")
            stages += coded.options["adapter_stages"]
        else:
            coded = BufferResult(b"", Timing(0, 0), 0)

        def pack_frame():
            prefix = SYMBOL_HEADER.pack(b"QSB1", SYMBOL_CODECS[storage], header)
            return b"".join((prefix, memoryview(result.data)[:header], coded.data))

        frame, packed = measure(pack_frame)
        stages += (("qabba_symbol_frame_pack", packed, header + len(coded.data), len(frame),
                    SYMBOL_HEADER.size + len(frame)),)
        timing = Timing(result.timing.wall_ns + coded.timing.wall_ns, result.timing.cpu_ns + coded.timing.cpu_ns)
        return BufferResult(frame, timing, result.buffer_bytes + coded.buffer_bytes,
                            {**result.options, "adapter_stages": stages, "symbol_raw_bytes": size,
                             "symbol_payload_bytes": len(coded.data), "symbol_model_bytes": header})

    def _encode_base(self, values, rows, info, start):
        copy_stage = "abba_copy_encoded_frame"
        if self.selection == "43" and start is None:
            start, = struct.unpack_from("<d", values)
        if "model" in info:
            with self.model(info["model"]) as (size, io, loaded):
                output = pack_buffer(self._model_bound(rows, self._centers.value), f"{self.name} encode", self._book_encode,
                                     self._book, values, rows, start, copy_stage=copy_stage)
                return replace(output, options={**output.options, "model_bytes": size,
                    "adapter_stages": (("model_read", io, size, size, size), ("model_load", loaded, size, None, None),
                                       *output.options["adapter_stages"])})
        if self.selection == "42":
            opt = native_options(self.selection, info)
            partitions = fabba_partitions(info, rows)
            workers = C.c_uint()
            patched = info.get("reconstruction") == "patches"
            bound = self._patch_bound(rows) if patched else self._bound(rows)
            result = pack_buffer(bound, f"{self.name} encode", self._fabba_encode, values, rows, C.byref(opt),
                                 partitions, info["native_threads"], int(patched), C.byref(workers), copy_stage=copy_stage)
            return replace(result, options={**result.options, "partitions": partitions, "encode_threads": workers.value})
        if self.selection == "43":
            opt = native_options(self.selection, info)
            train = training_options(self.selection, info, info["clustering"]) if "clustering" in info else None
            return pack_buffer(self._bound(rows), "QABBA encode", self._qabba_encode, values, rows, start,
                               C.byref(opt), C.byref(train) if train is not None else None, copy_stage=copy_stage)
        def normalize():
            out, scaling = (C.c_double * rows)(), Scaling()
            rc = self._normalize(values, rows, out, C.byref(scaling))
            require_success(rc, "ABBA normalization")
            return out, scaling

        (normalized, scaling), prepared = measure(normalize)
        opt = native_options(self.selection, info)
        train = training_options(self.selection, info, info["clustering"]) if "clustering" in info else None
        patched = info.get("reconstruction") == "patches"
        bound = self._patch_bound(rows) if patched else self._bound(rows)
        output = pack_buffer(bound, "ABBA encode", self._abba_encode, normalized, rows, C.byref(opt),
                             C.byref(train) if train is not None else None, C.byref(scaling), int(patched),
                             copy_stage=copy_stage)
        size = C.sizeof(normalized)
        stages = ((NORMALIZE, prepared, len(values), size, size + C.sizeof(scaling)),
                  *output.options["adapter_stages"])
        return replace(output, options={**output.options, "adapter_stages": stages})

    def decode(self, frame, rows):
        if frame[:4] == b"QSB1":
            def unpack_frame():
                pos = SYMBOL_HEADER.size
                if len(frame) < pos:
                    raise ValueError("QABBA symbol frame header is incomplete")
                _, method, head = SYMBOL_HEADER.unpack_from(frame)
                if not 0 < method < len(SYMBOL_CODECS) or not 44 <= head <= len(frame) - pos:
                    raise ValueError("invalid QABBA symbol frame header")
                model, payload = frame[pos:pos + head], frame[pos + head:]
                m, k = struct.unpack_from("<II", model, 12)
                if m >= rows or k > LIMIT or bool(m) != bool(payload):
                    raise ValueError("QABBA symbol count disagrees with the frame")
                return method, model, payload, m * (1 if k <= 256 else 2)

            (method, model, payload, raw_size), framing = measure(unpack_frame)
            raw = C.create_string_buffer(raw_size) if raw_size else None
            raw_timing = Timing(0, 0)
            if raw_size:
                used = C.c_size_t()
                rc, raw_timing = measure(self._symbol_bytes, method, 0, payload, len(payload),
                                         raw, raw_size, C.byref(used))
                require_success(rc, "QABBA symbol decode")
                if used.value != raw_size:
                    raise RuntimeError("QABBA decoded symbol bytes disagree with the frame")

            def restore_ids():
                base, used = C.create_string_buffer(len(model) + rows * 2), C.c_size_t()
                rc = self._symbol_restore(model, len(model), raw, raw_size, base, len(base), C.byref(used))
                require_success(rc, "QABBA symbol ID restore")
                return base, used.value

            (base, base_size), restored_ids = measure(restore_ids)
            decoded = self._decode_values(base, base_size)
            timing = Timing(raw_timing.wall_ns + decoded.timing.wall_ns, raw_timing.cpu_ns + decoded.timing.cpu_ns)
            stages = (("qabba_symbol_frame_unpack", framing, len(frame), len(model) + len(payload), len(model) + len(payload)),
                      ("qabba_symbol_id_restore", restored_ids, raw_size + len(model), base_size, len(base)),
                      *decoded.options["adapter_stages"])
            components = []
            if raw_size:
                components.append({"name": "qabba_decode_symbol_bytes", "wall_ns": raw_timing.wall_ns,
                                   "cpu_ns": raw_timing.cpu_ns, "input_bytes": len(payload), "output_bytes": raw_size})
            components.append({"name": "qabba_decode_model", "wall_ns": decoded.timing.wall_ns,
                               "cpu_ns": decoded.timing.cpu_ns, "input_bytes": base_size, "output_bytes": len(decoded.data)})
            return BufferResult(decoded.data, timing, raw_size + decoded.buffer_bytes,
                                {"adapter_stages": stages, "decode_components": components,
                                 "symbol_model_bytes": len(model)})
        if frame[:4] == b"ABP1":
            out = (C.c_double * (rows*2))()
            used, scaling = C.c_size_t(), Scaling()
            rc, timing = measure(self._decode_patches, frame, len(frame), out, rows*2, C.byref(used), C.byref(scaling))
            require_success(rc, f"{self.name} patch decode")
            return self._restore_values(out, used.value, timing, C.sizeof(out), scaling)
        return self._decode_values(frame)

    def _decode_values(self, frame, size=None):
        out, used, scaling = C.c_void_p(), C.c_size_t(), Scaling()
        rc, timing = measure(self._decode, frame, len(frame) if size is None else size,
                             C.byref(out), C.byref(used), C.byref(scaling))
        require_success(rc, f"{self.name} decode")
        try:
            return self._restore_values(out, used.value, timing, used.value * 8, scaling)
        finally:
            self._values_free(out)

    def _restore_values(self, out, rows, timing, capacity, scaling):
        size = rows * 8
        stages = ()
        if self.selection == "41":
            rc, converted = measure(self._denormalize, out, rows, C.byref(scaling))
            require_success(rc, "ABBA inverse normalization")
            stages = ((DENORMALIZE, converted, size, size, 0),)
        result = copy_decoded_values(out, size, timing, capacity)
        return replace(result, options={"adapter_stages": stages + result.options["adapter_stages"]})

    def fit(self, values, lengths, info, params, threads):
        if any(n < 2 for n in lengths) or sum(lengths) > LIMIT:
            raise ValueError("QABBA training requires at least two values per series and at most 4096 values in total")
        params = info.get("clustering", {}) | params
        method = params.get("method", "agg")
        if method not in ("agg", "kmeans", "sampled-kmeans"):
            raise ValueError("QABBA training method must be agg, kmeans or sampled-kmeans")
        opts = TrainOptions(C.sizeof(TrainOptions), 1, native_options(self.selection, info), METHODS[method],
                            int_option(params, "max_iter", 100, 1, 10000), int_option(params, "restarts", 1, 1, 1),
                            int_option(params, "symbols", 2, 1, LIMIT), 0, 0,
                            int_option(params, "seed", 42, 0, (1 << 32) - 1),
                            float_option(params, "sample_rate", 0.5, positive=True, high=1))
        book, workers = C.c_void_p(), C.c_uint()
        counts = (C.c_size_t * len(lengths))(*lengths)
        pieces = (C.c_size_t * len(lengths))()
        rc, timing = measure(self._book_fit_series, values, counts, len(lengths), C.byref(opts), threads,
                             C.byref(book), pieces, C.byref(workers), multithreaded=min(threads, len(lengths)) > 1)
        require_success(rc, "QABBA train")
        try:
            model = pack_buffer(self._book_size(book), "QABBA codebook save", self._book_save, book)
            return model, timing, {"series_lengths": lengths, "piece_counts": list(pieces),
                                   "method": method, "segment_workers": workers.value}
        finally:
            self._book_free(book)


def needs_fill(values):
    return any(math.isnan(x) for x, in struct.iter_unpack("<d", values))
