"""Read Tier 3.2 counters from native encoders built with TSCB_INSTRUMENT."""

import ctypes as C
import json
import os
from pathlib import Path

import numpy as np

from tscb.runner.native import bind, require_success
from tscb.runner.serf import XorConfig
from tscb.runner.zfp import Config as ZfpConfig

from .native_counters import _reset_native_instrument


_ROOT = Path(__file__).resolve().parents[2]
_LIBRARIES = {
    "elf": ("xor/elf-selfstar-native", "elf"),
    "chimp": ("chimp-native-v2", "chimp"),
    "alp": ("alp-native", "alp"),
    "lz4": ("lzbench-native", "lzbench"),
    "serf-xor": ("serf-xor-fixed", "serf_xor"),
    "zfp": ("zfp-native", "zfp"),
}
_P, _Z = C.c_void_p, C.c_size_t
_PZ, _PP, _PU64 = C.POINTER(_Z), C.POINTER(_P), C.POINTER(C.c_uint64)


def _elf(lib, data):
    count = data.size
    block = min(count, 10000)
    blocks = (count + block - 1) // block
    wire = C.create_string_buffer(12 * count + 320 * blocks)
    lengths = (_Z * blocks)()
    encode = bind(lib, "bb_elf_encode", [C.c_int, C.c_int, C.c_int, _P, _Z, _Z, _P, _Z,
                                        _PZ, _PZ, _Z, _PU64, _PU64])
    require_success(encode(0, 64, 0, data.ctypes.data, count, block, wire, len(wire),
                           C.byref(_Z()), lengths, blocks, C.byref(C.c_uint64()),
                           C.byref(C.c_uint64())), "ELF encode")


def _chimp(lib, data):
    encode = bind(lib, "bb_chimp_encode", [C.c_int, C.c_uint, C.c_uint, C.c_int, _P, _Z,
                                          _PP, _PZ, _PU64, _PU64])
    free = bind(lib, "bb_chimp_free", [_P], None)
    output = _P()
    require_success(encode(0, 64, 1, 0, data.ctypes.data, data.size, C.byref(output),
                           C.byref(_Z()), C.byref(C.c_uint64()), C.byref(C.c_uint64())), "Chimp encode")
    free(output)


def _alp(lib, data):
    encode = bind(lib, "bb_alp_encode", [_P, _Z, C.c_uint, C.c_int, _PP, _PZ])
    free = bind(lib, "bb_alp_free", [_P], None)
    output = _P()
    require_success(encode(data.ctypes.data, data.size, 64, 0, C.byref(output), C.byref(_Z())), "ALP encode")
    free(output)


def _lz4(lib, data, read):
    create = bind(lib, "ln_create", [C.c_int, C.c_int, _PP])
    destroy = bind(lib, "ln_destroy", [_P], None)
    bound = bind(lib, "ln_compress_bound", [C.c_int, _Z], _Z)
    encode = bind(lib, "ln_compress", [_P, _P, _Z, _P, _Z, _PZ])
    context = _P()
    require_success(create(3, 0, C.byref(context)), "LZ4 create")
    try:
        for start in range(0, max(1, data.nbytes), 65536):
            count = min(65536, data.nbytes - start)
            wire = C.create_string_buffer(bound(3, count))
            require_success(encode(context, data.ctypes.data + start, count, wire, len(wire),
                                   C.byref(_Z())), "LZ4 encode")
        return read()
    finally:
        destroy(context)


def _serf_xor(lib, data, read):
    create = bind(lib, "serf_xor_create", [C.POINTER(XorConfig), _PP])
    destroy = bind(lib, "serf_xor_destroy", [_P], None)
    encode = bind(lib, "serf_xor_encode", [_P, _P, _Z, _PP, _PZ, _PU64])
    context = _P()
    require_success(create(C.byref(XorConfig(64, 0.01, 1024, 0)), C.byref(context)), "Serf-XOR create")
    try:
        for start in range(0, data.size, 1024):
            block = data[start:start + 1024]
            require_success(encode(context, block.ctypes.data, block.size, C.byref(_P()),
                                   C.byref(_Z()), C.byref(C.c_uint64())), "Serf-XOR encode")
            yield read()
    finally:
        destroy(context)


def _zfp(lib, data):
    create = bind(lib, "zn_create", [C.POINTER(ZfpConfig), _PP])
    destroy = bind(lib, "zn_destroy", [_P], None)
    encode = bind(lib, "zn_encode", [_P, _P, _Z, _PZ])
    config = ZfpConfig(4, 1, (_Z * 4)(data.size, 1, 1, 1), 0, 0)
    context = _P()
    require_success(create(C.byref(config), C.byref(context)), "ZFP create")
    try:
        require_success(encode(context, data.ctypes.data, data.nbytes, C.byref(_Z())), "ZFP encode")
    finally:
        destroy(context)


def probe_native(codec: str, values, *, build_dir: Path | str | None = None) -> dict[str, int]:
    """Encode float64 values (raw bytes for LZ4) and return the codec's counters.

    Counts are summed across native blocks when the probe makes multiple calls.
    ZFP reports its native mode enum (0 for reversible). A build without the
    getter raises RuntimeError. An explicit build_dir takes precedence over
    BUILD_DIR; the default is the repository's build-instrument directory.
    """
    if codec not in _LIBRARIES:
        raise ValueError(f"unknown native codec {codec!r}; choose from {', '.join(_LIBRARIES)}")
    project, library = _LIBRARIES[codec]
    build = Path(build_dir if build_dir is not None else os.environ.get("BUILD_DIR", _ROOT / "build-instrument"))
    path = build.resolve() / "native" / "codecs" / project / f"libtscb_{library}.so"
    lib = C.CDLL(str(path))
    try:
        get = bind(lib, "tscb_get_last_instrument", [_P, _Z, _PZ])
    except AttributeError as exc:
        raise RuntimeError(f"{path} was built without TSCB_INSTRUMENT") from exc
    _reset_native_instrument(lib)

    def read():
        output, written = C.create_string_buffer(512), _Z()
        require_success(get(output, len(output), C.byref(written)), "read native counters")
        return json.loads(output.raw[:written.value])

    if codec == "lz4":
        data = (np.frombuffer(values, dtype=np.uint8) if isinstance(values, (bytes, bytearray, memoryview))
                else np.ascontiguousarray(values))
    else:
        data = np.ascontiguousarray(values, dtype=np.float64).ravel()
        if not data.size:
            raise ValueError(f"{codec} requires at least one value")

    if codec == "lz4":
        return _lz4(lib, data, read)
    if codec == "serf-xor":
        totals = {}
        for counters in _serf_xor(lib, data, read):
            for name, value in counters.items():
                totals[name] = totals.get(name, 0) + value
        return totals
    {"elf": _elf, "chimp": _chimp, "alp": _alp, "zfp": _zfp}[codec](lib, data)
    return read()
