"""Benchmark point and range queries from query_workloads.json against saved frames."""

import argparse
import json
from pathlib import Path
from time import perf_counter_ns

import numpy as np

from tscb.inputs.typed_input import WIDTH
from tscb.runner import execute

ROOT = Path(__file__).resolve().parents[2]
SELECTIVITIES = ("0.001", "0.01", "0.1")


def benchmark_workload(workload, query, row_bytes):
    """Time query(start, stop), which returns the number of value bytes decoded."""
    points = [(index, index + 1) for index in workload["point_indices"]]
    windows = workload["range_windows"]
    batches = {"point": points, **{key: [(w["start"], w["stop"]) for w in windows.get(key, ())]
                                    for key in SELECTIVITIES}}
    rows = []
    for kind, requests in batches.items():
        if not requests:
            continue
        latencies = []
        actual = target = 0
        for start, stop in requests:
            if not 0 <= start < stop <= workload["row_count"]:
                raise ValueError("query window lies outside the workload")
            started = perf_counter_ns()
            decoded_bytes = query(start, stop)
            latencies.append(perf_counter_ns() - started)
            actual += decoded_bytes
            target += (stop - start) * row_bytes
        p50, p99 = np.percentile(latencies, (50, 99))
        rows.append({"dataset_id": workload["dataset_id"], "representation": workload["representation"],
                     "query_kind": "point" if kind == "point" else "range",
                     "selectivity": None if kind == "point" else float(kind), "n_queries": len(requests),
                     "query_latency_ns_p50": float(p50), "query_latency_ns_p99": float(p99),
                     "actual_decompressed_bytes": actual, "target_query_bytes": target,
                     "decompression_amplification": actual / target})
    return rows


def run_query_benchmark(workloads_path, query_for, *, dataset_id=None, representation=None):
    """Run selected workloads; query_for(workload) supplies (query, row_bytes)."""
    data = json.loads(Path(workloads_path).read_text(encoding="utf-8"))
    rows = []
    matched = False
    for workload in data["workloads"]:
        if ((dataset_id is not None and workload["dataset_id"] != dataset_id)
                or (representation is not None and workload["representation"] != representation)):
            continue
        matched = True
        query, row_bytes = query_for(workload)
        rows.extend(benchmark_workload(workload, query, row_bytes))
    close = getattr(query_for, "close", None)
    if callable(close):
        close()
    if not matched:
        raise ValueError("no matching query workload")
    return rows


def frame_queries(run_dir, *, project_root=ROOT):
    """Open a saved frame for queries on its original row indices.

    NeaTS uses native indexed access. Other codecs decode only the independent
    table blocks intersecting the request, or the whole frame when unsplit.
    Counts refer to decoded value bytes, excluding timestamps and coordinates.
    """
    run_dir = Path(run_dir)
    meta = json.loads((run_dir / "frame.json").read_text(encoding="utf-8"))
    wire = (run_dir / "frame.bin").read_bytes()
    row_width = sum(WIDTH[dtype] for dtype in meta.get("column_dtypes", [meta["dtype"]] * len(meta["columns"])))
    groups = meta.get("groups")
    if groups is not None:
        frames = [(entry.get("row_start", 0), entry["frame"],
                   wire[entry["offset"]:entry["offset"] + entry["length"]]) for entry in groups]
    else:
        frames = [(0, meta, wire)]

    def reader(start, child, payload):
        selection = str(child["selection"])
        if selection in execute.NEATS_SELECTIONS:
            codec = execute.neats.Neats(project_root, selection)
            offset = child.get("inverse_offset")
            arguments = child["rows"], int(offset) if offset is not None else None
            # Preload the native handle once outside the per-query timing loop.
            # Keep payload, codec, and context referenced in the closure so C memory stays live.
            handle_ctx = codec._loaded(payload, *arguments)
            handle, _ = handle_ctx.__enter__()
            closed = False

            def _close_neats(ctx=handle_ctx):
                nonlocal closed
                if not closed:
                    closed = True
                    ctx.__exit__(None, None, None)

            closers.append(_close_neats)

            def decode(left, right, _keep=(codec, handle_ctx, payload)):
                if right - left == 1 or selection == "15":
                    result, _ = codec._points(handle, *arguments, list(range(left, right)))
                else:
                    result = codec._read(handle, *arguments, "range query", right - left,
                                         codec._range, left, right, execute.neats.BACKENDS["simd"])
                return len(result.data)
        elif selection == "85":
            import ctypes as C
            codec = execute.word.Codec(project_root, "85")
            raw_buf = C.create_string_buffer(payload, len(payload))
            titchy_reader = C.c_void_p()
            rc = codec._reader_open(raw_buf, len(payload), child["rows"], C.byref(titchy_reader))
            execute.word.require_success(rc, "Titchy indexed reader creation")
            closers.append(lambda r=titchy_reader, fn=codec._reader_close, _keep=raw_buf: fn(r))
            sample_width = int(child.get("bits_per_sample", 64)) // 8

            def decode(left, right, _keep=(codec, raw_buf, titchy_reader)):
                count = right - left
                if count == 1:
                    out = C.c_uint64()
                    rc = codec._reader_sample(titchy_reader, left, C.byref(out))
                    execute.word.require_success(rc, "Titchy sample query")
                else:
                    out = (C.c_uint64 * count)()
                    rc = codec._reader_range(titchy_reader, left, count, out)
                    execute.word.require_success(rc, "Titchy range query")
                return count * sample_width
        else:
            def decode(_left, _right):
                recovered, _, _, _, metrics = execute._decode_frame(project_root, child, payload)
                width = sum(WIDTH[dt] for dt in child.get("column_dtypes", [child["dtype"]] * len(child["columns"])))
                if metrics["rows"] != child["rows"] or len(recovered) != width * child["rows"]:
                    raise ValueError("query requires a row-aligned frame")
                return len(recovered)
        return start, start + child["rows"], decode

    closers = []
    readers = [reader(*frame) for frame in frames]

    def query(start, stop):
        return sum(decode(max(start, left) - left, min(stop, right) - left)
                   for left, right, decode in readers if left < stop and start < right)

    def for_workload(workload):
        if meta["rows"] != workload["row_count"]:
            raise ValueError("frame and workload row counts differ")
        return query, row_width

    def close():
        while closers:
            closers.pop()()

    for_workload.close = close
    return for_workload


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workloads", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--dataset-id", required=True)
    parser.add_argument("--representation", choices=("v", "tv"), required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    rows = run_query_benchmark(args.workloads, frame_queries(args.run_dir),
                               dataset_id=args.dataset_id, representation=args.representation)
    report = json.dumps(rows, indent=2)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
    else:
        print(report)
    return rows


if __name__ == "__main__":
    main()
