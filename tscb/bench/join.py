from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path


_BENCH_SKIP = {"wave_index.csv"}
_FEATURE_NAMES = {
    "univariate": ("univariate.csv.gz", "univariate.csv", "all_univariate.csv.gz", "all_univariate.csv"),
    "multivariate": ("multivariate.csv.gz", "multivariate.csv", "all_multivariate.csv.gz", "all_multivariate.csv"),
    "spatial": ("spatial.csv.gz", "spatial.csv", "all_spatial.csv.gz", "all_spatial.csv"),
    "temporal_tensor": ("temporal_tensor.csv.gz", "temporal_tensor.csv", "all_temporal_tensor.csv.gz", "all_temporal_tensor.csv"),
}


def _files(path, *, bench=False):
    path = Path(path)
    if path.is_file():
        if bench and not str(path).endswith((".csv", ".csv.gz")):
            return []
        return [path]
    if not path.is_dir():
        return []
    candidates = []
    roots = [path / "results", path] if bench else [path]
    for root in roots:
        if not root.is_dir():
            continue
        candidates = sorted(p for p in root.iterdir() if p.is_file() and p.name.endswith((".csv", ".csv.gz"))
                           and p.name not in _BENCH_SKIP and not p.name.endswith(".join_summary.json"))
        if candidates:
            return candidates
    return []


def _open_csv(path):
    return gzip.open(path, "rt", newline="", encoding="utf-8") if str(path).endswith(".gz") else path.open(newline="", encoding="utf-8")


def _feature_tables(path):
    path = Path(path)
    if path.is_file():
        return {"univariate": path}
    result = {}
    for table, names in _FEATURE_NAMES.items():
        for name in names:
            candidate = path / name
            if candidate.is_file():
                result[table] = candidate
                break
    return result


def _write_row(handle, fieldnames, row):
    csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore").writerow(row)


def join_bench_with_features(bench_path: Path, features_path: Path, output_path: Path, *, feature_prefix: str = "") -> dict:
    bench_files = _files(bench_path, bench=True)
    if not bench_files:
        raise ValueError(f"no benchmark CSV files found under {bench_path}")
    feature_tables = _feature_tables(features_path)
    if not feature_tables:
        raise ValueError(f"no feature tables found under {features_path}")

    needed = set()
    bench_columns = []
    bench_col_set = set()
    for path in bench_files:
        with _open_csv(path) as handle:
            reader = csv.DictReader(handle)
            for col in reader.fieldnames or ():
                if col not in bench_col_set:
                    bench_col_set.add(col); bench_columns.append(col)
            for row in reader:
                dataset_id = row.get("dataset_id")
                if dataset_id:
                    needed.add(dataset_id)

    indexes = {"univariate": {}, "multivariate": {}, "spatial": {}, "temporal_tensor": {}}
    uni_counts = {}
    uni_single = {}
    added_columns = []
    added_set = set()
    for table in ("univariate", "multivariate", "spatial", "temporal_tensor"):
        path = feature_tables.get(table)
        if path is None:
            continue
        with _open_csv(path) as handle:
            reader = csv.DictReader(handle)
            source_fields = reader.fieldnames or []
            for col in source_fields:
                if col in {"dataset_id", "column"}:
                    continue
                out_col = f"{feature_prefix}{col}" if feature_prefix else col
                if out_col not in bench_col_set and out_col not in added_set:
                    added_set.add(out_col); added_columns.append(out_col)
            for row in reader:
                dataset_id = row.get("dataset_id")
                if not dataset_id or dataset_id not in needed:
                    continue
                if table == "univariate":
                    key = (dataset_id, row.get("column", ""))
                    indexes[table][key] = row
                    uni_counts[dataset_id] = uni_counts.get(dataset_id, 0) + 1
                    uni_single[dataset_id] = row
                else:
                    indexes[table][dataset_id] = row
    for dataset_id, count in list(uni_counts.items()):
        if count != 1:
            uni_single.pop(dataset_id, None)

    single_file_output = len(bench_files) == 1 and str(output_path).endswith((".csv", ".csv.gz"))
    output_path = Path(output_path)
    if single_file_output:
        destinations = [output_path]
        summary_path = output_path.with_name(output_path.name + ".join_summary.json")
    else:
        output_path.mkdir(parents=True, exist_ok=True)
        destinations = [output_path / path.name for path in bench_files]
        summary_path = output_path / "join_summary.json"

    counters = {"total_rows": 0, "matched_univariate_rows": 0, "matched_multivariate_rows": 0,
                "matched_spatial_rows": 0, "matched_temporal_tensor_rows": 0, "matched_any_rows": 0}
    unmatched = set()
    for source, destination in zip(bench_files, destinations):
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(destination.name + ".tmp")
        opener = gzip.open if str(destination).endswith(".gz") else open
        with _open_csv(source) as inp, opener(temporary, "wt", newline="", encoding="utf-8") as out:
            reader = csv.DictReader(inp)
            file_columns = list(reader.fieldnames or [])
            fieldnames = file_columns + [col for col in added_columns if col not in file_columns]
            writer = csv.DictWriter(out, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in reader:
                counters["total_rows"] += 1
                dataset_id = row.get("dataset_id", "")
                column = row.get("column", "")
                matches = {}
                uni = indexes["univariate"].get((dataset_id, column))
                if uni is None:
                    uni = uni_single.get(dataset_id)
                if uni is not None:
                    matches["univariate"] = uni
                for table in ("multivariate", "spatial", "temporal_tensor"):
                    match = indexes[table].get(dataset_id)
                    if match is not None:
                        matches[table] = match
                if matches:
                    counters["matched_any_rows"] += 1
                else:
                    if dataset_id:
                        unmatched.add(dataset_id)
                for table, match in matches.items():
                    counters[f"matched_{table}_rows"] += 1
                    for key, value in match.items():
                        out_key = f"{feature_prefix}{key}" if feature_prefix else key
                        if out_key in added_set and out_key not in row:
                            row[out_key] = value
                writer.writerow(row)
        temporary.replace(destination)

    total = counters["total_rows"]
    summary = {"status": "passed", "bench_path": str(bench_path), "features_path": str(features_path),
               "bench_files": [str(path) for path in bench_files],
               "feature_tables": {key: str(value) for key, value in feature_tables.items()}, **counters,
               "match_rate": counters["matched_any_rows"] / total if total else 0.0,
               "added_feature_columns_count": len(added_columns),
               "unmatched_dataset_ids_sample": sorted(unmatched)[:20],
               "outputs": [str(path) for path in destinations]}
    temporary = summary_path.with_name(summary_path.name + ".tmp")
    temporary.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(summary_path)
    return summary
