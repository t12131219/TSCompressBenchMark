"""Native stream and parameterized block operations for the byte codecs."""
from contextlib import contextmanager
import ctypes as C
from dataclasses import dataclass
from ..inputs.assessment import ReadError, read_artifact

from ..metrics.stages import adapter_stage

from .lzbench import BufferStage, CODECS, DEFAULT_LEVELS, MAX_BLOCK, add, byte_address
from .native import Timing, bind, int_option, library, measure

STREAMS = {"32", "33", "39", "40"}
PARAMETERS = {
    "32": {"window", "mode", "lgblock", "dictionary_type"},
    "33": {"work_factor", "small"},
    "35": {"acceleration", "block_size_id", "block_mode", "checksum", "block_checksum",
           "content_size", "dictionary_id", "auto_flush", "favor_decode_speed"},
    "39": {"preset", "dict_size", "lc", "lp", "pb", "lzma_mode", "nice_len", "match_finder", "depth",
           "threads", "block_size", "check", "timeout_ms", "memory_limit", "filter0", "filter1", "filter2",
           *(f"filter{i}_{s}" for i in range(3) for s in ("distance", "offset"))},
    "40": {"workers", "window_log", "strategy", "job_size", "checksum", "content_size", "pledged_size", "dictionary_type", "reference_prefix"},
}


def requested(params):
    return bool(params.keys() - {"level", "operation", "serialization"}) or params.get("operation", "block") == "stream"


def options(selection, params, size):
    operation = params.get("operation", "block")
    if operation not in ("block", "stream"):
        raise ValueError("byte operation must be block or stream")
    variant = params.get("variant", "fast" if selection == "35" else
                         "optimal" if selection in {"36", "37"} else
                         "frame" if selection in STREAMS else "raw")
    variants = {"34": {"raw", "zlib", "gzip"}, "35": {"fast", "hc", "frame"}, "36": {"optimal"},
                "37": {"optimal", "fast"}, "40": {"frame", "magicless"}}
    if variant not in variants.get(selection, {"frame"} if selection in STREAMS else {"raw"}):
        raise ValueError(f"unsupported native variant {variant!r} for selection {selection}")
    streaming = selection in STREAMS or (selection == "35" and variant == "frame")
    if operation == "stream" and not streaming:
        raise ValueError("the selected variant has no native stream operation")
    if selection == "35" and variant == "frame" and operation != "stream":
        raise ValueError("LZ4 frame requires operation=stream")
    mode = "raw" if selection == "35" and variant == "fast" else variant
    default_level = 9 if variant == "hc" else 0 if variant == "fast" else DEFAULT_LEVELS[CODECS[selection][0]]
    level = params.get("level", default_level)
    if type(level) is not int or not -(1 << 31) < level < (1 << 31):
        raise ValueError("level must be a native integer")
    if selection == "38" and level not in (0, 1, 2):
        raise ValueError("Snappy block level must be 0, 1 or 2")
    block = size if operation == "stream" else int_option(params, "block_bytes", MAX_BLOCK, 1, 1 << 26)
    if "block_bytes" in params and operation == "stream":
        raise ValueError("block_bytes applies only to independent blocks")
    fragment = None
    if "fragment_bytes" in params:
        if selection != "32" or operation != "stream":
            raise ValueError("fragment_bytes requires Brotli operation=stream")
        fragment = int_option(params, "fragment_bytes", None, 1, 1 << 26)
    allowed = PARAMETERS.get(selection, set())
    native = {}
    for name, value in params.items():
        if name in {"level", "variant", "operation", "serialization", "block_bytes", "model", "dictionary_prefix_bytes", "fragment_bytes"}:
            continue
        if name not in allowed and not (selection in {"32", "40"} and name.startswith("param.") and name[6:].isdigit()):
            raise ValueError(f"unsupported parameter {name!r} for selection {selection}")
        if type(value) is not int or not -(1 << 63) <= value < (1 << 63):
            raise ValueError(f"{name} must be a native integer")
        # ZSTD_c_nbWorkers determines the CPU budget for this task.
        key = "workers" if selection == "40" and name.startswith("param.") and int(name[6:]) == 400 else name
        if key in native and native[key] != value:
            raise ValueError(f"conflicting values for {key}")
        native[key] = value
    if selection == "35" and variant == "frame" and native.get("content_size", 0) not in (0, size):
        raise ValueError("LZ4 frame content_size must be zero or match the input window in bytes")
    if selection == "40" and "pledged_size" in native:
        pledge = native["pledged_size"]
        frame_size = min(size, block)
        if pledge != -1 and (pledge != frame_size or (frame_size and size % frame_size)):
            raise ValueError("Zstandard pledged_size must be -1 or match the uncompressed size of every frame")
    prefix = int_option(params, "dictionary_prefix_bytes", 0, 0, size)
    model = params.get("model")
    if prefix or model is not None:
        if selection not in {"32", "35", "40"}:
            raise ValueError("external dictionary is supported for Brotli, LZ4 and Zstandard")
    if prefix and model is not None:
        raise ValueError("choose either a prefix dictionary or a supplied model")
    if prefix and operation != "stream" and selection != "35":
        raise ValueError("prefix dictionary requires a native stream")
    threads = native.get("threads", 1) if selection == "39" else native.get("workers", 0) + 1 if selection == "40" else 1
    if not 1 <= threads <= 65:
        raise ValueError("native thread count must be positive and within the backend's range")
    return {"native_format": "LBE1", "operation": operation, "variant": variant, "native_mode": mode,
            "streaming": streaming, "level": level, "block_bytes": block, "native_parameters": native,
            "native_threads": threads, "dictionary_prefix_bytes": prefix, "model": model,
            "backend": "sse4.1" if selection in {"36", "37"} else "scalar",
            **({"fragment_bytes": fragment} if fragment is not None else {})}


