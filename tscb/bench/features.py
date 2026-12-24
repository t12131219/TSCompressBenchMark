from __future__ import annotations

import csv
import gzip
import json
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from analysis.features._io import csv_row
from analysis.features.catalog import TABLE_COLUMNS
from analysis.features.extractor import extract_from_file
from tscb.inputs.published_dataset import resolve_published

from .discover import discover
from .planner import physical_core_count


def _extract_item(task):
    item, max_sample_rows = task
    try:
        ratio = None
        if (max_sample_rows is not None and item.layout in {"1d_values", "2d_values", "structured_tv", "v", "tv"}
                and item.row_count > max_sample_rows):
            ratio = max_sample_rows / item.row_count
        if item.manifest:
            published = resolve_published(item.dataset_path or item.path, manifest=item.manifest)
            result = extract_from_file(published.dataset_path, block_sample_ratio=ratio, published=published)
        else:
            result = extract_from_file(item.path, block_sample_ratio=ratio)
        dataset_id = item.dataset_id or item.path.stem
        for table in ("univariate", "multivariate", "spatial", "temporal_tensor"):
            value = result.get(table)
            rows = value if isinstance(value, list) else ([value] if value is not None else [])
            for row in rows:
                if row is not None and not row.get("dataset_id"):
                    row["dataset_id"] = dataset_id
        return result
    except (OSError, ValueError, RuntimeError) as exc:
        return {"error": str(exc), "path": str(item.path), "dataset_id": item.dataset_id or item.path.stem}


def _write_table(path: Path, rows, table: str, fmt: str):
    fields = list(TABLE_COLUMNS[table])
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    temporary = path.with_name(path.name + ".tmp")
    opener = gzip.open if fmt == "csv.gz" else open
    with opener(temporary, "wt", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(csv_row(row))
    temporary.replace(path)


def extract_features_batch(
    inputs,
    output: Path,
    *,
    workers: int | None = None,
    max_sample_rows: int | None = None,
    only_v: bool = False,
    size_tiers: list[str] | None = None,
    view: str | None = None,
    max_files: int | None = None,
    fmt: str = "csv.gz",
    dry_run: bool = False,
) -> dict:
    if fmt not in {"csv.gz", "csv"}:
        raise ValueError("fmt must be csv.gz or csv")
    if max_sample_rows is not None and max_sample_rows < 1024:
        raise ValueError("max_sample_rows must be at least 1024")
    items = discover(inputs)
    if only_v:
        items = [item for item in items if item.layout not in {"structured_tv", "tv"}]
    if size_tiers is not None:
        items = [item for item in items if item.size_tier in size_tiers]
    if view is not None:
        items = [item for item in items if (item.metadata or {}).get("view") == view]
    if max_files is not None:
        items = items[:max_files]
    resolved_workers = workers if workers is not None else min(physical_core_count(allow_ht=False), max(1, len(items)))
    if resolved_workers < 1:
        raise ValueError("workers must be at least 1")
    if dry_run:
        return {"status": "dry_run", "files": len(items), "layouts": dict(Counter(i.layout for i in items)),
                "workers": resolved_workers, "format": fmt, "output": str(output)}
    if not items:
        raise ValueError("no supported .csv, .txt, or .npy files found")

    started = time.time()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    tasks = [(item, max_sample_rows) for item in items]
    if resolved_workers == 1:
        results = [_extract_item(task) for task in tasks]
    else:
        with ProcessPoolExecutor(max_workers=resolved_workers) as executor:
            results = list(executor.map(_extract_item, tasks))
    rows = {table: [] for table in TABLE_COLUMNS}
    failures = []
    for result, item in zip(results, items):
        if "error" in result:
            failures.append(result)
            continue
        for table in rows:
            value = result.get(table)
            if isinstance(value, list):
                rows[table].extend(row for row in value if row is not None)
            elif value is not None:
                rows[table].append(value)
    for table in ("univariate", "multivariate"):
        _write_table(output / f"{table}.{fmt}", rows[table], table, fmt)
    for table in ("spatial", "temporal_tensor"):
        if rows[table]:
            _write_table(output / f"{table}.{fmt}", rows[table], table, fmt)
    if failures:
        temporary = output / "failed_files.json.tmp"
        temporary.write_text(json.dumps(failures, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        temporary.replace(output / "failed_files.json")
    succeeded = len(items) - len(failures)
    status = "passed" if not failures else ("partial" if succeeded else "failed")
    manifest = {
        "status": status, "format": fmt, "files_discovered": len(items), "files_succeeded": succeeded,
        "files_failed": len(failures), "workers": resolved_workers, "max_sample_rows": max_sample_rows,
        "table_rows": {table: len(rows[table]) for table in rows},
        "outputs": [f"{table}.{fmt}" for table in ("univariate", "multivariate") if rows[table] or table in {"univariate", "multivariate"}]
                    + [f"{table}.{fmt}" for table in ("spatial", "temporal_tensor") if rows[table]]
                    + (["failed_files.json"] if failures else []),
        "duration_seconds": time.time() - started,
    }
    temporary = output / "feature_manifest.json.tmp"
    temporary.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(output / "feature_manifest.json")
    return manifest
