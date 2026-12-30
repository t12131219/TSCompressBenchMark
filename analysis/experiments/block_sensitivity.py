"""Measure throughput, compression and encoding time at several block sizes."""

import argparse
import json
from pathlib import Path
from statistics import mean

import numpy as np
import pandas as pd

from analysis.instrumentation import parse_affinity_spec, select_physical_core_groups

from .run_corpus import _run_cases, build_v_case_matrix


_BLOCK_PARAMETERS = {"1": "block_values", "5": "block_values", "12": "block_values",
                     "35": "block_bytes", "40": "block_bytes"}
DEFAULT_BLOCK_SIZES = (128, 256, 512, 1024, 2048)


def _timings(row):
    """Summarize encode repetitions; cold_start_ns and steady_state_ns are aliases."""
    fields = dict.fromkeys(("encode_bytes_per_second", "decode_bytes_per_second", "compression_ratio_payload",
                            "first_repetition_ns", "later_repetitions_ns", "cold_start_ns", "steady_state_ns"))
    if row["status"] == "passed":
        record = json.loads((Path(row["run_dir"]) / "records.json").read_text(encoding="utf-8"))
        fields["window_rows"] = record["shape"][0]
        stage = next(stage for stage in record["performance"]["stages"] if stage["name"] == "codec_encode")
        first, *later = (sample["wall_ns"] for sample in stage["samples"])
        fields.update({key: row[key] for key in fields if key in row})
        later_mean = mean(later) if later else None
        fields.update(first_repetition_ns=first, later_repetitions_ns=later_mean,
                      cold_start_ns=first, steady_state_ns=later_mean)
    return fields


def run_block_sensitivity(datasets, output_dir: Path, *, selections=tuple(_BLOCK_PARAMETERS),
                          block_sizes=DEFAULT_BLOCK_SIZES, max_rows=2048, repetitions=3,
                          workers: int = 1, cpu_affinity="core0") -> pd.DataFrame:
    """Sweep block sizes in samples; convert to bytes for LZ4 and Zstd.

    Cold-start and steady-state durations measure the native encoding of the
    entire window on the first repetition and the mean of later repetitions.
    """
    if workers != 1:
        raise ValueError("block sensitivity timing requires one worker")
    selections = tuple(map(str, selections))
    block_sizes = tuple(block_sizes)
    if repetitions < 2:
        raise ValueError("block sensitivity requires at least two repetitions")
    if any(type(size) is not int or size < 1 for size in block_sizes):
        raise ValueError("block sizes must be positive integers")
    if unsupported := set(selections) - _BLOCK_PARAMETERS.keys():
        raise ValueError(f"block size is not configured for selections {', '.join(sorted(unsupported))}")
    if cpu_affinity == "core0":
        cpu_affinity = select_physical_core_groups(1)[0]
    elif isinstance(cpu_affinity, str):
        cpu_affinity = parse_affinity_spec(cpu_affinity)
    cases = []
    for config in build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=()):
        parameter = _BLOCK_PARAMETERS[str(config["selection"])]
        for size in block_sizes:
            dtype = config["input"]["source"]["dtype"]
            size_bytes = size * np.dtype(dtype).itemsize
            params = {parameter: size_bytes if parameter == "block_bytes" else size}
            execution = {**config.get("execution", {}), "warmup": 0}
            cases.append(({**config, "params": params, "repetitions": repetitions, "execution": execution},
                          {"block_size": size, "block_size_bytes": size_bytes}))
    return _run_cases(cases, output_dir, "block_sensitivity", csv_only=True, enrich=_timings, workers=workers,
                      cpu_affinity=cpu_affinity)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--datasets", type=Path, nargs="+", required=True)
    parser.add_argument("--selections", nargs="+", default=list(_BLOCK_PARAMETERS))
    parser.add_argument("--block-sizes", type=int, nargs="+", default=DEFAULT_BLOCK_SIZES)
    parser.add_argument("--max-rows", type=int, default=2048)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--cpu-affinity", default="core0")
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    run_block_sensitivity(args.datasets, args.output_dir, selections=args.selections, block_sizes=args.block_sizes,
                          max_rows=args.max_rows, repetitions=args.repetitions, workers=args.workers,
                          cpu_affinity=args.cpu_affinity)


if __name__ == "__main__":
    main()
