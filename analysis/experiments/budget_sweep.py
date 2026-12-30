"""Run the native lossy budget and tolerance sweeps."""
from __future__ import annotations

import argparse
import dataclasses
import gzip
import json
import shutil
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from analysis import pipeline
from tscb.inputs.published_dataset import resolve_published
from tscb.bench.discover import discover
from tscb.bench.planner import check_compatibility, load_limits

from .run_corpus import _run_cases

DEFAULT_BUDGET_SPECS = {
    **{s: {"sweep_param": "keep_fraction", "values": (0.02, 0.05, 0.125, 0.25, 0.5)} for s in ("52", "54", "55", "58", "59")},
    "53": {"sweep_param": "fraction", "values": (0.02, 0.05, 0.125, 0.25, 0.5)},
    **{s: {"sweep_param": "rel_epsilon", "param_key": "epsilon", "values": (1e-4, 1e-3, 5e-3, 1e-2, 5e-2), "scale_by_range": True} for s in ("56", "57")},
    "61": {"sweep_param": "segments", "values": None},
    **{s: {"sweep_param": "beta", "values": (0.01, 0.1, 1.0, 10.0, 100.0), "cap": 8192} for s in ("66", "67", "68", "69", "70", "71")},
    "72": {"sweep_param": "changepoints", "values": (2, 4, 8, 16, 32), "cap": 8192},
    **{s: {"sweep_param": "budget", "values": (4, 8, 16, 32, 64), "cap": 8192} for s in ("73", "74", "75", "76", "77", "78")},
    **{s: {"sweep_param": "tol", "values": (0.01, 0.05, 0.1, 0.25, 0.5), "cap": 4096} for s in ("41", "42", "43")},
    **{s: {"sweep_param": "threshold", "values": (0.001, 0.005, 0.01, 0.05, 0.1), "cap": 65536} for s in ("44", "45", "46", "47")},
    **{s: {"sweep_param": "fraction", "values": (0.05, 0.1, 0.25, 0.5, 0.8), "cap": 65536} for s in ("48", "49", "50")},
    "51": {"sweep_param": "swab_error", "values": (0.01, 0.05, 0.2, 0.5, 1.0), "cap": 65536},
    "90": {"sweep_param": "prec", "values": {"float64": (16, 24, 32, 48, 0), "float32": (8, 12, 16, 24, 0)}},
}


def _value_range(item, max_rows: int, dataset=None) -> float | None:
    path = Path(item.path)
    try:
        if dataset is not None:
            sliced = np.asarray(pipeline._values(dataset, dataset.columns, (0, max_rows)), dtype=np.float64)
        elif path.suffix.lower() == ".npy":
            arr = np.load(path, mmap_mode="r", allow_pickle=False, max_header_size=65536)
            if arr.dtype.names:
                return None
            sliced = np.asarray(arr[:max_rows], dtype=np.float64)
        else:
            delim = "," if path.suffix.lower() == ".csv" else None
            try:
                sliced = np.asarray(np.loadtxt(path, delimiter=delim, max_rows=max_rows), dtype=np.float64)
            except ValueError:
                sliced = np.asarray(np.genfromtxt(path, delimiter=delim, max_rows=max_rows), dtype=np.float64)
    except (OSError, ValueError, TypeError):
        return None
    finite = sliced[np.isfinite(sliced)]
    if finite.size == 0:
        return None
    span = float(np.max(finite) - np.min(finite))
    return span if span > 0.0 and np.isfinite(span) else None


