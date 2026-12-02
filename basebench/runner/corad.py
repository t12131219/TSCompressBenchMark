from __future__ import annotations

import ctypes as C
import math
import struct
from ..inputs.assessment import ReadError, read_artifact

from .native import BufferResult, bind, copy_decoded_values, float_option, int_option, library, measure, pack_buffer, require_success
from .table import Layout

CODECS = {"80": "CORAD"}


class Config(C.Structure):
    _fields_ = [("rows", C.c_uint32)] + [(k, C.c_uint16) for k in ("columns", "tricklet", "atoms", "nonzero")] + [("threshold", C.c_double)]


class Scaling(C.Structure):
    _fields_ = [("mean", C.c_double * 64), ("scale", C.c_double * 64)]


class TrainOptions(C.Structure):
    _fields_ = ([(k, C.c_uint32) for k in ("size", "version", "max_iter", "solver_max_iter", "solver", "normalize")]
                + [(k, C.c_uint64) for k in ("seed", "training_columns")] + [("max_training_samples", C.c_size_t)]
                + [(k, C.c_double) for k in ("alpha", "tolerance", "solver_tolerance")])


class TrainStats(C.Structure):
    _fields_ = [("training_samples", C.c_size_t), ("resampled_atoms", C.c_size_t), ("iterations", C.c_uint),
                ("converged", C.c_int), ("objective", C.c_double), ("max_kkt_violation", C.c_double)]


def options(params, values, rows, columns):
    if not 1 <= rows <= 1_000_000 or not 1 <= columns <= 64 or rows * columns > 8_000_000:
        raise ValueError("CORAD requires 1 to 64 columns, up to 1000000 rows and at most 8000000 values")
    if any(not math.isfinite(v) for v, in struct.iter_unpack("<d", values)):
        raise ValueError("CORAD requires finite float64 values")
    mode = params.get("mode", "correlation")
    if mode not in ("correlation", "sparse-only"):
        raise ValueError("CORAD mode must be correlation or sparse-only")
    if mode == "sparse-only" and "threshold" in params:
        raise ValueError("CORAD threshold applies only in correlation mode")
    return {"format": "CRD1", "native_threads": 1, "numerical_quality": True,
            "mode": mode, "model": params.get("model"), "nonzero": int_option(params, "nonzero", 4, 1, 32),
            "threshold": float_option(params, "threshold", .8, low=-1, high=1)}


