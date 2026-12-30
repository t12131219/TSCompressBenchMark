"""Resource summaries and first-block versus subsequent-block timing."""

from math import log2, prod
from statistics import mean

import numpy as np
from time import perf_counter_ns


def _observations(section):
    return section.get("samples", ()) if isinstance(section, dict) else section or ()


def _query_observations(record):
    performance = record.get("performance", {})
    yield from _observations(performance.get("seek", record.get("seek")))
    for sample in _observations(performance.get("native_queries", record.get("native_queries"))):
        if "wall_ns" in sample:
            yield sample  # Sprintz compressed-domain aggregation
        for key in ("point_access", "range_access"):
            if key in sample:
                yield sample[key]
        for key in ("samples", "bits", "ranges"):
            yield from sample.get(key, ())  # Titchy indexed reads
    for sample in _observations(performance.get("array", record.get("array"))):
        yield from sample.get("read_ranges", ())


def _query_summary(record):
    performance = record.get("performance", {})
    queries = list(_query_observations(record))
    for group in record.get("column_groups", ()):
        queries.extend(_query_observations(group))
    latencies = [sample["wall_ns"] for sample in queries if sample.get("wall_ns") is not None]
    comparable = [(sample["actual_decompressed_bytes"], sample["target_query_bytes"]) for sample in queries
                  if sample.get("actual_decompressed_bytes") is not None and sample.get("target_query_bytes", 0) > 0]
    online = _observations(performance.get("online", record.get("online")))
    append = [duration for sample in online for duration in np.atleast_1d(sample.get("append_ns", ()))
              if duration is not None]
    options = record.get("codec_options", {})
    buffering = [sample["buffering_delay_rows"] for sample in online if sample.get("buffering_delay_rows") is not None]
    if not buffering and options.get("first_output_rows") is not None:
        buffering.append(max(0, options["first_output_rows"] - 1))
    hire = performance.get("hire_layers", record.get("hire_layers", ()))
    array = performance.get("array", record.get("array", {}))
    return {
        "has_native_query": bool(queries or array or record.get("has_native_query")),
        "query_latency_ns_p50": float(np.percentile(latencies, 50)) if latencies else None,
        "query_latency_ns_p99": float(np.percentile(latencies, 99)) if latencies else None,
        "decompression_amplification": (sum(a for a, _ in comparable) / sum(b for _, b in comparable)
                                        if comparable else None),
        "online_append_ns_p50": float(np.percentile(append, 50)) if append else None,
        "online_append_ns_p99": float(np.percentile(append, 99)) if append else None,
        "buffering_delay_rows": max(buffering, default=None),
        "hire_layer_count": len(hire) if hire else None,
        "array_update_count": len(array.get("updates", ())) if array else None,
        "has_native_aggregation": any("messages" in sample for sample in queries),
    }


def summarize_tier4_from_record(record: dict) -> dict:
    """Read run metrics and the largest reported allocation and temporary stage peaks."""
    result = {key: record.get(key) for key in (
        "encode_bytes_per_second", "decode_bytes_per_second", "encode_ns_median", "decode_ns_median",
        "encode_cpu_ns_median", "decode_cpu_ns_median", "compression_ratio_payload",
        "compression_ratio_complete_delivery", "time_mode", "logical_value_bytes",
        "cold_start_encode_ns", "cold_start_decode_ns", "os_peak_rss_bytes", "os_rss_delta_bytes", "c_heap_delta_bytes",
        *(f"{direction}_ns_{stat}" for direction in ("encode", "decode")
          for stat in ("p05", "p50", "p95", "p99", "iqr", "cv")),
        *(f"{scope}_{direction}_bytes_per_second" for scope in ("logical", "e2e")
          for direction in ("encode", "decode")),
    )}
    performance = record.get("performance", {})
    for direction in ("encode", "decode"):
        for key in (f"{direction}_repetitions", f"{direction}_ns_total", f"{direction}_target_met",
                    f"{direction}_stop_reason", f"{direction}_group_repetitions_min",
                    f"{direction}_group_repetitions_max"):
            result[key] = record.get(key, performance.get(key))
    execution = record.get("execution", {})
    for key in ("native_threads", "backend", "cache_regime", "warmup", "llc_bytes", "timing_scope"):
        result[key] = execution.get(key, record.get(key))
    stages = performance.get("stages", ())
    observations = [item for stage in stages for item in (stage, *stage.get("samples", ()))]
    for output_key, stage_key in (("allocated_bytes_peak", "allocated_bytes"),
                                  ("temporary_peak_bytes", "temporary_peak_bytes")):
        result[output_key] = record.get(output_key)
        if result[output_key] is None:
            result[output_key] = max((item[stage_key] for item in observations
                                      if item.get(stage_key) is not None), default=None)
    shape = record.get("shape")
    count = record.get("coded_rows", shape[0]) * prod(shape[1:]) if shape else record.get("n_values")
    payload, cr = record.get("payload_bytes"), record.get("compression_ratio_payload")
    result.update(bits_per_value=8 * payload / count if count and payload is not None else None,
                  log2_cr=log2(cr) if cr and cr > 0 else None, **_query_summary(record))
    perf = performance.get("perf_stat", {})
    result.update({key: perf.get(key) for key in ("ipc", "branch_miss_rate", "llc_miss_per_byte")})
    result["perf_stat_status"] = perf.get("status")
    return result


def measure_cold_vs_steady(fn, blocks):
    """Call fn once per block and measure the first call and mean of subsequent calls."""
    durations = []
    for block in blocks:
        started = perf_counter_ns()
        fn(block)
        durations.append(perf_counter_ns() - started)
    return {"block_count": len(durations), "cold_ns": durations[0] if durations else None,
            "steady_ns_mean": mean(durations[1:]) if len(durations) > 1 else None}
