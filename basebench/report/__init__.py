from __future__ import annotations

import csv
import json
from pathlib import Path


COLUMNS = ("case", "status", "selection", "version", "codec", "dtype", "rows", "columns", "native_threads", "backend",
           "input_bytes", "payload_bytes", "complete_delivery_bytes", "compression_ratio_complete_delivery",
           "encode_ns_median", "decode_ns_median", "encode_bytes_per_second", "decode_bytes_per_second",
           "window_to_first_frame_ns", "encode_window_ns_median", "decode_frame_ns_median",
           "frame_delivery_ns", "window_to_validated_delivery_ns",
           "recovery_exact", "max_abs_error", "reason")


STAGE_FIELDS = ("name", "scope", "direction", "measurement", "calls", "wall_ns", "cpu_ns",
                "input_bytes", "output_bytes", "copied_bytes", "allocated_bytes", "temporary_peak_bytes",
                "in_place", "native_threads", "backend", "source_format", "output_layout", "reused_by", "includes", "filled_value_bytes")
STAGE_COLUMNS = ("case", "status", "selection", "version", "codec", *STAGE_FIELDS, "reason")


def stage_rows(case, result, *, samples=False):
    identity = {key: result.get(key) for key in ("status", "selection", "version", "codec", "reason")}
    identity["case"] = case
    stages = result.get("performance", {}).get("stages", ())
    if not stages:
        yield identity
    for stage in stages:
        row = {key: stage.get(key) for key in STAGE_FIELDS}
        row["includes"] = ";".join(stage.get("includes", ()))
        if not samples:
            yield {**identity, **row}
            continue
        observations = stage.get("samples")
        if not observations:
            yield {**identity, **row}
            continue
        tags = {key: row[key] for key in ("name", "scope", "direction", "in_place", "native_threads", "backend",
                                         "source_format", "output_layout", "reused_by", "includes")}
        tags["backend_lanes"] = stage.get("backend_lanes")
        for sample in observations:
            fields = {key: sample[key] for key in (*STAGE_FIELDS, "repetition", "backend_lanes") if key in sample}
            yield {**identity, **tags, "measurement": "sample", **fields}


def write(run: Path, output: Path, *, stages=False, samples=False):
    read = lambda path: json.loads(path.read_text(encoding="utf-8"))
    record = read(run / "records.json")
    cases = record.get("cases", [{"name": run.name, "record": "records.json"}])
    with output.open("x", encoding="utf-8", newline="") as handle:
        columns = (*STAGE_COLUMNS[:-1], "repetition", "backend_lanes", "reason") if samples else STAGE_COLUMNS if stages else COLUMNS
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        rows = 0
        for case in cases:
            result = read(run / case["record"]) if "record" in case else case
            if stages or samples:
                for row in stage_rows(case["name"], result, samples=samples):
                    writer.writerow(row)
                    rows += 1
                continue
            performance = result.get("performance", {})
            row = {key: result.get(key, performance.get(key)) for key in COLUMNS}
            shape = result.get("shape", (None, None))
            execution = result.get("execution", {})
            writer.writerow(dict(row, case=case["name"], rows=shape[0], columns=shape[1],
                                 native_threads=execution.get("native_threads"), backend=execution.get("backend")))
            rows += 1
    return {"status": record["status"], "rows": rows, "report": str(output.resolve())}