class Codec:
    def __init__(self, root, selection, layout_simd="auto"):
        lib = library(root, "corad-native", "libcorad_c.so")
        p, z, cfg = C.c_void_p, C.c_size_t, C.POINTER(Config)
        self._bound = bind(lib, "corad_bound", [cfg], z)
        self._decode = bind(lib, "corad_decode", [p, z, p, z, z, C.POINTER(z), cfg, C.POINTER(Scaling)])
        self._denormalize = bind(lib, "corad_denormalize", [cfg, C.POINTER(Scaling), p])
        self._load = bind(lib, "corad_model_load", [p, z, C.POINTER(p)])
        self._config = bind(lib, "corad_model_config", [p, C.c_uint32, C.c_uint16, C.c_double, cfg])
        self._normalize = bind(lib, "corad_normalize_window", [cfg, z, p, p, C.POINTER(Scaling)])
        self._encode = bind(lib, "corad_model_encode", [p, cfg, p, C.POINTER(Scaling), C.c_int, p, z, C.POINTER(z)])
        self._free = bind(lib, "corad_model_free", [p], None)
        self._init = bind(lib, "corad_train_options_init", [C.POINTER(TrainOptions)], None)
        opts, stats, scaling = C.POINTER(TrainOptions), C.POINTER(TrainStats), C.POINTER(Scaling)
        self._training_count = bind(lib, "corad_training_count", [cfg, opts, C.POINTER(z)])
        self._prepare_training = bind(lib, "corad_prepare_training", [cfg, p, opts, p, z, scaling])
        self._fit = bind(lib, "corad_dictionary_fit", [p, z, z, z, opts, p, p, stats])
        self._pack_model = bind(lib, "corad_model_pack", [cfg, p, p, p, p, z, C.POINTER(z)])
        self.layout = Layout(root, layout_simd)

    def load_model(self, rows, columns, info):
        if not info["model"]:
            raise ValueError("CORAD requires params.model; use basebench train to create a CRD1 model")
        raw, io_timing = measure(read_artifact, info["model"], "CORAD model")
        model, cfg = C.c_void_p(), Config()
        rc, timing = measure(self._load, raw, len(raw), C.byref(model))
        if rc == 4:  # CORAD_STREAM
            raise ReadError(f"CORAD model is not a valid CRD1 model: {info['model']}")
        require_success(rc, "CORAD model load")
        try:
            require_success(self._config(model, rows, info["nonzero"], info["threshold"], C.byref(cfg)), "CORAD inference parameters")
            if cfg.columns != columns:
                raise ValueError(f"CORAD model expects {cfg.columns} columns; received {columns}")
            if rows < cfg.tricklet:
                raise ValueError(f"CORAD requires at least one complete tricklet of {cfg.tricklet} rows")
            model_memory = (cfg.atoms * cfg.tricklet + 2 * cfg.columns) * 8
            return model, cfg, (("model_read", io_timing, len(raw), len(raw), len(raw)),
                                ("model_load", timing, len(raw), model_memory, model_memory))
        except BaseException:
            self._free(model)
            raise

    def validate_model(self, rows, columns, info):
        model, _, _ = self.load_model(rows, columns, info)
        self._free(model)

    def encode(self, values, rows, columns, info, timestamps):
        model, cfg, stages = self.load_model(rows, columns, info)
        try:
            cfg.rows = rows // cfg.tricklet * cfg.tricklet
            coded = cfg.rows * columns * 8
            raw, layout = self.layout.convert(values, rows, columns, 8)
            if layout:
                stages += (("column_major_layout", *layout),)

            def normalize():
                normalized = raw if layout else C.create_string_buffer(coded)
                scaling = Scaling()
                status = self._normalize(C.byref(cfg), rows, raw, normalized, C.byref(scaling))
                return status, normalized, scaling

            (rc, normalized, scaling), timing = measure(normalize)
            if rc:
                raise ValueError("CORAD window z-score requires finite statistics and nonconstant value columns")
            stages += (("corad_normalize", timing, len(values), coded,
                        C.sizeof(scaling) + (0 if layout else coded)),)
            out = pack_buffer(self._bound(C.byref(cfg)), "CORAD encode", self._encode, model, C.byref(cfg),
                              normalized, C.byref(scaling), int(info["mode"] == "correlation"))
            return BufferResult(out.data, out.timing, out.buffer_bytes,
                                {"adapter_stages": stages, "coded_rows": cfg.rows})
        finally:
            self._free(model)

    def decode(self, frame, rows, columns, info):
        count, cfg, scaling, n = C.c_size_t(), Config(), Scaling(), rows * columns
        out = C.create_string_buffer(n * 8)
        rc, timing = measure(self._decode, frame, len(frame), out, n, n, C.byref(count),
                             C.byref(cfg), C.byref(scaling))
        require_success(rc, "CORAD decode")
        if (cfg.rows, cfg.columns, count.value) != (rows, columns, n):
            raise ValueError("CORAD decoded dimensions differ from the frame description")
        stages = ()
        coded = (rows // cfg.tricklet) * cfg.tricklet * columns * 8
        if coded:
            rc, conversion = measure(self._denormalize, C.byref(cfg), C.byref(scaling), out)
            require_success(rc, "CORAD denormalize")
            stages += (("corad_denormalize", conversion, coded, coded, 0),)
        output, stage = self.layout.convert(out, rows, columns, 8, reverse=True) if rows > 1 else (out, None)
        if stage:
            stages += (("restore_row_major_layout", *stage),)
        restored = copy_decoded_values(output, n * 8, timing, C.sizeof(out))
        return BufferResult(restored.data, timing, restored.buffer_bytes,
                            {"adapter_stages": (*stages, *restored.options["adapter_stages"])}), None

    def train(self, values, rows, columns, info, params):
        tricklet = int_option(params, "tricklet", 40, 1, min(128, rows))
        atoms = int_option(params, "atoms", 200, 1, 512)
        if info["nonzero"] > min(tricklet, atoms):
            raise ValueError("CORAD nonzero cannot exceed the tricklet length or dictionary size")
        cfg = Config(rows, columns, tricklet, atoms, info["nonzero"], info["threshold"])
        opts = TrainOptions()
        self._init(C.byref(opts))
        for key, low, high in (("max_iter", 1, 10000), ("solver_max_iter", 1, 100000), ("solver", 0, 1), ("normalize", 0, 1),
                               ("seed", 0, (1 << 32) - 1), ("training_columns", 0, (1 << columns) - 1),
                               ("max_training_samples", 1, 8_000_000)):
            setattr(opts, key, int_option(params, key, getattr(opts, key), low, high))
        for key in ("alpha", "solver_tolerance"):
            setattr(opts, key, float_option(params, key, getattr(opts, key), positive=True))
        opts.tolerance = float_option(params, "tolerance", opts.tolerance, low=0)
        count, stats = C.c_size_t(), TrainStats()
        require_success(self._training_count(C.byref(cfg), C.byref(opts), C.byref(count)), "CORAD training window")
        raw, layout = self.layout.convert(values, rows, columns, 8)
        features = count.value * tricklet

        def prepare():
            samples, scaling = (C.c_double * features)(), Scaling()
            status = self._prepare_training(C.byref(cfg), raw, C.byref(opts), samples, features, C.byref(scaling))
            return status, samples, scaling

        (rc, samples, scaling), preparation = measure(prepare)
        require_success(rc, "CORAD prepare training tricklets")
        dictionary = (C.c_double * (atoms * tricklet))()
        rc, fit = measure(self._fit, samples, count.value, tricklet, atoms, C.byref(opts),
                          None, dictionary, C.byref(stats))
        require_success(rc, "CORAD training")
        cfg.rows = 0
        artifact = pack_buffer(self._bound(C.byref(cfg)), "CORAD model save", self._pack_model,
                               C.byref(cfg), dictionary, scaling.mean, scaling.scale)
        prep = preparation, len(values), C.sizeof(samples), C.sizeof(samples) + C.sizeof(scaling)
        return artifact, fit, C.sizeof(dictionary), layout, prep, {key: getattr(stats, key) for key, _ in TrainStats._fields_}
