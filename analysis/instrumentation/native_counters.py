"""Read the last successful native encode on the calling thread."""

from __future__ import annotations

import ctypes as C
import json
import os
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from tscb.catalog import registry
from tscb.runner import execute, lzbench_extended


ROOT = Path(__file__).resolve().parents[2]
_LIBRARIES = {
    "elf-selfstar-native": ("xor/elf-selfstar-native", "libtscb_elf.so"),
    "chimp-native-v2": ("chimp-native-v2", "libtscb_chimp.so"),
    "serf-xor-fixed": ("serf-xor-fixed", "libtscb_serf_xor.so"),
    "Sprintz-family": ("Sprintz-family", "libtscb_sprintz.so"),
    "alp-native": ("alp-native", "libtscb_alp.so"),
    "zfp-native": ("zfp-native", "libtscb_zfp.so"),
    "timeseries-native": ("timeseries-native", "libts_c_core.so"),
    "plr-native": ("plr-native", "libplr_c.so"),
    "mixsim-native": ("mixsim-native", "libmixsim_c.so"),
    "abba-family-native": ("abba-family-native", "libabba_c.so"),
    "cameo-native": ("cameo-native", "libcameo_c.so"),
    "lzbench-native": ("lzbench-native", "libtscb_lzbench.so"),
    "FiniteStateEntropy": ("FiniteStateEntropy", "libtscb_entropy.so"),
}


def is_instrumented_build(build_dir: Path) -> bool:
    cache = build_dir / "CMakeCache.txt"
    if not cache.is_file():
        return False
    for line in cache.read_text(encoding="utf-8").splitlines():
        if line.startswith("TSCB_INSTRUMENT:"):
            return line.partition("=")[2].upper() in {"ON", "YES", "TRUE", "Y", "1"}
    return False


def query_native_instrument(lib_path: Path) -> dict | None:
    """Return the native counters, or None if the library has no getter."""
    return _read_native_instrument(C.CDLL(str(lib_path.resolve())))


def _read_native_instrument(lib):
    try:
        getter = lib.tscb_get_last_instrument
    except AttributeError:
        return None
    getter.argtypes = [C.POINTER(C.c_char), C.c_size_t, C.POINTER(C.c_size_t)]
    getter.restype = C.c_int
    size = C.c_size_t()
    getter(None, 0, C.byref(size))
    buffer = C.create_string_buffer(size.value + 1)
    if getter(buffer, len(buffer), C.byref(size)):
        raise RuntimeError(f"could not read native counters from {lib._name}")
    return json.loads(buffer.value)


def _reset_native_instrument(lib):
    reset = getattr(lib, "tscb_reset_instrument", None)
    if reset is not None:
        reset.argtypes, reset.restype = [], None
        reset()


def run_instrumented_case(config: dict, output_dir: Path, *, build_dir: Path | None = None) -> dict:
    """Run a case in process and return ``counters`` and ``records``.

    Resolve relative paths in the configuration from the current directory.
    Counters cover one encode of each group on the calling thread.
    Run cases sequentially: BUILD_DIR is shared by the process. An OFF build
    returns None for ``counters``.
    """
    build = (ROOT / "build-instrument" if build_dir is None else build_dir).resolve()
    document, _ = execute.load_config(Path.cwd() / "case.json", deepcopy(config))
    selection = str(document.get("selection", ""))
    project = registry(ROOT).get(selection, {}).get("project")
    params = document.get("params", {})
    operation, level = params.get("operation"), params.get("level")
    if (project not in _LIBRARIES or selection in {"60", "62"}
            or (selection == "31" and operation == "array")
            or (project == "lzbench-native" and (
                operation == "continuation" or lzbench_extended.requested(params)
                or (selection in {"34", "40"} and type(level) is int and level <= 0)
                or (selection == "38" and "level" in params and level != 0)))):
        raise ValueError(f"no native counters for the requested operation of selection {selection}")
    directory, name = _LIBRARIES[project]
    lib_path = build / "native/codecs" / directory / name
    if (ROOT / "runtime/lib" / name).is_file():
        raise ValueError(f"runtime/lib/{name} takes precedence over the requested build")

    previous = os.environ.get("BUILD_DIR")
    with TemporaryDirectory() as temporary:
        path = Path(temporary) / "case.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        try:
            os.environ["BUILD_DIR"] = str(build)
            lib = C.CDLL(str(lib_path.resolve()))
            _reset_native_instrument(lib)
            record = getattr(lib, "tscb_record_instrument", None)
            if record is not None:
                record.argtypes, record.restype = [C.c_uint64], None
            token = execute._native_encode_observer.set(record)
            try:
                execute.run(ROOT, path, output_dir)
                counters = _read_native_instrument(lib)
            finally:
                execute._native_encode_observer.reset(token)
        finally:
            if previous is None:
                os.environ.pop("BUILD_DIR", None)
            else:
                os.environ["BUILD_DIR"] = previous
    records = json.loads((output_dir / "records.json").read_text(encoding="utf-8"))
    if counters is not None and record is not None and project in {
            "elf-selfstar-native", "chimp-native-v2", "serf-xor-fixed"}:
        first_words = 0 if project == "serf-xor-fixed" else counters["block_count"]
        counters["xor_nonzero_count"] = counters["total_values"] - counters["xor_zero_count"] - first_words
        counters["values_encoded"] = counters["total_values"]
        for side in ("leading", "trailing"):
            key = f"{side}_zeros_sum"
            if key in counters:
                counters[f"xor_{key}"] = counters[key]
    return {"counters": counters, "records": records}