def _values(item, selection, case_max_rows, dataset=None):
    spec = DEFAULT_BUDGET_SPECS[selection]
    n = min(item.row_count, case_max_rows)
    if selection == "61":
        values = sorted({max(1, n // d) for d in (64, 32, 16, 8, 4)})
        return [(s, {"block_rows": n}, {}) for s in values if 1 <= s < n]
    if selection == "90":
        return [(v, {}, {}) for v in spec["values"].get(item.dtype, ())]
    if spec.get("scale_by_range"):
        span = _value_range(item, n, dataset)
        if span is None:
            return []
        key = spec["param_key"]
        return [(rel, {key: rel * span}, {"sweep_abs_epsilon": rel * span}) for rel in spec["values"]]
    values = spec["values"]
    if selection == "72":
        limit = max(0, n - 3)
        values = tuple(v for v in values if v <= limit)
    elif selection in {"73", "74", "75", "76", "77", "78"}:
        values = tuple(v for v in values if v <= n and v >= (2 if selection in {"76", "77"} else 1))
    return [(v, {}, {}) for v in values]


def _window_shape(row):
    if row["status"] != "passed":
        return {}
    record = pipeline._read_json(Path(row["run_dir"]) / "records.json")
    rows, columns = record["shape"]
    return {"window_rows": rows, "window_columns": columns}


def run_budget_sweep(inputs, output_dir, *, selections=None, max_rows=65536, window_rows=None,
                     workers=1, resume=True, only_v=True) -> dict:
    if max_rows < 1 or workers < 1:
        raise ValueError("max_rows and workers must be positive")
    if window_rows is not None and window_rows < 1:
        raise ValueError("window_rows must be positive")
    selections = tuple(str(x) for x in (selections or DEFAULT_BUDGET_SPECS))
    unknown = [s for s in selections if s not in DEFAULT_BUDGET_SPECS]
    if unknown:
        raise ValueError(f"unknown selection: {unknown[0]}")
    items = discover(inputs)
    limits = load_limits()
    cases, skipped = [], 0
    for item in items:
        dataset_path = item.dataset_path or item.path
        dataset = resolve_published(dataset_path, manifest=item.manifest) if item.manifest else None
        columns = list(dataset.columns if dataset else item.columns_list)
        for selection in selections:
            spec = DEFAULT_BUDGET_SPECS[selection]
            cap = spec.get("cap", max_rows)
            if window_rows is None:
                case_max_rows = min(max_rows, item.row_count, cap)
            else:
                codec_limit = limits.get("rules", {}).get(selection, {}).get("max_rows")
                if ((codec_limit is not None and codec_limit < window_rows)
                        or ("cap" in spec and cap < window_rows)):
                    skipped += 1
                    continue
                case_max_rows = min(window_rows, item.row_count)
            if case_max_rows < 1:
                skipped += 1
                continue
            clamped = dataclasses.replace(item, row_count=case_max_rows)
            compatible, _, override = check_compatibility(clamped, selection, only_v=only_v, limits=limits)
            if not compatible:
                skipped += 1
                continue
            sweep_entries = _values(item, selection, case_max_rows, dataset)
            if not sweep_entries:
                skipped += 1
                continue
            for value, extra, extra_labels in sweep_entries:
                param_key = spec.get("param_key", spec["sweep_param"])
                params = {**override, **extra}
                if param_key not in params:
                    params[param_key] = value
                input_spec = {"max_rows": case_max_rows}
                if dataset is None:
                    source = {"path": str(item.path), "format": item.path.suffix.lower().lstrip(".")}
                    if columns:
                        source["columns"] = columns[:item.columns]
                    input_spec["source"] = source
                config = {"selection": selection, "input": input_spec,
                          "repetitions": 1, "execution": {"native_threads": 1, "warmup": 0},
                          "delivery": {"time_mode": "tv" if (not only_v and item.layout in {"tv", "structured_tv"}) else "only-v"},
                          "params": params}
                labels = {"dataset_id": item.dataset_id or item.path.stem, "path": str(item.path),
                          "dataset_path": str(dataset_path), "dtype": item.dtype, "layout": item.layout,
                          "window_start": 0, "window_rows": case_max_rows, "window_columns": item.columns,
                          "sweep_param": spec["sweep_param"], "sweep_value": value, **extra_labels}
                if dataset is not None:
                    labels.update(manifest=str(item.manifest), columns=columns)
                cases.append((config, labels))
    output_dir = Path(output_dir); output_dir.mkdir(parents=True, exist_ok=True)
    work = output_dir / "_work" if resume else Path(tempfile.mkdtemp(prefix="budget-sweep-"))
    try:
        rows = _run_cases(cases, work, "budget_sweep", resume=resume, workers=workers, skip_features=True,
                          cleanup_binaries=True, export=True, csv_only=True, enrich=_window_shape)
        csv_path = output_dir / "budget_sweep.csv.gz"
        tmp_csv = csv_path.with_suffix(csv_path.suffix + ".tmp")
        source_csv = work / "budget_sweep.csv"
        if source_csv.exists():
            with source_csv.open("rb") as src, gzip.open(tmp_csv, "wb") as dst:
                shutil.copyfileobj(src, dst)
        else:
            with gzip.open(tmp_csv, "wt", encoding="utf-8", newline="") as dst:
                rows.to_csv(dst, index=False)
        tmp_csv.replace(csv_path)
        statuses = rows.get("status", pd.Series(dtype=str))
        passed = int(statuses.isin(["passed", "ok"]).sum())
        failed = int((statuses == "failed").sum())
        summary = {"total_items": len(items), "total_cases": len(cases), "passed": passed, "failed": failed,
                   "skipped": skipped, "selections": list(selections), "csv_path": str(csv_path)}
        tmp_json = output_dir / "budget_sweep_summary.json.tmp"
        tmp_json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        tmp_json.replace(output_dir / "budget_sweep_summary.json")
        return summary
    finally:
        if not resume:
            shutil.rmtree(work, ignore_errors=True)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", "--manifest", dest="inputs", required=True, nargs="+", type=Path)
    parser.add_argument("--selections", nargs="+", default=None)
    parser.add_argument("--max-rows", type=int, default=65536)
    parser.add_argument("--window-rows", type=int)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--no-resume", action="store_true")
    parser.add_argument("--allow-tv", action="store_true")
    args = parser.parse_args(argv)
    run_budget_sweep(args.inputs, args.output_dir, selections=args.selections, max_rows=args.max_rows,
                     window_rows=args.window_rows, workers=args.workers, resume=not args.no_resume, only_v=not args.allow_tv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
