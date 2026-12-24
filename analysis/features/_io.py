"""Read numeric series and time coordinates from benchmark input files."""

import csv
import json
from pathlib import Path

import numpy as np
import pandas as pd

from tscb.inputs.published_dataset import UnpublishedDataset, resolve_published
from tscb.inputs.typed_input import checked_rule

from .metadata_catalog import _fixture_info
from ._representation import timestamp_features

_TIME_NAMES = {"date", "datetime", "time", "timestamp", "start_timestamp"}


def _is_numeric(token):
    try:
        float(token.strip().replace(",", "."))
    except ValueError:
        return not token.strip()
    return True


def _text_layout(path, entry):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        first = next((line for line in stream if line.strip()), "")
    if not first:
        return None
    sep = entry.get("delimiter") or (";" if ";" in first else "\t" if "\t" in first
                                    else "," if "," in first else r"\s+")
    parts = first.split() if sep == r"\s+" else next(csv.reader([first], delimiter=sep))
    header = entry.get("header", not all(map(_is_numeric, parts)))
    decimal = entry.get("decimal", "," if sep == ";" else ".")
    return sep, header, decimal, parts


def _text_columns(path, entry, dtype, max_rows, skip_rows=0):
    layout = _text_layout(path, entry)
    if layout is None:
        return {}
    sep, header, decimal, _ = layout
    # Read declared integers directly, retaining all 64 bits, including sentinels.
    types = None
    if entry and dtype and np.dtype(dtype).kind in "iu":
        types = dict.fromkeys(entry.get("value_columns", entry.get("columns", [])), dtype)
    frame = pd.read_csv(path, sep=sep, decimal=decimal, header=0 if header else None,
                        dtype=types, float_precision="round_trip", nrows=max_rows,
                        skiprows=range(int(header), int(header) + skip_rows),
                        keep_default_na=not (types and entry.get("has_missing")))
    return {str(name) if header else f"value_{name + 1}": col.to_numpy()
            for name, col in frame.items()}


def _time_metadata(values, *, numeric_scale=1):
    if len(values) < 2:
        return {}
    if values.dtype.kind in "iuf":
        dt = np.diff(values.astype(np.longdouble))
        if not np.isfinite(dt).all():
            return {}
        uniform = bool(np.allclose(dt, dt[0], rtol=1e-7, atol=0))
        clock = values
    else:
        dates = pd.to_datetime(values, errors="coerce", format="mixed", utc=True)
        if dates.isna().any():
            return {}
        clock = dates.asi8
        dt = np.diff(clock) / 1e9
        uniform = bool(np.all(dt == dt[0]))
    uniform = bool(uniform and dt[0] > 0)
    interval = float(np.median(dt) * (numeric_scale if values.dtype.kind in "iuf" else 1))
    return {"is_uniform_time": uniform,
            "sampling_interval": interval if np.all(dt > 0) else None,
            "sampling_rate": 1 / interval if uniform else None,
            **timestamp_features(clock)}


