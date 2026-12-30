"""Read Tier 3.2 counters from native encoders built with TSCB_INSTRUMENT."""

import ctypes as C
import json
import os
import csv
from dataclasses import replace
import gzip
import tempfile
from pathlib import Path

import numpy as np

from tscb.runner.native import bind, require_success
from tscb.runner.serf import XorConfig
from tscb.runner.zfp import Config as ZfpConfig

from . import native_counters
from .native_counters import _reset_native_instrument, is_instrumented_build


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


DEFAULT_WHITEBOX_SELECTIONS = ("1", "6", "9", "10", "12", "18", "20", "28", "31", "35", "40", "41", "44", "52", "63", "83")

def _case_config(item, selection, max_rows, only_v, override):
    columns = list(item.columns_list or [f"value_{i + 1}" for i in range(item.columns)])
    source = {"path": str(item.dataset_path or item.path), "format": item.path.suffix.lower().lstrip("."), "dtype": item.dtype, "columns": columns}
    if item.path.suffix.lower() in {".csv", ".txt"}:
        source.update({"header": bool((item.metadata or {}).get("_columns")), "delimiter": "," if item.path.suffix.lower() == ".csv" else " ", "decimal": "."})
    if item.time_unit: source["time"] = {"column": columns[0], "unit": item.time_unit}
    return {"selection": str(selection), "input": {"source": source, "max_rows": max_rows},
            "delivery": {"time_mode": "only-v" if only_v else ("tv" if item.layout in {"tv", "structured_tv"} else "only-v")},
            "params": dict(override)}

def _existing_rows(path):
    rows = []
    if not path.is_file(): return rows
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            for line in f:
                if line.strip(): rows.append(json.loads(line))
    except (OSError, ValueError, EOFError):
        return []
    return rows

def _row_from_result(item, selection, effective_rows, params_signature, result=None, error=None):
    records = (result or {}).get("records") or {}
    record = records if isinstance(records, dict) else (records[-1] if records else {})
    counters = (result or {}).get("counters") or {}
    payload = record.get("payload_bytes")
    input_bytes = record.get("input_bytes", effective_rows * max(1, int(item.columns)) * (int(item.value_bytes) or 8))
    ratio = record.get("compression_ratio_payload")
    if ratio is None:
        ratio = (input_bytes / payload if payload else record.get("compression_ratio"))
    row = {"build_variant":"instrumented", "timing_valid":False, "dataset_id":item.dataset_id or item.path.stem,
           "path":str(item.path), "selection":str(selection), "codec":record.get("codec") or record.get("project") or "",
           "dtype":item.dtype, "rows":effective_rows, "source_rows":item.row_count, "columns":item.columns,
           "params_signature":params_signature,
           "status":"failed" if error else record.get("status", "passed"), "error":str(error or record.get("error", "")),
           "compression_ratio":ratio, "payload_bytes":payload,
           "input_bytes":input_bytes, "recovery_exact":record.get("recovery_exact"),
           "counters_json":json.dumps(counters, sort_keys=True) if counters else ""}
    row.update({f"counter_{k}": v for k, v in counters.items()})
    return row

def run_manifest_probe(inputs, output_dir, *, selections=DEFAULT_WHITEBOX_SELECTIONS, build_dir=None,
                       max_rows=65536, resume=True, only_v=True) -> dict:
    if max_rows is not None and max_rows < 1:
        raise ValueError("max_rows must be positive")
    build = Path(build_dir if build_dir is not None else os.environ.get("BUILD_DIR", _ROOT / "build-instrument")).resolve()
    if not is_instrumented_build(build):
        raise ValueError("white-box probe requires an instrumented build (TSCB_INSTRUMENT=ON)")
    from tscb.bench.discover import discover
    from tscb.bench.planner import check_compatibility, load_limits
    items = discover(inputs)
    output_dir = Path(output_dir).resolve(); output_dir.mkdir(parents=True, exist_ok=True)
    jsonl = output_dir / "whitebox_counters.jsonl.gz"
    rows = [r for r in _existing_rows(jsonl) if "params_signature" in r] if resume else []
    done = {(r["path"], r["selection"], r["rows"], r["params_signature"]) for r in rows}
    attempted = passed = failed = skipped = 0
    limits = load_limits()
    with tempfile.TemporaryDirectory() as temporary:
        temp_root = Path(temporary)
        for item in items:
            effective_rows = item.row_count if max_rows is None else min(item.row_count, max_rows)
            window = replace(item, row_count=effective_rows)
            for selection in selections:
                selection = str(selection)
                ok, _, override = check_compatibility(window, selection, only_v=only_v, limits=limits)
                if not ok:
                    skipped += 1
                    continue
                config = _case_config(item, selection, effective_rows, only_v, override)
                signature = json.dumps({"params": config["params"], "delivery": config["delivery"]},
                                       sort_keys=True, separators=(",", ":"))
                key = (str(item.path), selection, effective_rows, signature)
                if key in done:
                    continue
                attempted += 1
                try:
                    case_dir = temp_root / f"case_{attempted:06d}"
                    result = native_counters.run_instrumented_case(config, case_dir, build_dir=build)
                    row = _row_from_result(item, selection, effective_rows, signature, result=result)
                except (RuntimeError, ValueError, OSError, TypeError) as exc:
                    row = _row_from_result(item, selection, effective_rows, signature, error=exc)
                rows.append(row); done.add(key)
                if row["status"] == "passed": passed += 1
                else: failed += 1
    rows.sort(key=lambda r: (str(r.get("path", "")), str(r.get("selection", "")),
                             r.get("rows", 0), r.get("params_signature", "")))
    with gzip.open(jsonl, "wt", encoding="utf-8") as f:
        for row in rows: f.write(json.dumps(row, sort_keys=True) + "\n")
    fields = sorted({k for r in rows for k in r})
    with gzip.open(output_dir / "whitebox_counters.csv.gz", "wt", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields); writer.writeheader(); writer.writerows({k:r.get(k,"") for k in fields} for r in rows)
    per_selection = {}
    for row in rows:
        entry = per_selection.setdefault(str(row.get("selection")), {"attempted":0,"passed":0,"failed":0})
        if row.get("status") in {"passed", "failed"}: entry["attempted"] += 1
        entry[row.get("status")] = entry.get(row.get("status"), 0) + 1
    summary = {"total_items":len(items),"attempted":attempted,"passed":passed,"failed":failed,"skipped":skipped,"build_dir":str(build),"build_variant":"instrumented","timing_valid":False,"per_selection":per_selection,"missing_counters_count":sum(not r.get("counters_json") for r in rows)}
    (output_dir / "whitebox_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary

def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", "--manifest", dest="inputs", nargs="+", type=Path, required=True)
    parser.add_argument("--selections", nargs="+", default=list(DEFAULT_WHITEBOX_SELECTIONS))
    parser.add_argument("--build-dir", type=Path)
    parser.add_argument("--max-rows", type=int, default=65536)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--allow-tv", action="store_true")
    args = parser.parse_args(argv)
    try:
        run_manifest_probe(args.inputs, args.output_dir, selections=args.selections, build_dir=args.build_dir,
                           max_rows=args.max_rows, resume=not args.no_resume, only_v=not args.allow_tv)
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