@dataclass(frozen=True)
class Initialization(Timing):
    dictionary_copied_bytes: int | None = None
    dictionary_allocated_bytes: int | None = None
    dictionary_peak_bytes: int | None = None


class Buffer(C.Structure):
    _fields_ = [("data", C.c_void_p), ("size", C.c_size_t)]


class BlockBuffer(C.Structure):
    _fields_ = [*Buffer._fields_, ("owner", C.c_void_p)]


class DictionaryUsage(C.Structure):
    _fields_ = [("allocated", C.c_size_t), ("peak", C.c_size_t)]


class TrainingMeasurement(C.Structure):
    _fields_ = [('prepare_wall', C.c_uint64), ('prepare_cpu', C.c_uint64),
                ('fit_wall', C.c_uint64), ('fit_cpu', C.c_uint64),
                ('sizes_capacity', C.c_size_t), ('dictionary_capacity', C.c_size_t)]


class Stats(C.Structure):
    _fields_ = [("jobs", C.c_uint64), ("worker_threads", C.c_uint64), ("caller_jobs", C.c_uint64)]


class Codec:
    def __init__(self, root, selection):
        self.codec = CODECS[selection][0]
        lib = library(root, "lzbench-native", "libbasebench_lzbench.so")
        P, N, I = C.c_void_p, C.c_size_t, C.c_int
        self.error = bind(lib, "bb_lbx_error", [], C.c_char_p)
        self.create = bind(lib, "bb_lbx_create", [I, C.c_char_p, I, C.POINTER(C.c_char_p), C.POINTER(C.c_int64), N, P, N, C.POINTER(P)])
        self.destroy = bind(lib, "bb_lbx_destroy", [P], None)
        self.brotli_dictionary_usage = bind(lib, "bb_lbx_brotli_dictionary_usage", [P, I, C.POINTER(DictionaryUsage)], None)
        self.lz4_dictionary_bytes = bind(lib, "bb_lbx_lz4_dictionary_bytes", [P], N)
        self.reset = bind(lib, "bb_lbx_reset", [P, I])
        self.reset_brotli_fragment = bind(lib, "bb_lbx_reset_brotli_fragment", [P, N, I])
        self.process = bind(lib, "bb_lbx_process", [P, I, P, N, P, N, C.POINTER(N), C.POINTER(N), C.POINTER(I)])
        self.block = bind(lib, "bb_lbx_block", [P, I, P, N, N, C.POINTER(BlockBuffer)])
        self.block_free = bind(lib, "bb_lbx_block_free", [P], None)
        self.reset_stats = bind(lib, "bb_lbx_reset_stats", [], None)
        self.stats = bind(lib, "bb_lbx_stats", [C.POINTER(Stats)], None)
        self.trainer = bind(lib, "bb_lbx_train", [P, N, N, N, C.POINTER(BlockBuffer),
                                                  C.POINTER(TrainingMeasurement)])

    def require(self, rc):
        if rc:
            raise ValueError(self.error().decode("utf-8", "replace"))

    @contextmanager
    def context(self, info, dictionary):
        params = info["native_parameters"]
        keys = (C.c_char_p * len(params))(*(k.encode() for k in params))
        values = (C.c_int64 * len(params))(*params.values())
        ctx = C.c_void_p()
        rc, timing = measure(self.create, self.codec, info["native_mode"].encode(), info["level"],
                             keys, values, len(params), dictionary, len(dictionary), C.byref(ctx))
        self.require(rc)
        try:
            yield ctx, timing
        finally:
            self.destroy(ctx)

    def validate(self, info, dictionary):
        with self.context(info, dictionary) as (ctx, _):
            self.require(self.reset(ctx, 1))
            self.require(self.reset(ctx, 0))

    def _piece(self, ctx, encode, address, length, expected, info, reset_block, dst, copies, *, fragment=None):
        mt = info["native_threads"] > 1
        initialization = Timing(0, 0)
        if not info["streaming"]:
            if reset_block:
                rc, initialization = measure(self.reset, ctx, encode)
                self.require(rc)
            out = BlockBuffer()
            rc, spent = measure(self.block, ctx, encode, address, length, expected, C.byref(out), multithreaded=mt)
            self.require(rc)
            try:
                data, copied = measure(C.string_at, out.data, out.size)
            finally:
                self.block_free(out.owner)
            copies.append(copied)
            return [data], spent, initialization
        if fragment is None:
            rc, initialization = measure(self.reset, ctx, encode, multithreaded=mt)
        else:
            rc, initialization = measure(self.reset_brotli_fragment, ctx, *fragment)
        self.require(rc)
        offset, spent, parts = 0, Timing(0, 0), []
        consumed, produced, done = C.c_size_t(), C.c_size_t(), C.c_int()
        while not done.value:
            rc, timing = measure(self.process, ctx, encode, address + offset, length - offset,
                                 dst, len(dst), C.byref(consumed), C.byref(produced), C.byref(done), multithreaded=mt)
            self.require(rc)
            offset += consumed.value
            if produced.value:
                part, copied = measure(C.string_at, dst, produced.value)
                copies.append(copied)
                parts.append(part)
            spent = add(spent, timing)
        if offset != length:
            raise ValueError("native stream did not consume its complete input")
        return parts, spent, initialization

    def apply(self, data, info, dictionary, encode, lengths=(), expected=0, *, stages=None):
        origin = byte_address(data)
        block = info["block_bytes"]
        fragment = info.get("fragment_bytes") if encode else None
        if encode:
            step = fragment or block
            pieces = [(i, min(step, len(data) - i), 0) for i in range(0, len(data), step)]
        else:
            if (any(type(n) is not int or n <= 0 for n in lengths) or sum(lengths) != len(data)
                    or len(lengths) != (expected + block - 1) // block):
                raise ValueError("invalid native byte block directory")
            offset, pieces = 0, []
            for i, n in enumerate(lengths):
                pieces.append((offset, n, min(block, expected - i * block)))
                offset += n
        output, sizes, copies = [], [], []
        wall = cpu = 0
        if info["streaming"]:
            dst, allocated = measure(C.create_string_buffer, MAX_BLOCK)
            if stages is not None:
                stages.append(BufferStage("byte_stream_output_buffer", allocated, MAX_BLOCK, MAX_BLOCK, 0))
        else:
            dst = None
        dictionary_copied = dictionary_allocated = dictionary_peak = None
        lz4_dictionary = bool(dictionary) and self.codec == CODECS["35"][0]
        reset_block = lz4_dictionary and not info["streaming"]
        self.reset_stats()
        with self.context(info, dictionary) as (ctx, initialized):
            iw, ic = initialized.wall_ns, initialized.cpu_ns
            for offset, length, size in pieces:
                boundary = (offset, offset + length == len(data)) if fragment is not None else None
                segments, spent, reset = self._piece(ctx, encode, origin + offset, length, size, info,
                                                     reset_block, dst, copies, fragment=boundary)
                produced = sum(map(len, segments))
                if not encode and produced != size:
                    raise ValueError("native byte block returned an unexpected length")
                sizes.append(produced)
                output.extend(segments)
                wall += spent.wall_ns; cpu += spent.cpu_ns
                iw += reset.wall_ns; ic += reset.cpu_ns
            if lz4_dictionary:
                # LZ4F CDict owns a second copy of the effective suffix. Raw LZ4 borrows the session bytes.
                dictionary_copied = len(dictionary) + (min(len(dictionary), 65536) if encode and not reset_block else 0)
                dictionary_allocated = dictionary_peak = self.lz4_dictionary_bytes(ctx)
            elif dictionary and self.codec == CODECS["32"][0]:
                dictionary_copied = len(dictionary)
                memory = DictionaryUsage()
                self.brotli_dictionary_usage(ctx, encode, C.byref(memory))
                dictionary_allocated, dictionary_peak = memory.allocated, memory.peak
        stats = Stats(); self.stats(C.byref(stats))
        count = sum(sizes)
        if fragment is not None:
            sizes = [count]
        if stages is not None and copies:
            copied = Timing(sum(t.wall_ns for t in copies), sum(t.cpu_ns for t in copies))
            stages.append(BufferStage("byte_extended_copy_output", copied, count, count, count, len(copies)))
        if len(output) == 1:
            data_out = output[0]
        else:
            data_out, joined = measure(b"".join, output)
            if stages is not None and output:
                stages.append(BufferStage("byte_extended_join", joined, count, count, count))
        return (data_out, tuple(sizes), Timing(wall, cpu),
                Initialization(iw, ic, dictionary_copied, dictionary_allocated, dictionary_peak),
                {key: getattr(stats, key) for key, _ in Stats._fields_})

    def train(self, data, training, *, stages=None):
        unknown = training.keys() - {"sample_bytes", "capacity"}
        if unknown:
            raise ValueError(f"unknown Zstandard training parameters: {', '.join(sorted(unknown))}")
        sample_bytes = int_option(training, "sample_bytes", 512, 16, len(data))
        capacity = int_option(training, "capacity", 8192, 256, min(len(data), 1 << 24))
        out, sample = BlockBuffer(), TrainingMeasurement()
        rc = self.trainer(data, len(data), sample_bytes, capacity, C.byref(out), C.byref(sample))
        self.require(rc)
        try:
            model, copied = measure(C.string_at, out.data, out.size)
        finally:
            self.block_free(out.owner)
        if stages is not None:
            buffers = sample.sizes_capacity + sample.dictionary_capacity
            stages.append(adapter_stage('dictionary_prepare_samples', 'forward', [
                (sample.prepare_wall, sample.prepare_cpu, len(data), sample.sizes_capacity, buffers)],
                copied_bytes=0, in_place=False))
            stages.append(adapter_stage('dictionary_copy_output', 'forward', [
                (copied.wall_ns, copied.cpu_ns, len(model), len(model), len(model))],
                copied_bytes=len(model), in_place=False))
        return model, Timing(sample.fit_wall, sample.fit_cpu)


def dictionary_for(info, raw):
    if info["model"] is not None:
        dictionary = read_artifact(info["model"], "native dictionary")
        if not dictionary:
            raise ReadError(f"native dictionary file is empty: {info['model']}")
        return dictionary
    return raw[:info["dictionary_prefix_bytes"]]
