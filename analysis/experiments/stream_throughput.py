"""Measure aggregate throughput from persistent independent streams."""

from __future__ import annotations

import json
import multiprocessing as mp
import os
import shutil
import tempfile
import time
from pathlib import Path

from tscb.runner import execute
from tscb.inputs.typed_input import WIDTH

from analysis import pipeline
from analysis.instrumentation import select_physical_cores
from ._special_tracks import export_track
from .run_corpus import build_v_case_matrix


def _stream_worker(conn, start_barrier, end_barrier, root, configs, core, warmup_rounds):
    try:
        try:
            os.sched_setaffinity(0, {core})
        except (AttributeError, OSError):
            pass
        streams = []
        for config in configs:
            if str(config["selection"]) in {"39", "40"}:
                config = {**config, "params": {**config.get("params", {}), "operation": "stream"}}
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as handle:
                json.dump(config, handle)
                path = Path(handle.name)
            try:
                doc, prepared, _ = execute.prepare(path, project_root=root)
            finally:
                path.unlink(missing_ok=True)
            child_doc = dict(doc)
            child_doc["repetitions"] = 1
            child_doc["execution"] = {**doc.get("execution", {}), "warmup": 0, "min_encode_ms": 0, "min_decode_ms": 0}
            temp = Path(tempfile.mkdtemp(prefix="tscb-stream-"))
            temp.rmdir()
            try:
                rec = execute._run_prepared(Path(root), child_doc, prepared, output=temp)
                meta, wire = execute.read_saved_frame(temp)
            finally:
                shutil.rmtree(temp, ignore_errors=True)
            streams.append((child_doc, prepared, meta, wire, rec))
        for _ in range(warmup_rounds):
            for child_doc, prepared, meta, wire, rec in streams:
                execute._run_prepared(Path(root), child_doc, prepared, encode_only=True)
                execute._decode_frame(Path(root), dict(meta), wire)
        conn.send(("ready", sum(x[4]["input_bytes"] for x in streams),
                         sum(x[4]["complete_delivery_bytes"] for x in streams)))
        while True:
            command, deadline, min_rounds = conn.recv()
            if command == "stop":
                return
            start_barrier.wait()
            rounds = 0
            total = 0
            started = time.perf_counter_ns()
            while rounds < min_rounds or time.perf_counter() < deadline:
                if command == "encode":
                    for child_doc, prepared, meta, wire, rec in streams:
                        result = execute._run_prepared(Path(root), child_doc, prepared, encode_only=True)
                        total += rec["input_bytes"]
                else:
                    for child_doc, prepared, meta, wire, rec in streams:
                        execute._decode_frame(Path(root), dict(meta), wire)
                        total += rec["input_bytes"]
                rounds += 1
            elapsed = time.perf_counter_ns() - started
            end_barrier.wait()
            conn.send((command, total, rounds, elapsed))
    except BaseException as exc:
        try:
            conn.send(("error", repr(exc)))
        except Exception:
            pass
        raise


def _validate(threads, min_seconds, min_rounds, warmup_rounds, workers):
    if workers != 1:
        raise ValueError("stream throughput requires workers == 1")
    if 1 not in threads or any(k < 1 for k in threads):
        raise ValueError("threads must be positive and include 1")
    if min_seconds <= 0:
        raise ValueError("min_seconds must be positive")
    if min_rounds < 1:
        raise ValueError("min_rounds must be at least 1")
    if warmup_rounds < 0:
        raise ValueError("warmup_rounds must be nonnegative")


