"""Measure native thread or independent worker scaling on physical cores."""

from __future__ import annotations

import json
import math
import multiprocessing as mp
import os
import shutil
import statistics
import tempfile
import time
from multiprocessing import shared_memory
from pathlib import Path

from tscb.inputs.typed_input import PreparedInput, WIDTH
from tscb.runner import delivery, execute
from tscb.runner.parallel import thread_parameter

from analysis import pipeline
from analysis.instrumentation import select_physical_cores
from ._special_tracks import (NATIVE_BUILD, case_identity, export_track, ratio, require_serial_timing,
                              track_parser)
from .run_corpus import _run_cases, build_v_case_matrix


def _thread_metrics(row):
    if row["status"] != "passed":
        return {}
    record = pipeline._read_json(Path(row["run_dir"]) / "records.json")
    execution = record["execution"]
    if row["mode"] == "native":
        wall_ns, cpu_ns = record.get("encode_ns_median"), record.get("encode_cpu_ns_median")
        dec_wall_ns, dec_cpu_ns = record.get("decode_ns_median"), record.get("decode_cpu_ns_median")
    else:
        performance = record["performance"]
        wall_ns = performance["table_group_execution_wall_ns"]
        samples = [sample.get("cpu_ns") for stage in performance["stages"]
                   if stage["name"] == "codec_encode" for sample in stage["samples"]]
        cpu_ns = sum(samples) if samples and all(sample is not None for sample in samples) else None
        dec_wall_ns = dec_cpu_ns = None
    return {"cpu_budget": execution["cpu_budget"], "external_workers_observed": execution.get("external_workers_observed"),
            "wall_ns": wall_ns, "cpu_ns": cpu_ns, "decode_wall_ns": dec_wall_ns, "decode_cpu_ns": dec_cpu_ns}


def _external_worker(conn, start_barrier, end_barrier, root, child_doc, shm_name, specs, assigned, core):
    try:
        try:
            os.sched_setaffinity(0, {core})
        except (AttributeError, OSError):
            pass
        shm, parts = _worker_parts(shm_name, specs, assigned)
        frames = [None] * len(specs)
        while True:
            command = conn.recv()
            if command[0] == "stop":
                return
            if command[0] == "warmup":
                summaries = []
                for index, part in zip(assigned, parts, strict=True):
                    temp = Path(tempfile.mkdtemp(prefix="tscb-block-"))
                    temp.rmdir()
                    try:
                        rec = execute._run_prepared(Path(root), child_doc, part, output=temp)
                        meta, wire = execute.read_saved_frame(temp)
                    finally:
                        shutil.rmtree(temp, ignore_errors=True)
                    frames[index] = (meta, wire)
                    summaries.append({"payload_bytes": rec["payload_bytes"], "child_meta": meta,
                                      "recovery_exact": rec["recovery_exact"], "max_abs_error": rec["max_abs_error"],
                                      "row_start": specs[index]["row_start"], "rows": part.shape[0]})
                conn.send(("warmup", summaries))
            elif command[0] in {"encode", "decode"}:
                repetitions = command[1]
                values = []
                for _ in range(repetitions):
                    start_barrier.wait()
                    t0 = time.perf_counter_ns()
                    if command[0] == "encode":
                        for part in parts:
                            execute._run_prepared(Path(root), child_doc, part, encode_only=True)
                    else:
                        for index in assigned:
                            meta, wire = frames[index]
                            execute._decode_frame(Path(root), dict(meta), wire)
                    elapsed = time.perf_counter_ns() - t0
                    end_barrier.wait()
                    values.append(elapsed)
                conn.send((command[0], values))
    except BaseException as exc:
        try:
            conn.send(("error", repr(exc)))
        except Exception:
            pass
        raise
    finally:
        try:
            shm.close()
        except Exception:
            pass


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
    def add(value):
        if value is None:
            return None
        value = bytes(value)
        desc = (sum(len(x) for x in raw), len(value))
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


