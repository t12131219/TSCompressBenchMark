from __future__ import annotations

from statistics import median


def adapter_stage(name, direction, measurements, *, copied_bytes=None, in_place=None):
    """Summarize a serial adapter operation; samples may specify a peak distinct from total allocations."""
    samples = [{"repetition": index, "calls": 1, "wall_ns": wall, "cpu_ns": cpu,
                "input_bytes": source, "output_bytes": result, "copied_bytes": copied_bytes,
                "allocated_bytes": allocated, "temporary_peak_bytes": peak[0] if peak else allocated}
               for index, (wall, cpu, source, result, allocated, *peak) in enumerate(measurements, 1)]
    field = samples[-1]
    return {"name": name, "scope": "adapter", "direction": direction, "calls": len(samples),
            "wall_ns": int(median(x["wall_ns"] for x in samples)),
            "cpu_ns": int(median(x["cpu_ns"] for x in samples)),
            "input_bytes": field["input_bytes"], "output_bytes": field["output_bytes"],
            "copied_bytes": copied_bytes, "allocated_bytes": field["allocated_bytes"],
            "temporary_peak_bytes": max((x["temporary_peak_bytes"] for x in samples
                                         if x["temporary_peak_bytes"] is not None), default=None),
            "in_place": in_place, "native_threads": 1, "backend": "scalar",
            "measurement": "median_per_call", "samples": samples}


def codec_observations(stage, wall_ns, cpu_ns, calls):
    stage["samples"] = [{"repetition": index, "calls": count, "wall_ns": wall, "cpu_ns": cpu}
                        for index, (wall, cpu, count) in enumerate(zip(wall_ns, cpu_ns, calls, strict=True), 1)]
    stage["calls"] = sum(sample["calls"] for sample in stage["samples"])


def input_preparation_stages(load_ns, input_bytes, stages):
    for stage in stages:
        if stage.get("measurement") == "once_per_window":
            stage["samples"][0]["repetition"] = None
    return [
        {"name": "input_prepare", "scope": "input", "direction": "forward",
         "calls": 1, "wall_ns": load_ns, "cpu_ns": None,
         "input_bytes": None, "output_bytes": input_bytes, "allocated_bytes": None,
         "temporary_peak_bytes": None, "measurement": "wall_time_only",
         "includes": [stage["name"] for stage in stages if stage["scope"] in {"input_transform", "framework_layout"}]},
        *stages,
    ]
