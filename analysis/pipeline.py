"""Join a prepared series and its saved tscb reconstruction in one wide row."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import csv
import json
import os
from pathlib import Path
import subprocess

import numpy as np

from tscb.inputs.assessment import BATCH_SOURCE_DIGEST, use_batch_source_digest
from analysis.etl.metrics_p2 import valid_mask_for_values

from .features import extract_multivariate_features, extract_univariate_features, feature_snapshot_hash
from .features.extractor import extract_from_file
from .instrumentation import REPRESENTATIVE_EXPORTERS, Tier3Summary, format_affinity, summarize_tier4_from_record
from .instrumentation.native_counters import is_instrumented_build
from .metrics import compute_tier1_extras, compute_tier2_error_structure, save_error_sequence
from .metrics.error_structure import _pairs, cross_channel_correlation_error

ROOT = Path(__file__).resolve().parents[1]
RECOVERED = "recovered.bin"


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_registry_index() -> dict[str, dict]:
    """Index the 88 registered selections by their tscb string IDs."""
    registry = _read_json(ROOT / "configs/codecs/registry.json")
    index = {entry["id"]: entry for entry in registry["selections"]}
    families = {entry["family"]["group"] for entry in index.values()}
    if (registry["selection_count"] != 88 or len(registry["selections"]) != 88 or len(index) != 88
            or families != REPRESENTATIVE_EXPORTERS.keys()):
        raise ValueError("expected 88 unique selections across the seven registered families")
    for family, exporter in REPRESENTATIVE_EXPORTERS.items():
        if any(index.get(selection, {}).get("family", {}).get("group") != family
               for selection in exporter.selections):
            raise ValueError(f"Tier 3 representatives do not match the registry for {family}")
    return index


def _build_directory(build_dir):
    if build_dir is not None:
        return Path(build_dir).resolve()
    return (ROOT / os.environ.get("BUILD_DIR", "build")).resolve()


def _execution_audit(cpu_affinity, build_dir, external_concurrency, *, outer_max_procs=1, profile=None):
    instrumented = is_instrumented_build(_build_directory(build_dir))
    return {"external_concurrency": external_concurrency, "cpu_affinity": format_affinity(cpu_affinity),
            "outer_max_procs": outer_max_procs, "profile": profile,
            "build_variant": "instrumented" if instrumented else "native",
            "timing_valid": (external_concurrency == outer_max_procs == 1 and not instrumented
                             and cpu_affinity is not None and len(cpu_affinity) == 1
                             and profile not in {"cr-full", "quick", "lossless"})}


def _run_tscb_in_process(command, args, *, source_digest=None, timeout=None, cpu_affinity=None):
    """Run tscb `run` or `recover` directly inside the current OS worker process.

    Eliminates per-case Python subprocess cold starts (~2 spawns per case) while
    preserving exact C/C++ execution, digest binding, and return-code semantics.
    """
    import argparse
    import signal
    import threading
    from tscb.inputs.assessment import InputAssessmentError, SourceInputReject
    from tscb.runner.execute import recover as bb_recover, run as bb_run

    if cpu_affinity is not None:
        current = set(os.sched_getaffinity(0))
        target = set(cpu_affinity)
        if current != target:
            return False

    argv = list(map(str, args))
    p = argparse.ArgumentParser(add_help=False)
    if command == "run":
        p.add_argument("--config", required=True, type=Path)
        p.add_argument("--model", type=Path)
        p.add_argument("--dataset", type=Path)
        p.add_argument("--manifest", type=Path)
        p.add_argument("--output", required=True, type=Path)
    elif command == "recover":
        p.add_argument("--run", required=True, type=Path)
        p.add_argument("--output", required=True, type=Path)
    else:
        return False
    ns = p.parse_args(argv)

    use_alarm = bool(timeout and timeout > 0 and threading.current_thread() is threading.main_thread())
    prev_handler = None

    def _on_alarm(_signum, _frame):
        raise subprocess.TimeoutExpired([str(ROOT / "bin/tscb"), command, *argv], timeout)

    try:
        if use_alarm:
            prev_handler = signal.signal(signal.SIGALRM, _on_alarm)
            signal.setitimer(signal.ITIMER_REAL, float(timeout))
        with use_batch_source_digest(source_digest):
            if command == "run":
                bb_run(ROOT, ns.config, ns.output, model=ns.model,
                       dataset=ns.dataset, manifest=ns.manifest)
            else:
                bb_recover(ROOT, ns.run, ns.output)
    except subprocess.TimeoutExpired:
        raise
    except (InputAssessmentError, SourceInputReject) as exc:
        err = subprocess.CalledProcessError(3, [command, *argv], stderr=str(exc))
        if str(exc):
            err.add_note(str(exc))
        raise err from exc
    except Exception as exc:
        err = subprocess.CalledProcessError(1, [command, *argv], stderr=str(exc))
        if str(exc):
            err.add_note(str(exc))
        raise err from exc
    finally:
        if use_alarm:
            signal.setitimer(signal.ITIMER_REAL, 0.0)
            signal.signal(signal.SIGALRM, prev_handler)
    return True


def _tscb(command, *args, cpu_affinity: Sequence[int] | None = None, build_dir: Path | None = None,
               source_digest=None, timeout: float | None = None):
    if timeout is None and os.environ.get("TSCB_CASE_TIMEOUT"):
        timeout = float(os.environ["TSCB_CASE_TIMEOUT"])
    if (
        os.environ.get("TSCB_IN_PROCESS") == "1"
        and command in ("run", "recover")
        and _build_directory(build_dir) == (ROOT / "build").resolve()
    ):
        if _run_tscb_in_process(command, args, source_digest=source_digest,
                                     timeout=timeout, cpu_affinity=cpu_affinity):
            return
    env = dict(os.environ)
    if build_dir is not None:
        env["BUILD_DIR"] = str(build_dir.resolve())
    if source_digest is not None:
        env[BATCH_SOURCE_DIGEST] = source_digest
    cores = None if cpu_affinity is None else set(cpu_affinity)
    try:
        subprocess.run([str(ROOT / "bin/tscb"), command, *map(str, args)],
                       cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, check=True,
                       timeout=timeout, env=env,
                       preexec_fn=None if cores is None else lambda: os.sched_setaffinity(0, cores))
    except subprocess.CalledProcessError as exc:
        if exc.stderr:
            exc.add_note(exc.stderr.strip())
        raise


def _recover(run_dir, *, cpu_affinity=None, build_dir=None):
    _tscb("recover", "--run", run_dir, "--output", run_dir / RECOVERED,
               cpu_affinity=cpu_affinity, build_dir=build_dir)


def _epsilon(record, frame, *, labels=None, max_col_range=None):
    def valid_bound(value):
        return value is not None and np.isfinite(value) and value >= 0

    selection = str(record.get("selection", frame.get("selection")))
    options = record.get("codec_options", {})
    if selection in {"81", "82"}:
        requested = (labels or {}).get("error_bound_requested")
        if valid_bound(requested):
            return requested
        native = options.get("epsilon", record.get("params", {}).get("epsilon"))
        if valid_bound(native) and valid_bound(max_col_range):
            bound = native * max_col_range
            return bound if valid_bound(bound) else None
        return None

    mgard = record.get("mgard_quality", {})
    candidates = [frame.get("effective_epsilon"), record.get("serf_quality", {}).get("effective_epsilon"),
                  record.get("error_bound"), record.get("sz_quality", {}).get("error_bound")]
    if mgard.get("error_bound_metric") == "pointwise-absolute":
        candidates.append(mgard.get("error_bound"))
    if frame.get("zfp_mode") == "accuracy":
        candidates.append(frame.get("zfp_parameter"))
    if selection in {"63", "64"}:
        candidates.append(options.get("effective_gamma"))
    if selection in {"83", "84"}:
        candidates.append(options.get("effective_epsilon"))
    if selection in {"60", "62"}:
        candidates.append(options.get("epsilon"))
    if selection == "87" and options.get("epsilons"):
        layers = options.get("layers_used", frame.get("layers"))
        if layers:
            candidates.append(options["epsilons"][layers - 1])
    return next((bound for bound in candidates if valid_bound(bound)), None)


def _column_index(frame, column):
    columns = frame["columns"]
    if not column and len(columns) != 1:
        raise ValueError("select a value column for a multicolumn run")
    if not column:
        return 0
    if column not in columns:
        if len(columns) == 1:  # Allow an external column label for a single series.
            return 0
        raise ValueError(f"unknown value column {column!r}")
    return columns.index(column)


def _recovered_layout(path, frame, dtype):
    names = frame["columns"]
    rows = frame.get("recovered_rows", frame["rows"])
    dtypes = frame.get("column_dtypes") or [frame.get("dtype") or dtype] * len(names)
    types = [np.dtype(dt).newbyteorder("<") for dt in dtypes]
    layout = np.dtype(list(zip(names, types)))
    if path.stat().st_size != rows * layout.itemsize:
        raise ValueError(f"{path} size does not match the saved value layout")
    return names, rows, types, layout


def _recovered_matrix(path, frame, dtype):
    names, rows, types, layout = _recovered_layout(path, frame, dtype)
    if len(set(types)) == 1:
        return np.fromfile(path, dtype=types[0]).reshape(rows, len(names))
    table = np.fromfile(path, dtype=layout)
    return np.column_stack([table[name] for name in names])


def _recovered_column(path, frame, index, dtype):
    names, rows, types, layout = _recovered_layout(path, frame, dtype)
    if len(set(types)) == 1:
        return np.fromfile(path, dtype=types[0]).reshape(rows, len(names))[:, index].copy()
    return np.fromfile(path, dtype=layout)[names[index]].copy()


def _timestamp_metadata(axis):
    if axis is None or len(axis) < 2:
        return {}
    gaps = np.diff(axis)
    interval = float(np.median(gaps) / 1000) if np.all(gaps > 0) else None
    return {"is_uniform_time": bool(np.all(gaps == gaps[0])), "sampling_interval": interval,
            "sampling_rate": 1 / interval if interval else None}


def _normalize_rmse(rmse, scale):
    return 0.0 if rmse == 0 else rmse / scale if rmse is not None and scale else None


def _value_matrix(values):
    array = np.asarray(values)
    return array[:, None] if array.ndim == 1 else array


def _values(dataset, columns, window):
    raw = np.load(dataset.publish_root / dataset.entry["path"], mmap_mode="r", allow_pickle=False,
                  max_header_size=65536)[slice(*window)]
    if raw.dtype.names:
        return np.column_stack([raw[name] for name in columns])
    matrix = raw.reshape(len(raw), len(dataset.columns))
    return matrix if tuple(columns) == dataset.columns else matrix[:, [dataset.columns.index(c) for c in columns]]


def published_parent_window(dataset, columns, limit, entries):
    entry = dataset.entry
    if dataset.mask_path is None and dataset.view != "precision_control":
        return {}, limit
    directory = dataset.publish_root.parent
    names = list(dataset.columns)
    selected = [names.index(c) for c in columns]
    if dataset.view == "precision_control":
        parent = entries(directory / "datasets_final" / "canonical_manifest.json")[entry["parent_dataset_id"], "v"]
        return {"original_values": _values(parent, columns, (0, limit))}, limit
    mask = np.load(dataset.mask_path, mmap_mode="r", allow_pickle=False).reshape(-1, len(names))[:limit]
    valid = ~mask[:, selected]
    mapping = None
    if entry["method"] == "drop_missing":
        mapping = np.flatnonzero(valid.all(axis=1))
        if limit is not None:
            limit = len(mapping)
    truth = None
    if entry.get("truth_dataset_id") is not None:
        manifest = directory / entry["parent_root"] / "canonical_manifest.json"
        parent = entries(manifest)[entry["truth_dataset_id"], "v"]
        start, _ = entry["truth_window"]
        original = _values(parent, columns, (start, start + len(valid)))
        if entry["method"] != "raw_missing":
            truth = original
    else:
        raw_id = entry["experiment_window_id"] + "__raw_missing"
        parent = entries(dataset.manifest_path)[raw_id, "v"]
        original = _values(parent, columns, (0, len(valid)))
    return dict(original_values=original, parent_valid_mask=valid, row_mapping=mapping,
                hidden_truth=truth, drop_missing=entry["method"] == "drop_missing"), limit


def _window_metrics(fed, decoded, original, parent_valid_mask, row_mapping, hidden_truth,
                    delivery_bytes, *, drop_missing=False, codec_rows=None):
    fed, decoded, original = map(_value_matrix, (fed, decoded, original))
    valid = np.isfinite(original) if parent_valid_mask is None else _value_matrix(parent_valid_mask).astype(bool, copy=False)
    mapping = np.arange(len(fed)) if row_mapping is None else np.asarray(row_mapping)
    if (valid.shape != original.shape or mapping.shape != (len(fed),) or
            np.any((mapping < 0) | (mapping >= len(original))) or original.shape[1] != fed.shape[1]):
        raise ValueError("parent values, valid mask and row mapping must match the experimental window")
    observed_count = np.count_nonzero(valid)
    bits = 8 * delivery_bytes if delivery_bytes is not None else None

    def rmse(x, y, mask):
        return compute_tier1_extras(x.ravel(), y.ravel(), valid_mask=mask.ravel())["rmse"]

    mapped_valid = valid[mapping]
    metrics = dict(RMSE_codec_input=None, RMSE_observed=None, RMSE_impute_hidden=None,
                   RMSE_recovered_hidden=None, observed_retention=0.0 if observed_count else None,
                   bits_per_original_slot=bits / valid.size if bits is not None and valid.size else None,
                   bits_per_observed_value=bits / observed_count if bits is not None and observed_count else None)
    if hidden_truth is not None and not drop_missing:
        hidden = _value_matrix(hidden_truth)
        if hidden.shape != original.shape:
            raise ValueError("hidden truth must match the parent window")
        hidden = hidden[mapping]
        metrics["RMSE_impute_hidden"] = rmse(fed, hidden, ~mapped_valid)
    if len(decoded) <= len(fed):
        n = len(decoded)
        compared = n if codec_rows is None else min(n, codec_rows)
        metrics["RMSE_codec_input"] = rmse(fed[:compared], decoded[:compared], np.isfinite(fed[:compared]))
        observed = mapped_valid[:n] & np.isfinite(decoded)
        metrics["RMSE_observed"] = rmse(original[mapping[:n]], decoded, observed)
        if observed_count:
            metrics["observed_retention"] = np.count_nonzero(observed) / observed_count
        if hidden_truth is not None and not drop_missing:
            metrics["RMSE_recovered_hidden"] = rmse(hidden[:n], decoded, ~mapped_valid[:n])
    return metrics


def _minimal_scale_features(values, valid_mask=None):
    """Compute only cheap scale scalars needed for Tier 1/NRMSE normalization when skipping Stage 5.1 features."""
    arr = np.asarray(values)
    n = len(arr)
    if not n:
        return {"length": 0, "range": None, "std": None, "riqd": None, "features_skipped": True}
    valid = np.isfinite(arr) if arr.dtype.kind == "f" else np.ones(n, dtype=bool)
    if valid_mask is not None:
        valid &= np.asarray(valid_mask, dtype=bool)
    clean = arr if valid.all() else arr[valid]
    if not len(clean):
        return {"length": n, "range": None, "std": None, "riqd": None, "features_skipped": True}
    # Cap quantile/std window on huge arrays so skip-features stays O(1) ms.
    if len(clean) > 200_000:
        step = max(1, len(clean) // 200_000)
        sample = clean[::step].astype(np.float64, copy=False)
        lo, hi = float(np.min(clean)), float(np.max(clean))
    else:
        sample = clean.astype(np.longdouble if clean.dtype.kind in "iu" else np.float64, copy=False)
        lo, hi = float(np.min(sample)), float(np.max(sample))
    rng = hi - lo
    std = float(np.std(sample, ddof=1)) if len(sample) > 1 else 0.0
    q1, q3 = np.quantile(sample, [0.25, 0.75])
    iqr = float(q3 - q1)
    mean_abs = abs(float(np.mean(sample)))
    riqd = iqr / (mean_abs + 1e-12) if mean_abs > 1e-12 else (iqr / std if std > 0 else None)
    return {"length": n, "range": rng, "std": std, "riqd": riqd, "features_skipped": True}


def _max_abs_error(x, x_hat, mask):
    if x.dtype == x_hat.dtype and np.array_equal(x, x_hat):
        valid = np.isfinite(x)
        if mask is not None:
            valid &= mask
        return 0.0 if valid.any() else None
    x, x_hat, valid = _pairs(x, x_hat, mask)
    return np.max(np.abs(x_hat[valid] - x[valid])) if valid.any() else None


def process_run_directory(run_dir: Path, original_values: np.ndarray, *, dtype: str = "float64",
                          dataset_id: str = "", column: str = "", time_mode: str = "V",
                          recover_if_missing: bool = True, metadata: dict | None = None,
                          source_timestamps: np.ndarray | None = None,
                          valid_mask: np.ndarray | None = None, save_error_sequences: bool = False,
                          cpu_affinity: Sequence[int] | None = None, build_dir: Path | None = None,
                          external_concurrency: int = 1, codec_input=None, parent_valid_mask=None,
                          row_mapping=None, hidden_truth=None, drop_missing=False, window_features=None,
                          published=None, codec_valid_mask=None, skip_features: bool = False,
                          outer_max_procs: int = 1, profile: str | None = None, labels=None) -> dict:
    """Analyze a saved run, reusing or creating recovered.bin.

    Supply original timestamps in Unix milliseconds when recovery expanded
    an irregular axis. Without a sample mapping, unequal lengths have no
    paired error metrics. False entries in valid_mask mark missing input samples.
    nrmse and nrmse_std use the input range and standard deviation, respectively.
    When codec_input is supplied, original_values describes the parent window.
    row_mapping gives the parent row for each prepared input row; parent_valid_mask
    and hidden_truth describe the selected columns of that same parent window.
    For HIRE sweeps, labels can supply the requested bound in the original units.
    Saved error sequences retain aligned positions, with NaN for missing pairs.
    """
    run_dir = Path(run_dir).resolve()
    source_axis = None if source_timestamps is None else np.asarray(source_timestamps, dtype=np.int64)
    record = _read_json(run_dir / "records.json")
    frame = _read_json(run_dir / "frame.json")
    selection = str(record["selection"])
    entry = load_registry_index()[selection]
    family = entry["family"]["group"]
    column_index = _column_index(frame, column)
    recovered = run_dir / RECOVERED
    if not recovered.exists() and recover_if_missing:
        _recover(run_dir, cpu_affinity=cpu_affinity, build_dir=build_dir)
    decoded_full = _recovered_matrix(recovered, frame, dtype)
    x_hat = decoded_full[:, column_index]
    fed = _value_matrix(original_values if codec_input is None else codec_input)
    if fed.shape != (frame["rows"], len(frame["columns"])) and not (codec_input is None and fed.shape == (frame["rows"], 1)):
        raise ValueError("codec_input must contain one row per prepared input row")
    fed_index = 0 if fed.shape[1] == 1 else column_index
    x = fed[:, fed_index].astype(x_hat.dtype, copy=False)
    if codec_valid_mask is not None:
        codec_valid_mask = np.asarray(codec_valid_mask, dtype=bool)
        if codec_valid_mask.shape != fed.shape:
            raise ValueError("codec_valid_mask must contain one flag per prepared value")
        column_mask = codec_valid_mask[:, fed_index]
        valid_mask = column_mask if valid_mask is None else column_mask & np.asarray(valid_mask, dtype=bool)

    if source_axis is not None and source_axis.shape != x.shape:
        raise ValueError("source_timestamps must contain one timestamp per original value")

    aligned_x, aligned_hat = x, x_hat
    decoded = decoded_full if fed.shape[1] > 1 else x_hat[:, None]
    axis_path = run_dir / (RECOVERED + ".time.bin")
    regular_axis = frame.get("regular_time_axis") or {}
    if regular_axis.get("mode") == "dense-native-timestamp" and source_axis is not None:
        offsets = source_axis - regular_axis["origin_unix_ms"]
        if np.any((offsets < 0) | (offsets >= len(x_hat))):
            raise ValueError("source_timestamps must lie within the recovered time axis")
        aligned_hat = x_hat[offsets]
        decoded = decoded[offsets]
    elif frame.get("codec_input_rows") == len(x_hat) or selection == "80":
        aligned_x = x[:len(x_hat)]
    aligned = len(aligned_x) == len(aligned_hat)
    if source_axis is None and aligned and axis_path.exists():
        source_axis = np.fromfile(axis_path, dtype="<i8")
    def compute_features():
        if skip_features:
            return _minimal_scale_features(x, valid_mask), None, {}
        if published is not None and published.layout in {"scientific_field", "3d_temporal_tensor"}:
            features = extract_from_file(published.dataset_path, published=published)["spatial"]
            multivariate = {}
        else:
            sample_ratio = 500_000 / len(x) if len(x) > 500_000 else None
            features = extract_univariate_features(x, dtype=x.dtype.name,
                                                  metadata={**_timestamp_metadata(source_axis), **(metadata or {})},
                                                  valid_mask=valid_mask, block_sample_ratio=sample_ratio)
            multivariate = {}
            if fed.shape[1] > 1:
                values = fed if codec_valid_mask is None else np.where(codec_valid_mask, fed.astype(np.longdouble), np.nan)
                multivariate = extract_multivariate_features(values)
        return features, feature_snapshot_hash(features), multivariate

    features, snapshot, multivariate = compute_features() if window_features is None else window_features(compute_features)

    child_records = record.get("column_groups", ())
    checked_columns = range(fed.shape[1]) if fed.shape[1] > 1 else (column_index,)

    def original_column(index):
        return fed[:, 0 if fed.shape[1] == 1 else index]

    def group_epsilon(child, child_frame, indices, window):
        max_col_range = None
        if (selection in {"81", "82"} and (labels or {}).get("error_bound_requested") is None
                and all(index in checked_columns for index in indices) and window.start < window.stop):
            columns = (original_column(index)[window] for index in indices)
            max_col_range = max(float(values.max()) - float(values.min()) for values in columns)
        return _epsilon(child, child_frame, labels=labels, max_col_range=max_col_range)

    if child_records:
        groups = [(dict(child, selection=selection), group["frame"], group["columns"],
                   slice(group.get("row_start", 0), group.get("row_start", 0) + group["frame"]["rows"]))
                  for child, group in zip(child_records, frame["groups"], strict=True)]
    else:
        groups = [(record, frame, range(len(frame["columns"])), slice(0, len(fed)))]
    group_bounds = [group_epsilon(child, child_frame, indices, window)
                    for child, child_frame, indices, window in groups]
    selected_bounds = {bound for (_, _, indices, _), bound in zip(groups, group_bounds, strict=True)
                       if column_index in indices}
    epsilon = selected_bounds.pop() if len(selected_bounds) == 1 else None
    errors = (aligned_x, aligned_hat) if aligned else (x[:0], x_hat[:0])
    paired_mask = None if valid_mask is None else np.asarray(valid_mask, dtype=bool)[:len(errors[0])]
    tier1 = compute_tier1_extras(*errors, epsilon_used=epsilon, valid_mask=paired_mask)
    tier2 = compute_tier2_error_structure(*errors, valid_mask=paired_mask)
    paired = np.isfinite(errors[0]) & np.isfinite(errors[1])
    if paired_mask is not None:
        paired &= paired_mask

    def compared_column(index):
        if index == column_index:
            return errors[0], errors[1], paired_mask
        mask = None if codec_valid_mask is None else codec_valid_mask[:len(decoded), index]
        return original_column(index)[:len(decoded)], decoded[:, index], mask

    pointwise = any(bound is not None for bound in group_bounds) or selection in {
        "12", "13", "60", "62", "63", "64", "81", "82", "83", "84", "87", "91", "92", "93", "94"
    } or any(child_frame.get("zfp_mode") == "accuracy" for _, child_frame, _, _ in groups)
    native_failed = record.get("bound_met") is False or any(child.get("bound_met") is False for child, *_ in groups)
    bound_met, bound_check_status = None, "missing_bound" if pointwise else "not_applicable"
    column_errors = {column_index: tier1["max_abs_error"]}
    if aligned:
        lost_finite = False
        for index in checked_columns:
            raw, restored, mask = compared_column(index)
            if index != column_index:
                column_errors[index] = _max_abs_error(raw, restored, mask)
            if pointwise:
                lost = np.isfinite(raw) & ~np.isfinite(restored)
                lost_finite |= bool(np.any(lost if mask is None else lost & mask))
        exceeded = False
        for (_, _, indices, window), bound in zip(groups, group_bounds, strict=True):
            if bound is None:
                continue
            for index in indices:
                if index not in checked_columns:
                    continue
                raw, restored, mask = compared_column(index)
                if window.start == 0 and window.stop >= len(raw):
                    if index == column_index and epsilon == bound:
                        exceeded |= bool(tier1["out_of_bound_ratio"])
                        continue
                    error = column_errors[index]
                else:
                    error = _max_abs_error(raw[window], restored[window], None if mask is None else mask[window])
                exceeded |= error is not None and bool(error > bound)
        if lost_finite:
            bound_met, bound_check_status = False, "nonfinite_recovery"
        elif exceeded or native_failed:
            bound_met, bound_check_status = False, "bound_violated"
        elif pointwise and None not in group_bounds:
            if len(checked_columns) != len(frame["columns"]):
                bound_check_status = "missing_input_columns"
            elif not any(error is not None for error in column_errors.values()):
                bound_check_status = "no_valid_input"
            else:
                bound_met, bound_check_status = True, "passed"
    elif native_failed:
        bound_met, bound_check_status = False, "bound_violated"
    elif pointwise:
        bound_check_status = "unaligned"
    max_error = max((error for error in column_errors.values() if error is not None), default=None)
    integrity = (record.get("quality") or {}).get("integrity_status")
    if not aligned:
        integrity = "length_mismatch"
    elif (entry.get("lossless") is True or selection in {"14", "15", "89"}) and record.get("recovery_exact") is False:
        integrity = "silent_corruption"
    elif bound_met is False and integrity in {None, "", "ok", "unknown"}:
        integrity = "bound_violated"
    rmse = tier1["rmse"]
    if save_error_sequences and aligned and rmse is not None and rmse > 0:
        raw, reconstructed, _ = _pairs(*errors)
        error = np.full(len(raw), np.nan, dtype=np.float64)
        error[paired] = reconstructed[paired] - raw[paired]
        save_error_sequence(run_dir / "error_sequence.npy", error)
    riqd = features.get("riqd")
    nrmse = _normalize_rmse(rmse, features.get("range"))
    tier4 = summarize_tier4_from_record(record)
    discarded_rows = record.get("discarded_input_rows", (record.get("quality") or {}).get("discarded_input_rows", 0))
    coverage = record.get("input_coverage_ratio", 1 - discarded_rows / frame["rows"] if discarded_rows else 1.0)
    delivery = record.get("time_delivery", time_mode)
    provenance = record.get("provenance", {})
    files = provenance.get("files", [])
    row = {"dataset_id": dataset_id or (Path(files[0]["path"]).stem if files else ""),
           "column": column or frame["columns"][column_index], "selection": selection,
           "codec": record["codec"], "family": family, "family_subgroup": entry["family"]["subgroup"],
           "dtype": x.dtype.name, "run_dir": str(run_dir),
           "feature_snapshot_hash": snapshot, **features, **multivariate,
           **{key: record.get(key) for key in ("input_bytes", "value_bytes", "payload_bytes",
              "complete_delivery_bytes", "recovery_exact", "time_axis_bytes", "start_time_bytes")},
           **tier1, **tier2, **tier4, "time_mode": delivery, "time_delivery": delivery,
           "discarded_input_rows": discarded_rows, "input_coverage_ratio": coverage,
           "native_time_mode": tier4["time_mode"], "recovered_rows": len(x_hat),
           "compared_values": int(np.count_nonzero(paired)),
           "sample_alignment": "paired" if aligned else "different_sample_count",
           "delivery_bytes": record.get("complete_delivery_bytes"),
           "eval_column": frame["columns"][column_index],
           "max_abs_error_all_cols": float(max_error) if max_error is not None else None,
           "bound_met": bound_met, "bound_check_status": bound_check_status, "integrity_status": integrity or "ok",
           "error_bound_mode": (
               "abs" if epsilon is not None
               else "lossless" if (
                   (entry.get("lossless") is True or record.get("recovery_exact") is True)
                   and selection not in {"12", "13", "60", "62", "63", "64", "81", "82", "83", "84", "87", "89", "91", "92", "93", "94"}
               )
               else None
           ),
           "error_bound_rel_target": None,
           "eps_over_range": epsilon / features["range"] if epsilon is not None and features.get("range") else None,
           "eps_over_riqd": epsilon / riqd if epsilon is not None and riqd else None,
           "nrmse": nrmse, "inv_nrmse": 1 / nrmse if nrmse else None,
           "nrmse_std": _normalize_rmse(rmse, features.get("std")),
           **_execution_audit(cpu_affinity, build_dir, external_concurrency,
                              outer_max_procs=outer_max_procs, profile=profile)}
    if aligned and fed.shape == decoded.shape and fed.shape[1] > 1 and not (
            published is not None and published.layout in {"scientific_field", "3d_temporal_tensor"}):
        row["corr_matrix_fro_err"] = cross_channel_correlation_error(fed, decoded, codec_valid_mask)
    if not aligned:
        decoded = decoded[:0]
    parent = original_values if codec_input is not None else fed
    if parent_valid_mask is None and original_values is codec_input:
        parent_valid_mask = codec_valid_mask
    if parent_valid_mask is None and codec_input is None:
        parent_valid_mask = codec_valid_mask
        if valid_mask is not None:
            parent_valid_mask = np.isfinite(fed) if parent_valid_mask is None else parent_valid_mask.copy()
            parent_valid_mask[:, fed_index] &= valid_mask
    row.update(_window_metrics(fed, decoded, parent, parent_valid_mask, row_mapping, hidden_truth,
                               record.get("complete_delivery_bytes"), drop_missing=drop_missing,
                               codec_rows=frame.get("codec_input_rows")))
    if published is not None and published.view == "precision_control":
        bits_per_value = tier4["bits_per_value"] if "coded_rows" in record else 8 * record["payload_bytes"] / fed.size
        row.update(source_dtype=published.source_dtype, effective_bitwidth=published.effective_bitwidth,
                   cast_max_abs_err=published.entry.get("cast_max_abs_err"),
                   cast_max_rel_err=published.entry.get("cast_max_rel_err"), bits_per_value=bits_per_value,
                   effective_CR=published.effective_bitwidth / bits_per_value if bits_per_value else None)
    exporter = REPRESENTATIVE_EXPORTERS[family]
    if selection in exporter.selections and not child_records:
        metrics = exporter.instrument(record, frame, (run_dir / "frame.bin").read_bytes(),
                                      x=x if len(x) == len(x_hat) else None,
                                      x_hat=x_hat if len(x) == len(x_hat) else None, valid_mask=valid_mask)
        summary = Tier3Summary(selection, family, metrics)
        row.update({f"tier3_{key}": value for key, value in summary.metrics.items()})
    return row


def _prepared_valid_mask(prepared, index, values):
    masks = prepared.missing.get("mask")
    if masks is not None and prepared.missing["after"][index]:
        return np.frombuffer(masks[index], dtype=np.uint8) == 0
    rule = prepared.missing["rules"][index]
    valid = valid_mask_for_values(values, rule)
    if rule["kind"] == "tokens" and values.dtype.kind in "iu":
        valid &= values != rule["sentinel"]
    return None if valid.all() else valid


def run_and_collect(config_path: Path, output_dir: Path, original_values: np.ndarray | None = None, *,
                    dtype: str = "float64", dataset_id: str = "", column: str = "",
                    time_mode: str = "V", metadata: dict | None = None,
                    valid_mask: np.ndarray | None = None, save_error_sequences: bool = False,
                    cpu_affinity: Sequence[int] | None = None, build_dir: Path | None = None,
                    external_concurrency: int = 1, codec_input=None, parent_valid_mask=None,
                    row_mapping=None, hidden_truth=None, drop_missing=False, window_features=None,
                    published=None, source_digest=None, skip_features: bool = False,
                    outer_max_procs: int = 1, profile: str | None = None, labels=None) -> dict:
    """Run and recover a config; optionally score against its parent window."""
    config_path, output_dir = Path(config_path).resolve(), Path(output_dir).resolve()
    args = () if published is None else ("--dataset", published.dataset_path, "--manifest", published.manifest_path)
    _tscb("run", "--config", config_path, "--output", output_dir, *args,
               cpu_affinity=cpu_affinity, build_dir=build_dir, source_digest=source_digest)
    _recover(output_dir, cpu_affinity=cpu_affinity, build_dir=build_dir)
    source_axis = codec_valid_mask = None
    frame = _read_json(output_dir / "frame.json")
    if len(frame["columns"]) > 1 and not column:
        column = frame["columns"][0]
    if (codec_input is None and (original_values is None or parent_valid_mask is not None or row_mapping is not None or hidden_truth is not None or published is not None)
            or (frame.get("regular_time_axis") or {}).get("mode") == "dense-native-timestamp"):
        from tscb.runner.execute import prepare

        with use_batch_source_digest(source_digest):
            _, prepared, _ = prepare(config_path, project_root=ROOT, dataset=published)
        if prepared.time_axis is not None:
            source_axis = np.frombuffer(prepared.time_axis, dtype="<i8")
        if codec_input is None and (original_values is None or parent_valid_mask is not None or row_mapping is not None or hidden_truth is not None or published is not None):
            columns = [np.frombuffer(prepared.column(i), dtype=np.dtype(dt).newbyteorder("<"))
                       for i, dt in enumerate(prepared.dtypes)]
            index = _column_index(frame, column)
            masks = [_prepared_valid_mask(prepared, i, values) for i, values in enumerate(columns)]
            if valid_mask is None:
                valid_mask = masks[index]
            if any(mask is not None for mask in masks):
                codec_valid_mask = np.column_stack([np.ones(len(values), dtype=bool) if mask is None else mask
                                                    for values, mask in zip(columns, masks)])
            updates = _read_json(output_dir / "records.json").get("performance", {}).get("array", {}).get("updates", ())
            if updates:
                columns = [values.copy() for values in columns]
                for position, value in updates:
                    i, j = divmod(position, len(columns))
                    columns[j][i] = value
            codec_input = columns[0] if len(columns) == 1 else np.column_stack(columns)
    if original_values is None:
        original_values = codec_input
    return process_run_directory(output_dir, original_values, dtype=dtype, dataset_id=dataset_id,
                                 column=column, time_mode=time_mode, metadata=metadata, recover_if_missing=False,
                                 source_timestamps=source_axis, valid_mask=valid_mask, codec_input=codec_input,
                                 parent_valid_mask=parent_valid_mask, row_mapping=row_mapping, hidden_truth=hidden_truth,
                                 drop_missing=drop_missing, window_features=window_features, published=published,
                                 codec_valid_mask=codec_valid_mask,
                                 save_error_sequences=save_error_sequences, cpu_affinity=cpu_affinity,
                                 build_dir=build_dir, external_concurrency=external_concurrency,
                                 skip_features=skip_features, outer_max_procs=outer_max_procs, profile=profile, labels=labels)


def _wide_row(row):
    return {key: None if isinstance(value, (float, np.floating)) and not np.isfinite(value) else value
            for key, value in row.items()}


def export_wide_table(rows: list[dict], out_csv: Path, out_json: Path | None = None):
    """Write all column names in order of first appearance and preserve missing JSON values."""
    rows = [_wide_row(row) for row in rows]
    fields = list(dict.fromkeys(key for row in rows for key in row))
    out_csv = Path(out_csv)
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fields)
        if fields:
            writer.writeheader()
            writer.writerows(rows)
    if out_json is not None:
        out_json = Path(out_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--config", type=Path, help="run a tscb config")
    source.add_argument("--run-dir", type=Path, help="analyze a saved tscb run")
    parser.add_argument("--output-dir", type=Path, help="new tscb run directory for --config")
    parser.add_argument("--original", type=Path, help="original value column as a .npy file")
    parser.add_argument("--dataset-id", default="")
    parser.add_argument("--column", default="")
    parser.add_argument("--out-csv", type=Path, required=True)
    parser.add_argument("--out-json", type=Path)
    args = parser.parse_args(argv)
    if args.config and not args.output_dir:
        parser.error("--config requires --output-dir")
    if args.run_dir and not args.original:
        parser.error("--run-dir requires --original")
    original = np.load(args.original, allow_pickle=False) if args.original else None
    labels = {"dataset_id": args.dataset_id, "column": args.column}
    row = (run_and_collect(args.config, args.output_dir, original, **labels) if args.config
           else process_run_directory(args.run_dir, original, **labels))
    export_wide_table([row], args.out_csv, args.out_json)


if __name__ == "__main__":
    main()