def _external_case(config, k, cores, blocks_per_worker, mode, output_dir, repetitions):
    if str(config["selection"]) in {"39", "40"}:
        config = {**config, "params": {**config.get("params", {}), "operation": "stream"}}
    with tempfile.NamedTemporaryFile("w", suffix=".json", dir=output_dir, delete=False, encoding="utf-8") as handle:
        json.dump(config, handle)
        config_path = Path(handle.name)
    try:
        root = pipeline.ROOT
        doc, prepared, _ = execute.prepare(config_path, project_root=root)
        child_doc = dict(doc)
        child_doc["repetitions"] = 1
        child_doc["execution"] = {**doc.get("execution", {}), "warmup": 0, "min_encode_ms": 0, "min_decode_ms": 0}
        if mode == "external-block":
            baseline = execute._run_prepared(root, child_doc, prepared)
            if isinstance(baseline, tuple):
                baseline = baseline[0]
        else:
            baseline = {"compression_ratio_complete_delivery": None}
        rows, cols = prepared.shape
        if mode == "external-columns":
            if cols < 2:
                raise ValueError("external-columns mode requires a multi-column dataset")
            parts = [PreparedInput(prepared.column(j), (prepared.dtypes[j],), (rows, 1), (prepared.columns[j],),
                                   {**prepared.missing, "mask": (prepared.missing.get("mask", ())[j],)} if prepared.missing.get("mask") else prepared.missing,
                                   prepared.time_axis, prepared.provenance, prepared.start_axis, prepared.coordinate_axis)
                     for j in range(cols)]
            row_starts = [0] * cols
        else:
            count = min(rows, k * blocks_per_worker)
            cuts = [(rows * i // count, rows * (i + 1) // count) for i in range(count)]
            parts = [delivery._row_block(prepared, start, stop, tuple(range(cols))) for start, stop in cuts]
            row_starts = [start for start, _ in cuts]
        shm, specs = _pack_parts(parts, row_starts)
        start_barrier = mp.get_context("spawn").Barrier(k + 1)
        end_barrier = mp.get_context("spawn").Barrier(k + 1)
        conns, processes = [], []
        assignments = [[] for _ in range(k)]
        for index in range(len(parts)):
            assignments[index % k].append(index)
        try:
            ctx = mp.get_context("spawn")
            for worker, core in enumerate(cores):
                parent, child = ctx.Pipe()
                proc = ctx.Process(target=_external_worker,
                                   args=(child, start_barrier, end_barrier, str(root), child_doc, shm.name, specs,
                                         assignments[worker], core))
                proc.start()
                child.close()
                conns.append(parent)
                processes.append(proc)
            for conn in conns:
                conn.send(("warmup",))
            summaries = []
            for conn in conns:
                kind, value = conn.recv()
                if kind == "error":
                    raise RuntimeError(value)
                summaries.extend(value)
            encode_samples, decode_samples = [], []
            for kind, target in (("encode", encode_samples), ("decode", decode_samples)):
                for conn in conns:
                    conn.send((kind, repetitions))
                for _ in range(repetitions):
                    start_barrier.wait()
                    t0 = time.perf_counter_ns()
                    end_barrier.wait()
                    target.append(time.perf_counter_ns() - t0)
                for conn in conns:
                    response, values = conn.recv()
                    if response != kind:
                        raise RuntimeError(values)
            enc_p05, enc_p50, enc_p95, enc_iqr, enc_cv = _stats(encode_samples)
            dec_p05, dec_p50, dec_p95, dec_iqr, dec_cv = _stats(decode_samples)
            payload = sum(x["payload_bytes"] for x in summaries)
            directory = json.dumps({"format": "tscb-table-v1", "blocks": summaries}, separators=(",", ":"))
            complete = payload + len(directory.encode())
            logical = rows * sum(WIDTH[d] for d in prepared.dtypes)
            baseline_cr = baseline["compression_ratio_complete_delivery"]
            cr = logical / complete if complete else None
            dataset_path, column = _config_labels(config)
            return {"status": "passed", "dataset_path": dataset_path, "selection": str(config["selection"]),
                    "column": column, "threads": k, "mode": mode, "wall_ns": enc_p50, "decode_wall_ns": dec_p50,
                    "encode_ns_p05": enc_p05, "encode_ns_p50": enc_p50, "encode_ns_p95": enc_p95,
                    "encode_ns_iqr": enc_iqr, "encode_ns_cv": enc_cv, "decode_ns_p05": dec_p05,
                    "decode_ns_p50": dec_p50, "decode_ns_p95": dec_p95, "decode_ns_iqr": dec_iqr,
                    "decode_ns_cv": dec_cv, "encode_bytes_per_second": logical * 1e9 / enc_p50,
                    "decode_bytes_per_second": logical * 1e9 / dec_p50, "payload_bytes": payload,
                    "complete_delivery_bytes": complete, "compression_ratio_payload": logical / payload if payload else None,
                    "compression_ratio_complete_delivery": cr, "baseline_cr_complete_delivery": baseline_cr,
                    "cr_delta_pct": (cr - baseline_cr) / baseline_cr * 100 if baseline_cr else None,
                    "recovery_exact": all(x["recovery_exact"] for x in summaries),
                    "max_abs_error": max((x["max_abs_error"] or 0 for x in summaries), default=0),
                    "timing_valid": True, "cpu_budget": k, "external_workers_observed": k,
                    "num_blocks": len(parts)}
        finally:
            for conn in conns:
                try: conn.send(("stop",))
                except (BrokenPipeError, EOFError, OSError): pass
            for proc in processes:
                proc.join(timeout=10)
                if proc.is_alive(): proc.terminate(); proc.join()
            shm.close()
            shm.unlink()
    finally:
        config_path.unlink(missing_ok=True)


def run_thread_scaling(datasets, output_dir, *, selections, threads=(1, 2, 4, 8), mode="native",
                       max_rows=2048, repetitions=5, workers: int = 1, blocks_per_worker: int = 1):
    require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    valid_modes = {"native", "external-workers", "external-block", "external-columns", "compare"}
    if mode not in valid_modes:
        raise ValueError("mode must be native, external-workers, external-block, external-columns, or compare")
    if blocks_per_worker < 1:
        raise ValueError("blocks_per_worker must be at least 1")
    threads = tuple(dict.fromkeys(threads))
    if 1 not in threads or any(k < 1 for k in threads):
        raise ValueError("threads must be positive and include 1")
    datasets = tuple(datasets)
    Path(output_dir).mkdir(parents=True, exist_ok=True)
    if mode in {"external-block", "external-columns"}:
        configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=1,
                                      native_threads=1, delivery_columns="single" if mode == "external-block" else "joint")
        rows = []
        for k in threads:
            cores = select_physical_cores(k)
            for config in configs:
                rows.append(_external_case(config, k, cores, blocks_per_worker, mode, Path(output_dir), repetitions))
    elif mode == "compare":
        rows = []
        external_configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                               native_threads=1, delivery_columns="single")
        for k in threads:
            cores = select_physical_cores(k)
            for config in external_configs:
                rows.append(_external_case(config, k, cores, blocks_per_worker, "external-block", Path(output_dir), repetitions))
        native = [sel for sel in selections if thread_parameter(sel) is not None]
        if native:
            for k in threads:
                cores = select_physical_cores(k)
                configs = build_v_case_matrix(native, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                              native_threads=k, delivery_columns="single")
                for config in configs:
                    if str(config["selection"]) in {"39", "40"}:
                        config["params"] = {**config.get("params", {}), "operation": "stream"}
                cases = [(config, {"threads": k, "mode": "native"}) for config in configs]
                rows.extend(_run_cases(cases, output_dir, "thread_scaling", workers=workers, cpu_affinity=cores,
                                       build_dir=NATIVE_BUILD, enrich=_thread_metrics, export=False).to_dict("records"))
    else:
        if mode == "native" and (unsupported := [sel for sel in selections if thread_parameter(sel) is None]):
            raise ValueError(f"selections do not support native threading: {', '.join(unsupported)}")
        rows = []
        for k in threads:
            configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(), repetitions=repetitions,
                                          native_threads=k if mode == "native" else 1,
                                          delivery_columns="separate" if mode == "external-workers" else "single")
            if mode == "native":
                for config in configs:
                    if str(config["selection"]) in {"39", "40"}:
                        config["params"] = {**config.get("params", {}), "operation": "stream"}
            if mode == "external-workers":
                configs = [config for config in configs if "columns" in config["delivery"]]
                if not configs:
                    raise ValueError("external-workers mode requires a multi-column dataset")
                for config in configs:
                    config["execution"] = {**config["execution"], "external_workers": k}
            cases = [(config, {"threads": k, "mode": mode}) for config in configs]
            rows.extend(_run_cases(cases, output_dir, "thread_scaling", workers=workers, cpu_affinity=select_physical_cores(k),
                                   build_dir=NATIVE_BUILD, enrich=_thread_metrics, export=False).to_dict("records"))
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
    parser.add_argument("--threads", type=int, nargs="+", default=(1, 2, 4, 8))
    parser.add_argument("--blocks-per-worker", type=int, default=1)
    parser.add_argument("--mode", choices=("native", "external-workers", "external-block", "external-columns", "compare"), default="native")
    return run_thread_scaling(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
