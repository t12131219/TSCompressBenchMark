"""Measure native thread or independent column-worker scaling on physical cores."""

from pathlib import Path

from tscb.runner.parallel import thread_parameter

from analysis import pipeline
from analysis.instrumentation import select_physical_cores
from ._special_tracks import (NATIVE_BUILD, case_identity, export_track, metric_index,
                              ratio, require_serial_timing, track_parser)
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
        # The group timer includes dispatch and all repetitions for each column.
        performance = record["performance"]
        wall_ns = performance["table_group_execution_wall_ns"]
        samples = [sample.get("cpu_ns") for stage in performance["stages"]
                   if stage["name"] == "codec_encode" for sample in stage["samples"]]
        cpu_ns = sum(samples) if samples and all(sample is not None for sample in samples) else None
        dec_wall_ns = dec_cpu_ns = None
    return {"cpu_budget": execution["cpu_budget"], "external_workers_observed": execution.get("external_workers_observed"),
            "wall_ns": wall_ns, "cpu_ns": cpu_ns,
            "decode_wall_ns": dec_wall_ns, "decode_cpu_ns": dec_cpu_ns}


def run_thread_scaling(datasets, output_dir, *, selections, threads=(1, 2, 4, 8), mode="native",
                       max_rows=2048, repetitions=5, workers: int = 1):
    """Compare encoding wall times against the same case at one thread or worker."""
    require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    if mode not in {"native", "external-workers"}:
        raise ValueError("mode must be native or external-workers")
    if mode == "native" and (unsupported := [sel for sel in selections if thread_parameter(sel) is None]):
        raise ValueError(f"selections do not support native threading: {', '.join(unsupported)}")
    threads = tuple(dict.fromkeys(threads))
    if 1 not in threads or any(k < 1 for k in threads):
        raise ValueError("threads must be positive and include 1")
    affinities = {k: select_physical_cores(k) for k in threads}
    datasets = tuple(datasets)
    stem = "thread_scaling"
    rows = []
    for k, cores in affinities.items():
        configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(),
                                      repetitions=repetitions, native_threads=k if mode == "native" else 1,
                                      delivery_columns="separate" if mode == "external-workers" else "single")
        if mode == "native":
            for config in configs:
                # Default 64 KiB block mode prevents Zstd/XZ multithreading; use stream mode.
                if str(config["selection"]) in {"39", "40"}:
                    config["params"] = {**config.get("params", {}), "operation": "stream"}
        if mode == "external-workers":
            configs = [config for config in configs if "columns" in config["delivery"]]
            if not configs:
                raise ValueError("external-workers mode requires a multi-column dataset")
            for config in configs:
                config["execution"] = {**config["execution"], "external_workers": k}
        cases = [(config, {"threads": k, "mode": mode}) for config in configs]
        rows.extend(_run_cases(cases, output_dir, stem, workers=workers, cpu_affinity=cores,
                               build_dir=NATIVE_BUILD, enrich=_thread_metrics, export=False).to_dict("records"))
    index = metric_index(rows, "threads")
    for row in rows:
        single = index.get((*case_identity(row), 1), {})
        speedup = ratio(single.get("wall_ns"), row.get("wall_ns")) if row["status"] == "passed" else None
        dec_speedup = ratio(single.get("decode_wall_ns"), row.get("decode_wall_ns")) if row["status"] == "passed" else None
        row.update(speedup_vs_t1=speedup, parallel_efficiency=ratio(speedup, row["threads"]),
                   decode_speedup_vs_t1=dec_speedup)
    return export_track(rows, output_dir, stem)


def main(argv=None):
    parser = track_parser(__doc__)
    parser.add_argument("--threads", type=int, nargs="+", default=(1, 2, 4, 8))
    parser.add_argument("--mode", choices=("native", "external-workers"), default="native")
    return run_thread_scaling(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
