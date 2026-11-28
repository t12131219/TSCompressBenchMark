from __future__ import annotations

import ctypes as C

from .native import BufferResult, Timing, bind, library, measure, require_success

CODECS = {"9": (0, "ALP Auto"), "10": (2, "ALP-RD")}
BACKENDS = {"scalar-unfused": 0, "falp-scalar": 1, "falp-avx2": 2, "falp-auto": 3, "falp-avx512bw": 4}
BACKEND_NAMES = {value: name for name, value in BACKENDS.items()}


VECTOR_BACKENDS = {
    "scalar_vectors": "scalar-unfused", "falp_scalar_vectors": "falp-scalar",
    "falp_avx2_vectors": "falp-avx2", "falp_avx512bw_vectors": "falp-avx512bw",
    "rd_vectors": "rd",
}


def container_header_bytes(rows):
    return 5 + max(1, (rows.bit_length() + 6) // 7)


class EncodeStats(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in (
        "alp_groups", "rd_groups", "coded_vectors")]


class TailStats(C.Structure):
    _fields_ = [("wall_ns", C.c_uint64), ("cpu_ns", C.c_uint64)]


class DecodeStats(C.Structure):
    _fields_ = [("effective_backend", C.c_int), *[(name, C.c_uint64) for name in (
        "scalar_vectors", "falp_scalar_vectors", "falp_avx2_vectors", "rd_vectors", "falp_avx512bw_vectors")]]


class Alp:
    def __init__(self, root):
        lib = library(root, "alp-native", "libbasebench_alp.so")
        vp, sz, ui = C.c_void_p, C.c_size_t, C.c_uint
        self.compress_bound = bind(lib, "alpn_compress_bound", [sz, ui], sz)
        self.compress = bind(lib, "alpn_compress_ex", [vp, sz, ui, C.c_int, vp, sz, C.POINTER(sz), C.POINTER(EncodeStats), C.POINTER(TailStats)])
        self.inspect = bind(lib, "alpn_inspect", [vp, sz, C.POINTER(ui), C.POINTER(sz)])
        self.decompress = bind(lib, "alpn_decompress_ex", [vp, sz, sz, vp, sz, C.POINTER(sz), C.c_int, C.POINTER(DecodeStats)])
        self.available = bind(lib, "alpn_backend_available", [C.c_int, ui])

    def check_backend(self, backend, width):
        if backend not in BACKENDS or not self.available(BACKENDS[backend], width):
            raise ValueError(f"ALP backend {backend} is unavailable for float{width} on this build and CPU")

    def encode_measured(self, data, width, mode, *, stages=None):
        count = len(data) // (width // 8)
        capacity = self.compress_bound(count, width)
        if not capacity:
            raise ValueError("ALP requires a nonempty input and a supported buffer size")
        out, used, stats = C.create_string_buffer(capacity), C.c_size_t(), EncodeStats()
        tail = TailStats()
        rc, timing = measure(self.compress, data, count, width, mode, out, capacity, C.byref(used),
                             C.byref(stats), C.byref(tail))
        require_success(rc, "ALP encode")
        timing = Timing(timing.wall_ns - tail.wall_ns, timing.cpu_ns - tail.cpu_ns)
        frame, copied = measure(C.string_at, out, used.value)
        if stages is not None:
            if rows := count % 1024:
                item = width // 8
                stages.append(("alp_pad_tail_vector", Timing(tail.wall_ns, tail.cpu_ns), rows * item, 1024 * item, 0))
            size = len(frame)
            stages.append(("alp_copy_encoded_frame", copied, size, size, size))
        return BufferResult(frame, timing, capacity,
                            {name: getattr(stats, name) for name, _ in EncodeStats._fields_})

    def encode(self, data, width, mode):
        return self.encode_measured(data, width, mode).data

    def decode_measured(self, frame, max_count, backend="scalar-unfused", *, stages=None):
        width, count = C.c_uint(), C.c_size_t()
        rc, header = measure(self.inspect, frame, len(frame), C.byref(width), C.byref(count))
        require_success(rc, "ALP header read")
        if count.value > max_count:
            raise ValueError("ALP frame contains more values than the input window")
        self.check_backend(backend, width.value)
        out = C.create_string_buffer(count.value * (width.value // 8))
        stats, used = DecodeStats(), C.c_size_t()
        rc, timing = measure(self.decompress, frame, len(frame), max_count, out, count, C.byref(used),
                             BACKENDS[backend], C.byref(stats))
        require_success(rc, "ALP decode")
        vectors = {name: getattr(stats, name) for name in VECTOR_BACKENDS}
        paths = [path for name, path in VECTOR_BACKENDS.items() if vectors[name]]
        decoded, copied = measure(C.string_at, out, len(out))
        if stages is not None:
            # ALN2: four magic bytes, one width byte, and a canonical unsigned varint count.
            header_bytes = container_header_bytes(count.value)
            stages.extend((("alp_inspect_header", header, header_bytes, C.sizeof(width) + C.sizeof(count), 0),
                           ("alp_copy_output", copied, len(out), len(out), len(out))))
        return BufferResult(decoded, timing, len(out), {"width": width.value, "rows": used.value,
                            "decode_policy": BACKEND_NAMES[stats.effective_backend],
                            "decode_paths": paths, **vectors})

    def decode(self, frame, max_count):
        result = self.decode_measured(frame, max_count)
        return result.data, result.options["width"], result.options["rows"]


def encode(data, root, selection, dtype):
    return Alp(root).encode(data, int(dtype[5:]), CODECS[selection][0]), CODECS[selection][1]


def decode(frame, root, selection, rows):
    return Alp(root).decode(frame, rows)[0]