def read_columns(path, max_rows, skip_rows=0):
    """Read a physical row window from a time-series source."""
    if skip_rows < 0 or (max_rows is not None and max_rows < 0):
        raise ValueError("row offsets and limits must be nonnegative")
    path = Path(path)
    try:
        published = resolve_published(path)
    except UnpublishedDataset:
        pass
    else:
        if published.layout not in {"1d_values", "2d_values", "structured_tv"}:
            raise ValueError(f"{published.layout} is not a time-series table")
        return read_published_columns(published, max_rows, skip_rows)
    entry, time_policy = _fixture_info(path)
    stop = None if max_rows is None else skip_rows + max_rows
    suffix = path.suffix.lower()
    if suffix == ".npy":
        x = np.load(path, mmap_mode="r", allow_pickle=False, max_header_size=65536)[skip_rows:stop]
        if x.dtype.names is not None and x.ndim == 1:
            columns = {name: x[name] for name in x.dtype.names}
        elif x.ndim == 1:
            columns = {"value_1": x}
        elif x.ndim == 2 and x.dtype.names is None:
            columns = {f"value_{i+1}": x[:, i] for i in range(x.shape[1])}
        else:
            raise ValueError("expected a vector, a numeric matrix or a vector of records")
    elif suffix in {".csv", ".txt"}:
        columns = _text_columns(path, entry, entry.get("value_dtype", entry.get("dtype")), max_rows, skip_rows)
    else:
        raise ValueError(f"unsupported input format: {suffix}")

    clocks = [name for name in columns if name.strip().lower() in _TIME_NAMES
              or (name == "Unnamed: 0" and columns[name].dtype.kind not in "iuf")]
    time = next((name for name in clocks if name.strip().lower() == "timestamp"),
                next((name for name in clocks if name.strip().lower() != "start_timestamp"), None))
    scale = 0.001 if time_policy and suffix == ".npy" else 1
    metadata = _time_metadata(columns[time], numeric_scale=scale) if time is not None else {}
    for name in clocks:
        del columns[name]
    declared_dtype = entry.get("value_dtype", entry.get("dtype"))
    encoding = entry.get("missing_encoding") or entry.get("missing_rule") or {}
    sentinel = (int(encoding.get("value_decimal", encoding.get("value")))
                if encoding.get("kind") in {"reserved-in-band-integer", "integer_sentinel", "sentinel"} else None)
    numeric = {}
    for name, col in columns.items():
        if suffix != ".npy" and col.dtype.kind == "O":
            series = pd.Series(col)
            parsed = pd.to_numeric(series.str.replace(",", ".", regex=False), errors="coerce")
            if (parsed.notna() | series.isna()).all():
                col = parsed.to_numpy()
        if col.ndim != 1 or col.dtype.kind not in "iuf":
            continue
        valid = np.isfinite(col) if sentinel is None else col != sentinel
        if declared_dtype is not None:
            col = col.astype(declared_dtype, copy=False)
        numeric[name] = col, valid & np.isfinite(col)
    if not numeric:
        raise ValueError(f"no numeric series in {path}")
    return numeric, metadata


def read_published_columns(dataset, max_rows, skip_rows):
    """Read value fields in manifest order, using only the file's missing rule."""
    path, names = dataset.dataset_path, dataset.columns
    if skip_rows < 0 or (max_rows is not None and max_rows < 0):
        raise ValueError("row offsets and limits must be nonnegative")
    clock = dataset.time["column"] if dataset.time is not None else None
    if dataset.format == "csv":
        types = dict.fromkeys(names, dataset.dtype)
        if clock is not None:
            types[clock] = "int64"
        frame = pd.read_csv(path, dtype=types, float_precision="round_trip", nrows=max_rows,
                            skiprows=range(1, 1 + skip_rows), keep_default_na=False)
        arrays = [frame[name].to_numpy() for name in names]
        times = frame[clock].to_numpy() if clock is not None else None
    else:
        stop = None if max_rows is None else skip_rows + max_rows
        x = np.load(path, mmap_mode="r", allow_pickle=False, max_header_size=65536)[skip_rows:stop]
        times = x[clock] if clock is not None else None
        if clock is not None:
            arrays = [x[name] for name in names]
        elif dataset.layout == "1d_values":
            arrays = [x]
        else:
            arrays = list(x.T)
    rule = checked_rule(dataset.missing_rule, dataset.dtype)
    sentinel = rule.get("value") if rule["kind"] == "sentinel" else rule.get("sentinel")
    columns = {}
    for name, values in zip(names, arrays, strict=True):
        valid = np.isfinite(values)
        if sentinel is not None:
            valid &= values != sentinel
        columns[name] = values, valid
    time_metadata = _time_metadata(times, numeric_scale=0.001) if times is not None else {}
    return columns, time_metadata


def write_parquet(rows, path):
    """Write feature rows to Parquet using an optional pandas engine."""
    try:
        pd.DataFrame(rows).to_parquet(path, index=False)
    except ImportError as exc:
        raise ImportError("Parquet export requires pyarrow or fastparquet") from exc


def csv_row(row):
    return {key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, tuple, dict))
            else value for key, value in row.items()}


def write_rows(path, rows):
    suffix = path.suffix.lower()
    if suffix == ".json":
        path.write_text(json.dumps(rows, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    elif suffix == ".parquet":
        write_parquet(rows, path)
    elif suffix == ".csv":
        fields = list(dict.fromkeys(key for row in rows for key in row))
        with path.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(map(csv_row, rows))
    else:
        raise ValueError(f"unsupported output format: {suffix}")
