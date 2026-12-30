"""Measure native thread or independent worker scaling on physical cores."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import statistics
import tempfile
import time
from functools import cache
from multiprocessing import shared_memory
from types import ModuleType
from pathlib import Path

from tscb.bench.discover import BenchItem
from tscb.bench.planner import check_compatibility, load_limits
from tscb.inputs.assessment import SourceInputReject
from tscb.inputs.typed_input import PreparedInput, WIDTH
from tscb.runner import chimp, delivery, elf, execute, native
from tscb.runner.parallel import thread_parameter

from analysis import pipeline
from analysis.features.metadata_catalog import get_dataset_metadata
from analysis.instrumentation import select_physical_cores
from analysis.instrumentation.native_counters import is_instrumented_build
from ._special_tracks import export_track, ratio, require_serial_timing, track_parser
from .run_corpus import _run_cases, build_v_case_matrix


def _thread_metrics(row):
    if row["status"] != "passed":
        return {}
    record = pipeline._read_json(Path(row["run_dir"]) / "records.json")
    execution = record["execution"]
    performance = record["performance"]
    enc_wall = performance.get("encode_window_ns_median")
    dec_wall = performance.get("decode_frame_ns_median")
    cpu_ns, dec_cpu_ns = record.get("encode_cpu_ns_median"), record.get("decode_cpu_ns_median")
    groups = record.get("column_groups") or [record]
    if row["mode"] == "external-workers":
        enc_wall = performance["table_group_execution_wall_ns"]
        dec_wall = None
        samples = [sample.get("cpu_ns") for stage in performance["stages"]
                   if stage["name"] == "codec_encode" for sample in stage["samples"]]
        cpu_ns = sum(samples) if samples and all(sample is not None for sample in samples) else None
    rows, columns = record["shape"]
    logical = record.get("logical_value_bytes", record["value_bytes"])
    return {"cpu_budget": execution["cpu_budget"],
            "external_workers_observed": execution.get("external_workers_observed", 0),
            "wall_ns": enc_wall, "cpu_ns": cpu_ns, "decode_wall_ns": dec_wall, "decode_cpu_ns": dec_cpu_ns,
            "encode_wall_ns_median": enc_wall, "decode_wall_ns_median": dec_wall,
            "encode_kernel_ns_median": record.get("encode_ns_median"),
            "decode_kernel_ns_median": record.get("decode_ns_median"),
            "actual_rows": rows, "actual_columns": columns, "logical_bytes": logical,
            "num_blocks": len(groups), "bytes_per_block": logical / len(groups),
            "block_partition_mode": "per_worker" if row["mode"] == "external-workers" else None,
            "affinity_applied": bool(row["cpu_affinity"]),
            "timing_valid": bool(row["cpu_affinity"]) and row["build_variant"] == "native"}


def _cache_worker_libraries():
    # The worker uses one build for its lifetime. Reuse handles across both
    # runner paths, including adapters that import library directly.
    library = native.library
    load = cache(library)
    adapters = [x for x in vars(execute).values() if isinstance(x, ModuleType)
                and x.__name__.startswith("tscb.runner.")]
    for module in (execute, native, elf, chimp, *adapters):
        if getattr(module, "library", None) is library:
            module.library = load


def _external_worker(conn, start_barrier, end_barrier, root, child_doc, shm_name, specs, assigned, core):
    shm = None
    try:
        try:
            os.sched_setaffinity(0, {core})
            affinity_applied = os.sched_getaffinity(0) == {core}
        except (AttributeError, OSError):
            affinity_applied = False
        shm, parts = _worker_parts(shm_name, specs, assigned)
        root = Path(root)
        timing = execute._timing_options(child_doc)
        child_doc = {**child_doc, "execution": {**child_doc["execution"], **timing}}
        _cache_worker_libraries()
        documents = {id(part): {**child_doc, "params": specs[index]["params"]}
                     for index, part in zip(assigned, parts, strict=True)}
        inputs = {id(part): execute._input_for(documents[id(part)], part) for part in parts}
        execute._input_for = lambda doc, part: inputs[id(part)]
        inspected = {id(part): execute._inspect(documents[id(part)], part, 0) for part in parts}

        def inspect(doc, part, load_ns):
            info = inspected[id(part)]
            return {**info, "execution": dict(info["execution"])}

        execute._inspect = inspect
        execute._timing_options = lambda doc: timing
        limits = execute._measurement_limits(child_doc)
        execute._measurement_limits = lambda doc: limits

        frames, summaries = [], []
        for index, part in zip(assigned, parts, strict=True):
            rec, meta, wire = execute._run_prepared(root, documents[id(part)], part)
            frames.append((meta, wire))
            summaries.append({"index": index, "length": len(wire), "frame": meta,
                              "recovery_exact": rec["recovery_exact"], "max_abs_error": rec["max_abs_error"],
                              "encode_kernel_ns": rec["encode_ns_median"],
                              "native_threads": inspected[id(part)]["execution"]["native_threads"],
                              "row_start": specs[index]["row_start"], "rows": part.shape[0]})
        for meta, wire in frames:
            execute._decode_frame(root, dict(meta), wire)
        conn.send(("ready", (affinity_applied, summaries)))
        while True:
            kind, repetitions = conn.recv()
            if kind == "stop":
                return
            samples = []
            for _ in range(repetitions):
                start_barrier.wait()
                start = time.perf_counter_ns()
                if kind == "encode":
                    encoded = [execute._run_prepared(root, documents[id(part)], part, encode_only=True) for part in parts]
                    end = time.perf_counter_ns()
                    kernel_ns = sum(sample["encode_wall_ns"] for sample in encoded)
                else:
                    decoded = [execute._decode_frame(root, dict(meta), wire)[-1] for meta, wire in frames]
                    end = time.perf_counter_ns()
                    kernel_samples = [sample["wall_ns"] for rec in decoded
                                      for stage in rec["performance"].get("stages", ())
                                      if stage["scope"] == "native_codec" for sample in stage["samples"]]
                    kernel_ns = sum(kernel_samples) if kernel_samples else None
                end_barrier.wait()
                samples.append((start, end, kernel_ns))
            conn.send((kind, samples))
    except BaseException as exc:
        start_barrier.abort()
        end_barrier.abort()
        conn.send(("error", repr(exc)))
        raise
    finally:
        if shm is not None:
            shm.close()
        conn.close()


def _delivery_bytes(prepared, summaries, mode):
    groups = []
    offset = 0
    rows, cols = prepared.shape
    for block in sorted(summaries, key=lambda block: block["index"]):
        columns = [block["index"]] if mode == "external-columns" else list(range(cols))
        groups.append({"columns": columns, "offset": offset,
                       **{key: block[key] for key in ("length", "row_start", "rows", "frame", "native_threads")}})
        offset += block["length"]
    frame = groups[0]["frame"]
    metadata = {"format": delivery.FORMAT, "selection": frame["selection"], "version": frame["version"],
                "codec": frame["codec"], "dtype": prepared.dtypes[0] if len(set(prepared.dtypes)) == 1 else prepared.dtypes,
                "column_dtypes": prepared.dtypes, "columns": prepared.columns, "rows": rows,
                "time_delivery": "T+ST+V" if prepared.start_axis is not None else "T+V" if prepared.time_axis is not None else "V",
                "payload_bytes": offset, "groups": groups, "shared_time_bytes": None}
    if mode == "external-block":
        block_rows = groups[0]["rows"]
        if all(g["row_start"] == i * block_rows and g["rows"] == min(block_rows, rows - i * block_rows)
               for i, g in enumerate(groups)):
            metadata["independent_rows"] = block_rows
    metadata = (json.dumps(metadata, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    return offset, len(metadata)


def _worker_parts(shm_name, specs, assigned):
    shm = shared_memory.SharedMemory(name=shm_name)
    buf = shm.buf
    parts = []
    for index in assigned:
        spec = specs[index]
        def get(desc):
            return None if desc is None else bytes(buf[desc[0]:desc[0] + desc[1]])
        values = tuple(get(x) for x in spec["values"]) if spec["typed"] else get(spec["values"][0])
        missing = dict(spec["missing"])
        if missing.get("mask") is not None:
            missing["mask"] = tuple(get(x) for x in missing["mask"])
        parts.append(PreparedInput(values, tuple(spec["dtypes"]), tuple(spec["shape"]), tuple(spec["columns"]),
                                   missing, get(spec["time_axis"]), dict(spec["provenance"]),
                                   get(spec["start_axis"]), get(spec["coordinate_axis"])))
    return shm, parts


def _pack_parts(parts, row_starts):
    raw = []
    offset = 0

    def add(value):
        nonlocal offset
        if value is None:
            return None
        value = bytes(value)
        desc = (offset, len(value))
        offset += len(value)
        raw.append(value)
        return desc
    specs = []
    for part, row_start in zip(parts, row_starts, strict=True):
        masks = part.missing.get("mask")
        specs.append({"values": [add(x) for x in part.value_buffers], "typed": not isinstance(part.values, bytes),
                      "dtypes": part.dtypes, "shape": part.shape, "columns": part.columns,
                      "missing": {k: ([add(x) for x in masks] if k == "mask" and masks is not None else v)
                                  for k, v in part.missing.items() if k != "mask" or masks is not None},
                      "row_start": row_start, "time_axis": add(part.time_axis), "start_axis": add(part.start_axis),
                      "coordinate_axis": add(part.coordinate_axis), "provenance": part.provenance})
    payload = b"".join(raw)
    shm = shared_memory.SharedMemory(create=True, size=max(1, len(payload)))
    shm.buf[:len(payload)] = payload
    return shm, specs


def _stats(values):
    values = list(values)
    if len(values) == 1:
        p05 = p50 = p95 = values[0]
        iqr = 0.0
        cv = 0.0
    else:
        q = statistics.quantiles(values, n=20, method="inclusive")
        p05, p50, p95 = q[0], statistics.median(values), q[18]
        iqr = statistics.quantiles(values, n=4, method="inclusive")[2] - statistics.quantiles(values, n=4, method="inclusive")[0]
        cv = statistics.pstdev(values) / statistics.mean(values) if statistics.mean(values) else 0.0
    return p05, p50, p95, iqr, cv


def _config_labels(config):
    source = config["input"].get("source", {})
    path = source.get("path", "")
    cols = config["input"].get("columns") or source.get("columns") or ()
    column = config["input"].get("value_column") or (cols[0] if cols else "")
    return str(path), str(column)


def _prepare_case(config, output_dir):
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir=output_dir, delete=False, encoding="utf-8") as handle:
        json.dump(config, handle)
        config_path = Path(handle.name)
    try:
        return execute.prepare(config_path, project_root=pipeline.ROOT)[:2]
    finally:
        config_path.unlink()


def _checked_params(doc, prepared, limits):
    path, column = _config_labels(doc)
    metadata = get_dataset_metadata(path, column)
    rows, cols = prepared.shape
    item = BenchItem(Path(path), prepared.dtypes[0], row_count=rows, columns=cols,
                     size_tier=metadata.get("size_tier", "unknown"), layout=metadata.get("layout", "v"),
                     has_missing=any(prepared.missing.get("after", ())))
    ok, reason, params = check_compatibility(item, doc["selection"], only_v=True,
                                              model=doc.get("params", {}).get("model"), limits=limits)
    if not ok:
        raise SourceInputReject(reason)
    params = {**params, **doc.get("params", {})}
    try:
        execute._inspect({**doc, "params": params}, prepared, 0)
    except ValueError as exc:
        raise SourceInputReject(str(exc)) from exc
    return params


def _skip_row(config, k, mode, reason):
    dataset_path, column = _config_labels(config)
    return {"status": "skipped", "skip_reason": str(reason), "dataset_path": dataset_path,
            "selection": str(config["selection"]), "column": column, "threads": k, "mode": mode,
            "timing_valid": False}


def _column_parts(prepared):
    rows, cols = prepared.shape
    return [PreparedInput(prepared.column(j), (prepared.dtypes[j],), (rows, 1), (prepared.columns[j],),
                          {key: (values[j],) for key, values in prepared.missing.items()},
                          prepared.time_axis, prepared.provenance, prepared.start_axis, prepared.coordinate_axis)
            for j in range(cols)]


def _external_case(config, k, cores, blocks_per_worker, mode, output_dir, repetitions, limits, fixed_blocks=None):
    if str(config["selection"]) in {"39", "40"}:
        config = {**config, "params": {**config.get("params", {}), "operation": "stream"}}
    root = pipeline.ROOT
    try:
        doc, prepared = _prepare_case(config, output_dir)
        child_doc = {**doc, "repetitions": 1, "min_encode_ms": 0, "min_decode_ms": 0,
                     "execution": {**doc.get("execution", {}), "warmup": 0}}
        if mode == "external-block":
            baseline_params = _checked_params(child_doc, prepared, limits)
        rows, cols = prepared.shape
        if mode == "external-columns":
            if cols < 2:
                raise ValueError("external-columns mode requires a multi-column dataset")
            parts = _column_parts(prepared)
            row_starts = [0] * cols
        else:
            if fixed_blocks is not None and fixed_blocks > rows:
                raise ValueError(f"cannot split {rows} rows into {fixed_blocks} nonempty blocks")
            count = fixed_blocks if fixed_blocks is not None else min(rows, k * blocks_per_worker)
            cuts = [(rows * i // count, rows * (i + 1) // count) for i in range(count)]
            parts = [delivery._row_block(prepared, start, stop, tuple(range(cols))) for start, stop in cuts]
            row_starts = [start for start, _ in cuts]
        part_params = [_checked_params(child_doc, part, limits) for part in parts]
    except SourceInputReject as exc:
        return _skip_row(config, k, mode, exc)

    baseline_cr = None
    if mode == "external-block":
        baseline, _, _ = execute._run_prepared(root, {**child_doc, "params": baseline_params}, prepared)
        baseline_cr = baseline["compression_ratio_complete_delivery"]
    shm, specs = _pack_parts(parts, row_starts)
    for spec, params in zip(specs, part_params, strict=True):
        spec["params"] = params
    ctx = mp.get_context("spawn")
    active_cores = cores[:len(parts)]
    observed = len(active_cores)
    start_barrier = ctx.Barrier(observed + 1)
    end_barrier = ctx.Barrier(observed + 1)
    conns, processes = [], []
    try:
        for worker, core in enumerate(active_cores):
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=_external_worker,
                               args=(child, start_barrier, end_barrier, str(root), child_doc, shm.name, specs,
                                     range(worker, len(parts), observed), core))
            proc.start()
            child.close()
            conns.append(parent)
            processes.append(proc)
        summaries, affinities = [], []
        workers_observed = 0
        for conn in conns:
            kind, value = conn.recv()
            if kind != "ready":
                raise RuntimeError(value)
            affinity_applied, blocks = value
            affinities.append(affinity_applied)
            summaries.extend(blocks)
            workers_observed += bool(blocks)
        spans, kernel_work = {}, {}
        for kind in ("encode", "decode"):
            for conn in conns:
                conn.send((kind, repetitions))
            for _ in range(repetitions):
                start_barrier.wait()
                end_barrier.wait()
            worker_samples = []
            for conn in conns:
                response, values = conn.recv()
                if response != kind:
                    raise RuntimeError(values)
                worker_samples.append(values)
            spans[kind], kernel_work[kind] = [], []
            for samples in zip(*worker_samples, strict=True):
                spans[kind].append(max(end for _, end, _ in samples) - min(start for start, _, _ in samples))
                if all(work is not None for _, _, work in samples):
                    kernel_work[kind].append(sum(work for _, _, work in samples))
        encode_samples, decode_samples = spans["encode"], spans["decode"]
        enc_p05, enc_p50, enc_p95, enc_iqr, enc_cv = _stats(encode_samples)
        dec_p05, dec_p50, dec_p95, dec_iqr, dec_cv = _stats(decode_samples)
        payload, metadata_bytes = _delivery_bytes(prepared, summaries, mode)
        complete = payload + metadata_bytes
        logical = rows * sum(WIDTH[d] for d in prepared.dtypes)
        cr = logical / complete if complete else None
        dataset_path, column = _config_labels(config)
        affinity_applied = all(affinities)
        instrumented = is_instrumented_build(pipeline._build_directory(None))
        return {"status": "passed", "dataset_path": dataset_path, "selection": str(config["selection"]),
                "column": column, "threads": k, "mode": mode, "wall_ns": enc_p50, "decode_wall_ns": dec_p50,
                "encode_wall_ns_median": enc_p50, "decode_wall_ns_median": dec_p50,
                "encode_kernel_work_ns_warmup": sum(block["encode_kernel_ns"] for block in summaries),
                **{f"{kind}_kernel_work_ns_median": statistics.median(work) if work else None
                   for kind, work in kernel_work.items()},
                "encode_ns_p05": enc_p05, "encode_ns_p50": enc_p50, "encode_ns_p95": enc_p95,
                "encode_ns_iqr": enc_iqr, "encode_ns_cv": enc_cv, "decode_ns_p05": dec_p05,
                "decode_ns_p50": dec_p50, "decode_ns_p95": dec_p95, "decode_ns_iqr": dec_iqr,
                "decode_ns_cv": dec_cv, "encode_bytes_per_second": logical * 1e9 / enc_p50,
                "decode_bytes_per_second": logical * 1e9 / dec_p50, "payload_bytes": payload,
                "complete_delivery_bytes": complete, "frame_metadata_bytes": metadata_bytes, "compression_ratio_payload": logical / payload if payload else None,
                "compression_ratio_complete_delivery": cr, "baseline_cr_complete_delivery": baseline_cr,
                "cr_delta_pct": (cr - baseline_cr) / baseline_cr * 100 if baseline_cr else None,
                "recovery_exact": all(x["recovery_exact"] for x in summaries),
                "max_abs_error": max((x["max_abs_error"] or 0 for x in summaries), default=0),
                "timing_valid": affinity_applied and not instrumented, "cpu_budget": k,
                "external_workers_observed": workers_observed, "affinity_applied": affinity_applied,
                "build_variant": "instrumented" if instrumented else "native",
                "actual_rows": rows, "actual_columns": cols, "logical_bytes": logical,
                "bytes_per_block": logical / len(parts), "num_blocks": len(parts),
                "block_partition_mode": "fixed" if fixed_blocks is not None else "per_worker"}
    finally:
        for conn in conns:
            try: conn.send(("stop", 0))
            except (BrokenPipeError, EOFError, OSError): pass
            conn.close()
        for proc in processes:
            proc.join(timeout=10)
            if proc.is_alive(): proc.terminate(); proc.join()
        shm.close()
        shm.unlink()


def _compatible_cases(configs, k, mode, output_dir, limits):
    for config in configs:
        if mode == "native" and str(config["selection"]) in {"39", "40"}:
            config["params"] = {**config.get("params", {}), "operation": "stream"}
        labels = {"threads": k, "mode": mode}
        try:
            doc, prepared = _prepare_case(config, output_dir)
            parts = _column_parts(prepared) if mode == "external-workers" else [prepared]
            params = config.get("params", {}).copy()
            for part in parts:
                params.update(_checked_params(doc, part, limits))
            config = {**config, "params": params}
        except SourceInputReject as exc:
            labels = _skip_row(config, k, mode, exc)
        yield config, labels


def run_thread_scaling(datasets, output_dir, *, selections, threads=(1, 2, 4, 8), mode="native",
                       max_rows=0, repetitions=5, workers: int = 1, blocks_per_worker: int = 1, fixed_blocks: int | None = None):
    require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    valid_modes = {"native", "external-workers", "external-block", "external-columns", "compare"}
    if mode not in valid_modes:
        raise ValueError("mode must be native, external-workers, external-block, external-columns, or compare")
    if blocks_per_worker < 1:
        raise ValueError("blocks_per_worker must be at least 1")
    if fixed_blocks is not None and (fixed_blocks < 1 or mode not in {"external-block", "compare"}):
        raise ValueError("fixed_blocks must be positive and requires external-block or compare mode")
    max_rows = None if max_rows == 0 else max_rows
    threads = tuple(dict.fromkeys(threads))
    if 1 not in threads or any(k < 1 for k in threads):
        raise ValueError("threads must be positive and include 1")
    datasets = tuple(datasets)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    build_dir = pipeline._build_directory(None)
    limits = load_limits()
    if mode in {"external-block", "external-columns"}:
        configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=1,
                                      native_threads=1, delivery_columns="single" if mode == "external-block" else "joint")
        rows = []
        for k in threads:
            cores = select_physical_cores(k)
            for config in configs:
                rows.append(_external_case(config, k, cores, blocks_per_worker, mode, output_dir, repetitions, limits, fixed_blocks))
    elif mode == "compare":
        rows = []
        external_configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                               native_threads=1, delivery_columns="single")
        for k in threads:
            cores = select_physical_cores(k)
            for config in external_configs:
                rows.append(_external_case(config, k, cores, blocks_per_worker, "external-block", output_dir, repetitions,
                                           limits, fixed_blocks))
        native = [sel for sel in selections if thread_parameter(sel) is not None]
        if native:
            for k in threads:
                cores = select_physical_cores(k)
                configs = build_v_case_matrix(native, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                              native_threads=k, delivery_columns="single")
                cases = _compatible_cases(configs, k, "native", output_dir, limits)
                rows.extend(_run_cases(cases, output_dir, "thread_scaling", workers=workers, cpu_affinity=cores,
                                       build_dir=build_dir, enrich=_thread_metrics, export=False).to_dict("records"))
    else:
        if mode == "native" and (unsupported := [sel for sel in selections if thread_parameter(sel) is None]):
            raise ValueError(f"selections do not support native threading: {', '.join(unsupported)}")
        rows = []
        for k in threads:
            configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                          native_threads=k if mode == "native" else 1,
                                          delivery_columns="separate" if mode == "external-workers" else "single")
            if mode == "external-workers":
                configs = [config for config in configs if "columns" in config["delivery"]]
                if not configs:
                    raise ValueError("external-workers mode requires a multi-column dataset")
                for config in configs:
                    config["execution"] = {**config["execution"], "external_workers": k}
            cases = _compatible_cases(configs, k, mode, output_dir, limits)
            rows.extend(_run_cases(cases, output_dir, "thread_scaling", workers=workers, cpu_affinity=select_physical_cores(k),
                                   build_dir=build_dir, enrich=_thread_metrics, export=False).to_dict("records"))
    index = {(row["dataset_path"], row["selection"], row["column"], row["mode"], row["threads"]): row for row in rows
             if row.get("status") == "passed"}
    for row in rows:
        single = index.get((row["dataset_path"], row["selection"], row["column"], row["mode"], 1), {})
        speedup = ratio(single.get("wall_ns"), row.get("wall_ns")) if row.get("status") == "passed" else None
        dec_speedup = ratio(single.get("decode_wall_ns"), row.get("decode_wall_ns")) if row.get("status") == "passed" else None
        row.update(speedup_vs_t1=speedup, parallel_efficiency=ratio(speedup, row["threads"]),
                   decode_speedup_vs_t1=dec_speedup, decode_parallel_efficiency=ratio(dec_speedup, row["threads"]))
    return export_track(rows, output_dir, "thread_scaling")


def main(argv=None):
    parser = track_parser(__doc__)
    parser.set_defaults(max_rows=0)
    parser.add_argument("--fixed-blocks", type=int)
    parser.add_argument("--threads", type=int, nargs="+", default=(1, 2, 4, 8))
    parser.add_argument("--blocks-per-worker", type=int, default=1)
    parser.add_argument("--mode", choices=("native", "external-workers", "external-block", "external-columns", "compare"), default="native")
    return run_thread_scaling(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
