"""Run a corpus matrix and export one row per dataset and codec setting."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import gc
from itertools import islice
import json
from math import gcd
from pathlib import Path
from queue import Queue
import subprocess
from tempfile import mkdtemp
from threading import Lock

import numpy as np
import pandas as pd

from analysis import pipeline
from analysis.features._io import _text_layout, read_columns
from analysis.features.metadata_catalog import _fixture_info, get_dataset_metadata, publication_metadata, series_metadata
from analysis.instrumentation import (format_affinity, parse_affinity_spec,
                                        select_physical_core_groups, select_physical_cores)
from analysis.instrumentation.native_counters import is_instrumented_build

from tscb.inputs import typed_input
from tscb.inputs.assessment import SourceInputReject, source_file_key
from tscb.inputs.published_dataset import resolve_published
from tscb.runner import execute

from ._published_cases import SUITES, manifest_rows, select_rows


HIRE_MIN_EPS = 1.0 / (2 * 32767)

_RELATIVE_GRIDS = {"range": (1e-5, 1e-4, 1e-3, 5e-3, 1e-2, 5e-2),
                   "riqd": (1e-4, 1e-3, 1e-2, 5e-2, 1e-1)}


# Only parameters with an absolute-error interpretation are swept here.
_ERROR_PARAMETERS = {
    **dict.fromkeys(("12", "13", "60", "62", "81", "82", "83", "84"), "epsilon"),
    "63": "gamma", "64": "gamma", "91": "abs_error_bound", "92": "abs_error_bound",
    "87": "epsilons", "93": "tol", "94": "tol",
}


def _value_inputs(path, max_rows, column_limit, *, multivariate=False):
    entry, _ = _fixture_info(path)
    metadata = get_dataset_metadata(str(path))
    columns, _ = read_columns(path, min(max_rows or 64, 64) if metadata else (max_rows or 64))
    fmt = path.suffix.lower()[1:]
    common = {"path": str(path), "format": fmt}
    # Unpublished v2 regression fixtures retain their own manifest schema.
    missing_rule = entry.get("missing_encoding")
    if missing_rule:
        common["missing"] = missing_rule
    if fmt == "npy":
        array = np.load(path, mmap_mode="r", allow_pickle=False, max_header_size=65536)
        if array.ndim in (1, 2) and not array.dtype.names:
            common["columns"] = list(columns)
        if array.dtype.names:
            common["time"] = {"column": array.dtype.names[0], "unit": "unix_ms"}
    else:
        separator, header, decimal, _ = _text_layout(path, entry)
        common.update(header=header, delimiter=" " if separator == r"\s+" else separator,
                      decimal=decimal)
    groups = ([list(columns)] if multivariate and len(columns) > 1 else
              ([column] for column in islice(columns, column_limit)))
    for names in groups:
        column = names[0]
        dtype = metadata.get("dtype", "float64" if metadata.get("value_source") == "real"
                             else columns[column][0].dtype.name)
        source = dict(common, dtype=dtype)
        spec = {"source": source, "max_rows": max_rows}
        if fmt == "npy" and len(names) == 1:
            spec["value_column"] = column
        elif fmt != "npy":
            source["columns"] = names if header else [int(name.removeprefix("value_")) - 1 for name in names]
        yield spec


def _multicolumn_input(spec):
    source = spec["source"]
    if source["format"] == "npy":
        return "value_column" not in spec
    return len(source["columns"]) > 1


def _backend_for(selection, backend):
    if selection in {"9", "10"} and backend == "scalar":
        return "scalar-unfused"
    if selection in {"14", "15"} and backend == "avx2":
        return "simd"
    return backend


def _parameters(selection, bound):
    if bound is None:
        return {}
    if selection == "31":
        return {"mode": "accuracy", "parameter": bound}
    return {_ERROR_PARAMETERS[selection]: [bound] if selection == "87" else bound}


def build_v_case_matrix(selections, datasets, *, max_rows=None, error_bounds=(0.01, 0.05, 0.1),
                        all_columns: bool = False, max_cols_per_file: int | None = None,
                        repetitions=2, native_threads=1, backend="auto", layout_simd="auto",
                        delivery_columns="single"):
    """Build tscb configs for the first numeric value column of each path by default.

    With ``all_columns``, use each numeric value column in source order,
    up to ``max_cols_per_file`` if specified.
    Joint and separate delivery preserve all value columns in one config.

    Sweep the requested absolute error bounds for codecs that expose one.
    An empty bound sequence runs the default settings, as do codecs that
    use a different compression control. ZFP defaults to reversible mode.
    """
    if max_rows is not None and max_rows < 1:
        raise ValueError("max_rows must be positive")
    if max_cols_per_file is not None and max_cols_per_file < 1:
        raise ValueError("max_cols_per_file must be positive")
    if repetitions < 1 or native_threads < 1:
        raise ValueError("repetitions and native_threads must be positive")
    if delivery_columns not in {"single", "joint", "separate"}:
        raise ValueError("delivery_columns must be single, joint or separate")
    registry = pipeline.load_registry_index()
    selections = tuple(dict.fromkeys(map(str, selections)))
    for selection in selections:
        if selection not in registry:
            raise ValueError(f"unknown selection {selection}")
    bounds = tuple(dict.fromkeys(float(bound) for bound in error_bounds))
    if any(not np.isfinite(bound) or bound <= 0 for bound in bounds):
        raise ValueError("error bounds must be positive and finite")
    specs = ((spec, {}) for path in dict.fromkeys(Path(p).resolve() for p in datasets)
             for spec in _value_inputs(path, max_rows, max_cols_per_file if all_columns else 1,
                                       multivariate=delivery_columns != "single"))
    return [config for config, _ in _configurations(specs, selections, bounds, repetitions, native_threads,
                                                    backend, layout_simd, delivery_columns)]


def _configurations(specs, selections, bounds, repetitions, native_threads, backend, layout_simd, delivery_columns,
                    time_mode="only-v"):
    for spec, labels in specs:
        delivery = {"time_mode": time_mode}
        mode = labels.get("delivery_columns", delivery_columns)
        if mode != "single" and (labels.get("manifest") or _multicolumn_input(spec)):
            delivery["columns"] = mode
        dtype_hint = labels.get("dtype") or spec.get("source", {}).get("dtype")
        is_int_dtype = isinstance(dtype_hint, str) and dtype_hint.startswith(("int", "uint"))
        for selection in selections:
            execution = {"native_threads": native_threads}
            if backend != "auto":
                execution["backend"] = _backend_for(selection, backend)
            if layout_simd != "auto":
                execution["layout_simd"] = layout_simd
            sweepable = selection in _ERROR_PARAMETERS or (selection == "31" and not is_int_dtype)
            settings = bounds if bounds and sweepable else (None,)
            for bound in settings:
                yield ({"selection": selection, "input": spec, "delivery": delivery,
                        "params": _parameters(selection, bound), "repetitions": repetitions,
                        "execution": execution}, labels)


def index_datasets(manifest):
    return {(entry["dataset_id"], entry["representation"]): resolve_published(manifest.parent / entry["path"], manifest=manifest)
            for entry in manifest_rows(manifest) if entry.get("path")}

def _published_specs(args):
    if args.dataset:
        records = [(resolve_published(path), None) for path in dict.fromkeys(args.dataset)]
    else:
        records = []
        for manifest in dict.fromkeys(path.resolve() for path in args.manifest):
            for entry in select_rows(manifest_rows(manifest), args.suite):
                if entry.get("path"):
                    records.append((resolve_published(manifest.parent / entry["path"], manifest=manifest), None))
                elif entry.get("method") == "control" and args.suite == "Missing-Suite":
                    root = manifest.parent.parent / entry["parent_root"]
                    records.append((resolve_published(root / entry["parent_relpath"]), entry))
                elif entry.get("status") == "not_applicable" and args.suite in (None, "Missing-Suite"):
                    records.append((None, entry))
    members = {}
    if args.members:
        table = pd.read_csv(args.members, dtype=str)[["split_group", "split"]].drop_duplicates()
        if (table["split_group"].isna().any() or table["split_group"].duplicated().any()
                or not table["split"].isin({"train", "validation", "test"}).all()):
            raise ValueError("members must assign each split_group to one valid split")
        members = dict(zip(table["split_group"], table["split"]))
    for dataset, reference in records:
        entry = reference if reference is not None else dataset.entry
        if args.dataset and not select_rows([entry], args.suite):
            continue
        if ((args.view and entry["view"] != args.view) or
                (args.size_tier and entry["size_tier"] != args.size_tier)):
            continue
        labels = {key: entry.get(key) for key in ("dataset_id", "parent_dataset_id", "split_group", "representation",
                                                 "view", "variant", "method", "origin", "size_tier", "layout", "dtype", "domain", "subdomain", "downstream_task", "temporal_nature",
                                                 "numeric_origin", "target_missing_rate", "missing_pattern", "seed",
                                                 "experiment_window_id", "truth_dataset_id")}
        labels.update(suite=args.suite, source_dataset=entry.get("source_dir"))
        if labels["split_group"] in members:
            labels["split"] = members[labels["split_group"]]
        if dataset is None:
            yield {}, {**labels, "status": "not_applicable", "error": entry["reason"]}
            continue
        labels.update(dataset_path=str(dataset.dataset_path), manifest=str(dataset.manifest_path))
        columns = dataset.columns
        mode = args.delivery_columns
        if len(columns) > 1 and mode == "single" and (entry.get("method") == "drop_missing" or args.suite == "Standard-Full"):
            mode = "separate"
        groups = [columns] if mode != "single" or len(columns) == 1 else (
            (column,) for column in islice(columns, args.max_cols_per_file if args.all_columns else 1))
        for group in groups:
            spec = {"max_rows": args.max_rows}
            if dataset.layout not in {"scientific_field", "3d_temporal_tensor"} and len(columns) > 1 and len(group) == 1:
                spec["value_column"] = group[0]
            if entry["view"] == "natural_continuous":
                spec["missing_policy"] = "reject"
            yield spec, {**labels, "columns": list(group),
                         "delivery_columns": mode if len(group) > 1 else "single"}


def _case_key(config, labels):
    return json.dumps([config, labels], sort_keys=True)


def _cached_rows(runs, build_dir, audit, save_error_sequences, success_status):
    cache = {}
    for saved in sorted(runs.glob("case-*/row.json"), key=lambda path: path.stat().st_mtime_ns):
        item = json.loads(saved.read_text(encoding="utf-8"))
        row = item["row"]
        if (row["status"] in {success_status, "skipped"} and item.get("build_dir") == str(build_dir)
                and all(row.get(key) == value for key, value in audit.items())):
            if row["status"] == success_status and not {"logical_value_bytes", "bound_check_status"} <= row.keys():
                continue
            if (save_error_sequences and row.get("sample_alignment") == "paired" and (row.get("rmse") or 0) > 0
                    and not (Path(row["run_dir"]) / "error_sequence.npy").is_file()):
                continue
            cache[_case_key(item["config"], item["labels"])] = row
    return cache


def _run_cases(cases, output_dir, stem, *, resume=False, csv_only=False, enrich=None, workers: int = 1,
               cpu_affinity=None, build_dir=None, export=True, save_error_sequences=False, success_status="passed",
               skip_features: bool = False, cleanup_binaries: bool = False, pin_workers: bool = False,
               outer_max_procs: int = 1, profile: str | None = None):
    if workers < 1:
        raise ValueError("workers must be positive")
    if pin_workers and cpu_affinity is not None:
        raise ValueError("pin_workers cannot be combined with explicit cpu_affinity")
    output_dir = Path(output_dir).resolve()
    runs = output_dir / f"{stem.removesuffix('_wide')}_runs"
    runs.mkdir(parents=True, exist_ok=True)
    build_dir = pipeline._build_directory(build_dir)
    if pin_workers and workers == 1:
        cpu_affinity = select_physical_core_groups(1, group_size=1)[0]
    audit = pipeline._execution_audit(cpu_affinity, build_dir, workers,
                                      outer_max_procs=outer_max_procs, profile=profile)
    core_pool: Queue[tuple[int, ...]] | None = None
    if pin_workers and workers > 1:
        core_pool = Queue()
        for group in select_physical_core_groups(workers, group_size=1):
            core_pool.put(group)
    cache = _cached_rows(runs, build_dir, audit, save_error_sequences, success_status) if resume else {}
    registry = pipeline.load_registry_index()
    file_digests, features = {}, {}
    digest_lock, feature_lock = Lock(), Lock()
    entries = lru_cache(maxsize=None)(index_datasets)

    def run_one(config, labels, worker_cores=None):
        case_threads = (config.get("execution") or {}).get("native_threads") or 1
        effective_affinity = (
            worker_cores if (worker_cores is not None and case_threads == 1) else cpu_affinity
        )
        source = config["input"].get("source", {})
        path = Path(labels["dataset_path"]) if labels.get("dataset_path") else (
            Path(source["path"]) if "path" in source else None)
        dataset = resolve_published(path, manifest=labels["manifest"]) if labels.get("manifest") else None
        if dataset is not None:
            path = dataset.dataset_path
        selectors = source.get("columns", ())
        column = config["input"].get("value_column", "")
        if dataset is not None:
            column = "" if dataset.layout in {"scientific_field", "3d_temporal_tensor"} else labels["columns"][0]
        elif not column and selectors and isinstance(selectors[0], str):
            column = selectors[0]
        elif selectors and not column and source.get("header") is False:
            column = f"value_{selectors[0] + 1}"
        dataset_id = labels.get("dataset_id", path.stem if path else "")
        metadata = series_metadata(dataset.entry) if dataset is not None else (
            get_dataset_metadata(str(path), column) if path else {})
        if "ablation_feature" in labels:
            metadata.update(value_source="synthetic", is_uniform_time=True)
        selection = str(config["selection"])
        entry = registry[selection]
        params = config.get("params", {})
        bound = (params.get("parameter") if selection == "31" and params.get("mode") == "accuracy"
                 else params.get(_ERROR_PARAMETERS.get(selection)))
        if selection == "87" and bound:
            bound = bound[-1]
        case_dir = Path(mkdtemp(prefix="case-", dir=runs))
        config_path, run_dir = case_dir / "config.json", case_dir / "run"

        row = {"dataset_id": dataset_id, "dataset_path": str(path) if path else None, "column": column,
               "selection": selection, "family": entry["family"]["group"], "error_bound_requested": bound,
               "status": success_status, **{key: metadata[key] for key in ("domain", "subdomain", "downstream_task", "temporal_nature", "has_missing") if key in metadata},
               **labels, **audit, "cpu_affinity": format_affinity(effective_affinity)}
        if "columns" in config.get("delivery", {}):
            row["delivery_columns"] = config["delivery"]["columns"]
        try:
            binding = None
            if path is not None and path.is_absolute() and source.get("format") != "bytes":
                key = source_file_key(path)
                with digest_lock:
                    if key not in file_digests:
                        file_digests[key] = typed_input.file_digest(Path(key[0]))
                    binding = json.dumps((*key, file_digests[key]))
            window_options = {}
            feature_cache = None
            execution_config = config
            if dataset is not None:
                spec = config["input"]
                window_options, limit = pipeline.published_parent_window(
                    dataset, labels["columns"], spec.get("max_rows"), entries)
                execution_config = {**config, "input": {**spec, "max_rows": limit}}
                window = spec.get("skip_rows", 0), spec.get("max_rows")
                missing_rule_key = json.dumps(dataset.missing_rule, sort_keys=True)
                transform = json.dumps({key: spec.get(key) for key in ("impute", "dtype_transform", "time_axis")}, sort_keys=True)
                feature_key = (dataset.representation, dataset_id, tuple(labels["columns"]), window,
                               missing_rule_key, transform, "minimal" if skip_features else "full")

                def feature_cache(compute):
                    with feature_lock:
                        if feature_key not in features:
                            features[feature_key] = compute()
                        return features[feature_key]

                info = publication_metadata(dataset)
                info.pop("bits_per_value")
                row.update({**info, **labels, "window_start": window[0], "window_max_rows": window[1],
                            "parent_missing_rate": dataset.entry.get("input_missing_rate"),
                            **{key: dataset.entry.get(key) for key in ("cast_max_abs_err", "cast_max_rel_err")}})
            config_path.write_text(json.dumps(execution_config, indent=2) + "\n", encoding="utf-8")
            row.update(pipeline.run_and_collect(config_path, run_dir, dataset_id=dataset_id, column=column,
                                                metadata=metadata, cpu_affinity=effective_affinity, build_dir=build_dir,
                                                external_concurrency=workers, save_error_sequences=save_error_sequences,
                                                outer_max_procs=outer_max_procs, profile=profile,
                                                published=dataset, source_digest=binding, window_features=feature_cache,
                                                skip_features=skip_features, labels=labels, **window_options))
            if "error_bound_rel_target" in labels:
                row.update({key: labels[key] for key in ("error_bound_mode", "error_bound_rel_target")})
                epsilon = row["epsilon_used"] if row["epsilon_used"] is not None else bound
                for basis in ("range", "riqd"):
                    scale = labels.get(f"relative_sweep_{basis}")
                    row[f"eps_over_{basis}"] = epsilon / scale if scale and epsilon is not None else None
            elif bound is not None:
                row["error_bound_mode"] = "abs"
            row["exit_code"] = 0
        except subprocess.TimeoutExpired as exc:
            row.update(status="failed", error=f"timeout after {exc.timeout}s", exit_code=124, run_dir=str(run_dir))
        except subprocess.CalledProcessError as exc:
            row.update(status="skipped" if exc.returncode == 3 else "failed",
                       error=(exc.stderr or str(exc)).strip(), exit_code=exc.returncode, run_dir=str(run_dir))
        except (ValueError, RuntimeError, OSError) as exc:
            row.update(status="failed", error=str(exc), run_dir=str(run_dir))
        if enrich is not None:
            row.update(enrich(row))
        row = pipeline._wide_row(row)
        saved = case_dir / "row.json.tmp"
        saved.write_text(json.dumps({"config": config, "labels": labels, "build_dir": str(build_dir), "row": row},
                                    ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                         encoding="utf-8")
        saved.replace(case_dir / "row.json")
        if cleanup_binaries:
            for artifact in ("recovered.bin", "recovered.bin.time.bin", "frame.bin"):
                target = run_dir / artifact
                if target.is_file():
                    try:
                        target.unlink()
                    except OSError:
                        pass
        if (row.get("input_bytes") or 0) >= 8_000_000:
            gc.collect()
        return row

    def execute(config, labels, worker_cores=None):
        if labels.get("status") in {"not_applicable", "skipped", "failed"}:
            return {**labels, "selection": config["selection"], **audit}
        return run_one(config, labels, worker_cores=worker_cores)

    rows = []
    if workers == 1:
        for config, labels in cases:
            key = _case_key(config, labels) if resume else None
            row = cache[key] if key in cache else execute(config, labels)
            rows.append(row)
            if resume and row["status"] != "failed":
                cache[key] = row
    else:
        # One worker owns each group of matching configurations. A failed
        # attempt remains eligible for retry, just as in a sequential run.
        groups = {}
        for i, (config, labels) in enumerate(cases):
            key = _case_key(config, labels) if resume else i
            groups.setdefault(key, []).append((i, config, labels))
            rows.append(None)

        def run_group(item):
            key, group = item
            reusable = cache.get(key)
            results = []
            worker_cores = core_pool.get() if core_pool is not None else None
            try:
                for i, config, labels in group:
                    row = reusable if reusable is not None else execute(config, labels, worker_cores=worker_cores)
                    if resume and row["status"] != "failed":
                        reusable = row
                    results.append((i, row))
            finally:
                if core_pool is not None and worker_cores is not None:
                    core_pool.put(worker_cores)
            return results

        with ThreadPoolExecutor(max_workers=workers) as executor:
            for group in executor.map(run_group, groups.items()):
                for i, row in group:
                    rows[i] = row
    if export:
        pipeline.export_wide_table(rows, output_dir / f"{stem}.csv",
                                   None if csv_only else output_dir / f"{stem}.json")
    return pd.DataFrame(rows)


def _sweep_scales(values):
    """Compute the feature definitions on the valid inputs to the codec."""
    if not len(values):
        return dict.fromkeys(("range", "riqd", "iqr", "std"))
    values = np.asarray(values, dtype=np.longdouble)
    q1, q3 = np.quantile(values, [.25, .75])
    iqr = q3 - q1
    std = values.std(ddof=1) if len(values) > 1 else 0
    mean = abs(values.mean())
    riqd = iqr / (mean + 1e-12) if mean > 1e-12 else iqr / std if std else None
    return {name: float(value) if value is not None else None for name, value in
            (("range", np.ptp(values)), ("riqd", riqd), ("iqr", iqr), ("std", std))}


def _relative_cases(cases, bounds, basis):
    from tscb.bench.planner import _hire_block

    entries = lru_cache(maxsize=4)(index_datasets)

    @lru_cache(maxsize=16)
    def scales_for(key):
        config, dataset_path, manifest, columns = json.loads(key)
        published = resolve_published(Path(dataset_path), manifest=Path(manifest)) if manifest else None
        if published is not None:
            _, limit = pipeline.published_parent_window(published, columns, config["input"].get("max_rows"),
                                                        entries)
            config["input"]["max_rows"] = limit
        doc, source = execute.load_config(Path.cwd() / "case.json", config, dataset=published)
        prepared, _ = execute.load_window(doc, source, project_root=pipeline.ROOT)
        columns = []
        for i, dtype in enumerate(prepared.dtypes):
            values = np.frombuffer(prepared.column(i), dtype=np.dtype(dtype).newbyteorder("<"))
            mask = pipeline._prepared_valid_mask(prepared, i, values)
            columns.append(values if mask is None else values[mask])
        scales = _sweep_scales(columns[0] if len(columns) == 1 else np.concatenate(columns, dtype=np.longdouble))
        if str(doc["selection"]) in {"81", "82"}:
            scales["max_col_range"] = max((float(values.max()) - float(values.min())
                                           for values in columns if len(values)), default=0.0)
            rows = prepared.shape[0]
            independent = config.get("delivery", {}).get("independent_rows")
            block_rows = gcd(rows, independent) if independent and independent < rows else rows
            scales["hire_block"] = _hire_block(block_rows)
        return scales

    seen = set()
    for config, labels in cases:
        selection = str(config.get("selection", ""))
        dtype_hint = config.get("input", {}).get("source", {}).get("dtype") or labels.get("dtype")
        is_int_zfp = selection == "31" and isinstance(dtype_hint, str) and dtype_hint.startswith(("int", "uint"))
        if (selection not in _ERROR_PARAMETERS and selection != "31") or is_int_zfp or labels.get("status") == "not_applicable":
            yield config, labels
            continue
        params = dict(config.get("params", {}))
        if selection == "31":
            params.pop("parameter", None)
            params.pop("mode", None)
        else:
            params.pop(_ERROR_PARAMETERS[selection], None)
        config = {**config, "params": params}
        key = _case_key(config, labels)
        if key in seen:
            continue
        seen.add(key)
        trial = dict(labels, error_bound_mode=f"rel_{basis}")
        try:
            scales = scales_for(json.dumps([{"selection": selection, "input": config["input"],
                                             "delivery": config.get("delivery", {}), "params": params},
                                            labels.get("dataset_path"), labels.get("manifest"), labels.get("columns")],
                                           sort_keys=True))
        except (ValueError, RuntimeError, OSError) as exc:
            for target in bounds:
                yield config, dict(trial, status="skipped" if isinstance(exc, SourceInputReject) else "failed",
                                   error=str(exc), error_bound_rel_target=target)
            continue
        candidates = ("riqd", "iqr", "std", "range") if basis == "riqd" else ("range",)
        scale_name = next((name for name in candidates if scales[name] and np.isfinite(scales[name])), None)
        for target in bounds:
            epsilon = target * scales[scale_name] if scale_name else 0
            setting = dict(trial, error_bound_rel_target=target, relative_sweep_range=scales["range"],
                           relative_sweep_riqd=scales["riqd"], error_bound_rel_scale=scale_name)
            if selection in {"81", "82"}:
                setting["error_bound_requested"] = epsilon
                col_range = scales["max_col_range"]
                if not 0 < epsilon < np.inf or not 0 < col_range < np.inf:
                    yield config, dict(setting, status="skipped", error="HIRE requires a positive finite sweep scale and column range")
                    continue
                norm_eps = target if scale_name == "range" and scales["range"] == col_range else epsilon / col_range
                setting["hire_native_epsilon"] = norm_eps
                if not HIRE_MIN_EPS <= norm_eps <= 0.5:
                    yield config, dict(setting, status="skipped", error="HIRE normalized epsilon outside [1 / (2 * 32767), 0.5]")
                    continue
                block = scales["hire_block"]
                if block is None:
                    yield config, dict(setting, status="skipped", error="no exact HIRE block_values divisor")
                    continue
                requested_block = params.get("block_values", block)
                if type(requested_block) is int and 0 < requested_block <= block and block % requested_block == 0:
                    block = requested_block
                yield {**config, "params": {**params, "epsilon": norm_eps, "block_values": block}}, setting
            elif epsilon > 0 and np.isfinite(epsilon):
                yield {**config, "params": {**params, **_parameters(selection, epsilon)}}, setting
            else:
                yield config, dict(setting, status="skipped", error="relative sweep requires a positive finite scale")


def run_corpus(cases, output_dir: Path, *, resume: bool = True, workers: int = 1,
               cpu_affinity=None, build_dir=None, save_error_sequences: bool = False,
               rel_error_bounds=None, rel_error_basis="range",
               skip_features: bool = False, cleanup_binaries: bool = False,
               pin_workers: bool = False) -> pd.DataFrame:
    """Run tscb configs and reuse completed cases with matching configs.

    Optionally retain aligned, nonzero error sequences in each run directory.
    Use ``resume=False`` when replacing a dataset at the same path.
    """
    cases = ((case, {}) if isinstance(case, dict) else case for case in cases)
    if rel_error_basis not in _RELATIVE_GRIDS:
        raise ValueError("rel_error_basis must be range or riqd")
    if rel_error_bounds is not None:
        targets = tuple(dict.fromkeys(float(bound) for bound in rel_error_bounds))
        if not targets or any(not np.isfinite(bound) or bound <= 0 for bound in targets):
            raise ValueError("relative error bounds must be positive and finite")
        cases = _relative_cases(cases, targets, rel_error_basis)
    return _run_cases(cases,
                      output_dir, "corpus_wide", resume=resume, workers=workers, success_status="ok",
                      cpu_affinity=cpu_affinity, build_dir=build_dir, save_error_sequences=save_error_sequences,
                      skip_features=skip_features, cleanup_binaries=cleanup_binaries, pin_workers=pin_workers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--datasets", type=Path, nargs="+", help="non-publication input files")
    inputs.add_argument("--dataset", type=Path, nargs="+", help="published data files")
    inputs.add_argument("--manifest", type=Path, nargs="+", help="canonical manifests")
    parser.add_argument("--view")
    parser.add_argument("--size-tier")
    parser.add_argument("--suite", choices=SUITES)
    parser.add_argument("--members", type=Path, help="CSV with explicit split_group and split columns")
    parser.add_argument("--selections", nargs="+", help="defaults to all registered selections")
    parser.add_argument("--max-rows", type=int, help="limit each source window before missing-row removal")
    error_bounds = parser.add_mutually_exclusive_group()
    error_bounds.add_argument("--error-bounds", type=float, nargs="*", help="absolute error bounds")
    error_bounds.add_argument("--rel-error-bounds", type=float, nargs="+", help="relative error targets")
    parser.add_argument("--rel-error-basis", choices=_RELATIVE_GRIDS, default="range")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--all-columns", action="store_true")
    parser.add_argument("--max-cols-per-file", type=int)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--strict-timing", action="store_true")
    parser.add_argument("--cpu-affinity", type=parse_affinity_spec)
    parser.add_argument("--pin-workers", action="store_true",
                        help="pin each concurrent worker to its own exclusive physical CPU core (when native_threads=1)")
    parser.add_argument("--build-dir", type=Path)
    parser.add_argument("--repetitions", type=int, help="default: 2, or 5 with --strict-timing")
    parser.add_argument("--native-threads", type=int, default=1)
    parser.add_argument("--backend", default="auto")
    parser.add_argument("--layout-simd", choices=("auto", "scalar", "avx2"), default="auto")
    parser.add_argument("--delivery-columns", choices=("single", "joint", "separate"), default="single")
    parser.add_argument("--time-mode", choices=("only-v", "tv", "auto"), default="only-v")
    parser.add_argument("--save-error-sequences", action="store_true")
    parser.add_argument("--skip-features", action="store_true",
                        help="skip full 190-dim feature extraction (join precomputed Stage 5.1 features later)")
    parser.add_argument("--cleanup-binaries", action="store_true",
                        help="delete recovered.bin and frame.bin after row.json is written")
    parser.add_argument("--no-resume", action="store_true")
    args = parser.parse_args(argv)
    repetitions = args.repetitions if args.repetitions is not None else (5 if args.strict_timing else 2)
    if args.strict_timing:
        if args.workers != 1:
            raise ValueError("strict timing requires --workers 1")
        if repetitions < 5:
            raise ValueError("strict timing requires at least five repetitions")
        if is_instrumented_build(pipeline._build_directory(args.build_dir)):
            raise ValueError("strict timing requires a native build")
        if args.cpu_affinity is None:
            args.cpu_affinity = select_physical_cores(1)
    if args.datasets and any((args.view, args.size_tier, args.suite, args.members)):
        parser.error("publication filters require --dataset or --manifest")
    selections = args.selections or list(pipeline.load_registry_index())
    absolute = args.error_bounds if args.error_bounds is not None else ()
    relative = (args.rel_error_bounds or _RELATIVE_GRIDS[args.rel_error_basis]) if args.error_bounds is None else None
    cases = build_v_case_matrix(selections, args.datasets or (), max_rows=args.max_rows, error_bounds=absolute,
                                all_columns=args.all_columns, max_cols_per_file=args.max_cols_per_file,
                                repetitions=repetitions, native_threads=args.native_threads, backend=args.backend,
                                layout_simd=args.layout_simd, delivery_columns=args.delivery_columns)
    if not args.datasets:
        cases = _configurations(_published_specs(args), tuple(dict.fromkeys(selections)), absolute,
                                repetitions, args.native_threads, args.backend, args.layout_simd,
                                args.delivery_columns, time_mode=args.time_mode)
    return run_corpus(cases, args.output_dir, resume=not args.no_resume, workers=args.workers,
                      cpu_affinity=args.cpu_affinity, build_dir=args.build_dir,
                      save_error_sequences=args.save_error_sequences, rel_error_bounds=relative,
                      rel_error_basis=args.rel_error_basis, skip_features=args.skip_features,
                      cleanup_binaries=args.cleanup_binaries, pin_workers=args.pin_workers)


if __name__ == "__main__":
    main()