def run_stream_throughput(datasets, output_dir, *, selections, threads=(1, 2, 4, 8), max_rows=None,
                          min_seconds=2.0, min_rounds=3, warmup_rounds=1, workers=1):
    threads = tuple(dict.fromkeys(int(k) for k in threads))
    _validate(threads, min_seconds, min_rounds, warmup_rounds, workers)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    selections = tuple(dict.fromkeys(map(str, selections)))
    datasets = tuple(datasets)
    rows = []
    ctx = mp.get_context("spawn")
    for selection in selections:
        configs = build_v_case_matrix([selection], datasets, max_rows=max_rows,
                                      error_bounds=(), repetitions=1, native_threads=1, delivery_columns="single")
        previous = {}
        for k in threads:
            cores = select_physical_cores(k)
            assignments = [[] for _ in range(k)]
            if len(configs) >= k:
                for index, config in enumerate(configs):
                    assignments[index % k].append(config)
            else:
                for worker in range(k):
                    assignments[worker] = [configs[worker % len(configs)]]
            start_barrier = ctx.Barrier(k + 1)
            end_barrier = ctx.Barrier(k + 1)
            conns, processes = [], []
            try:
                for worker, core in enumerate(cores):
                    parent, child = ctx.Pipe()
                    proc = ctx.Process(target=_stream_worker,
                                       args=(child, start_barrier, end_barrier, str(pipeline.ROOT), assignments[worker], core, warmup_rounds))
                    proc.start(); child.close()
                    conns.append(parent); processes.append(proc)
                ready = [conn.recv() for conn in conns]
                for item in ready:
                    if item[0] == "error":
                        raise RuntimeError(item[1])
                total_input = sum(item[1] for item in ready)
                total_delivery = sum(item[2] for item in ready)
                metrics = {}
                for command in ("encode", "decode"):
                    deadline = time.perf_counter() + min_seconds
                    for conn in conns:
                        conn.send((command, deadline, min_rounds))
                    start_barrier.wait()
                    t0 = time.perf_counter_ns()
                    end_barrier.wait()
                    t1 = time.perf_counter_ns()
                    results = [conn.recv() for conn in conns]
                    if any(item[0] == "error" for item in results):
                        raise RuntimeError(next(item[1] for item in results if item[0] == "error"))
                    total = sum(item[1] for item in results)
                    rounds = sum(item[2] for item in results)
                    wall_s = (t1 - t0) / 1e9
                    metrics[command] = (total, rounds, wall_s)
                enc_bytes, enc_rounds, wall_s = metrics["encode"]
                dec_bytes, dec_rounds, decode_wall_s = metrics["decode"]
                aggregate_encode = enc_bytes / wall_s / 1e9
                aggregate_decode = dec_bytes / decode_wall_s / 1e9
                row = {"dataset_path": str(configs[0]["input"]["source"].get("path", "")),
                       "selection": selection, "threads": k, "status": "passed",
                       "timing_valid": True, "cpu_budget": k, "external_workers_observed": k,
                       "num_streams": len(configs), "total_input_bytes_per_round": total_input,
                       "aggregate_encode_gbps": aggregate_encode, "aggregate_decode_gbps": aggregate_decode,
                       "per_core_encode_mbps": enc_bytes / k / wall_s / 1e6,
                       "per_core_decode_mbps": dec_bytes / k / decode_wall_s / 1e6,
                       "encode_rounds": enc_rounds, "decode_rounds": dec_rounds,
                       "wall_s": wall_s, "decode_wall_s": decode_wall_s,
                       "compression_ratio_complete_delivery": total_input / total_delivery if total_delivery else None}
                if k == 1:
                    previous[selection] = row
                base = previous.get(selection)
                row["encode_speedup_vs_t1"] = (aggregate_encode / base["aggregate_encode_gbps"] if base else None)
                row["decode_speedup_vs_t1"] = (aggregate_decode / base["aggregate_decode_gbps"] if base else None)
                row["encode_efficiency"] = row["encode_speedup_vs_t1"] / k if row["encode_speedup_vs_t1"] is not None else None
                row["decode_efficiency"] = row["decode_speedup_vs_t1"] / k if row["decode_speedup_vs_t1"] is not None else None
                rows.append(row)
            finally:
                for conn in conns:
                    try: conn.send(("stop", 0, 0))
                    except (BrokenPipeError, EOFError, OSError): pass
                for proc in processes:
                    proc.join(timeout=10)
                    if proc.is_alive(): proc.terminate(); proc.join()
    return export_track(rows, output_dir, "stream_throughput")


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasets", type=Path, nargs="+", required=True)
    parser.add_argument("--selections", nargs="+", required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--threads", type=int, nargs="+", default=(1, 2, 4, 8))
    parser.add_argument("--max-rows", type=int)
    parser.add_argument("--min-seconds", type=float, default=2.0)
    parser.add_argument("--min-rounds", type=int, default=3)
    parser.add_argument("--warmup-rounds", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1)
    return run_stream_throughput(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
