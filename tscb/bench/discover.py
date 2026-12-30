from __future__ import annotations
from dataclasses import dataclass, asdict
import csv, json
from pathlib import Path
from typing import Iterator
import math
import numpy as np

EXTENSIONS = {".csv", ".txt", ".npy"}
ROOTS = ("datasets_final", "datasets_final_with_timestamp", "datasets_final_scientific", "datasets_final_missing")
TICKS_PER_SECOND = {"unix_ms": 1_000, "unix_us": 1_000_000, "unix_ns": 1_000_000_000}

@dataclass(frozen=True)
class BenchItem:
    path: Path
    dtype: str
    layout: str = "v"
    row_count: int = 0
    columns: int = 1
    value_bytes: int = 0
    size_tier: str = "unknown"
    has_missing: bool = False
    time_unit: str | None = None
    timestamps: tuple[float, ...] | None = None
    dataset_id: str | None = None
    metadata: dict | None = None
    manifest: Path | None = None
    dataset_path: Path | None = None
    columns_list: tuple[str, ...] = ()
    field_shape: tuple[int, ...] | None = None
    pool: str | None = None
    ts_strict_increasing: bool | None = None
    ts_whole_seconds: bool | None = None
    def to_dict(self):
        result = asdict(self); result["path"] = str(self.path)
        return result

def _tier(rows):
    return "tiny" if rows <= 1024 else "small" if rows <= 65536 else "medium" if rows <= 1000000 else "large"

def _timestamp_flags(values, unit):
    axis = np.asarray(values)
    if not np.isfinite(axis).all():
        return False, False
    divisor = TICKS_PER_SECOND.get(unit, 1)
    whole = axis.dtype.kind in "iu" if divisor == 1 else False
    if not whole:
        whole = bool(np.all(axis % divisor == 0))
    strict = len(axis) >= 2 and bool(np.all(axis[1:] > axis[:-1]))
    return strict, whole

def _read(path: Path, metadata=None):
    metadata = metadata or {}
    try:
        if path.suffix.lower() == ".npy":
            a = np.load(path, mmap_mode="r", allow_pickle=False, max_header_size=65536)
            if a.dtype.names:
                names = list(a.dtype.names)
                time = metadata.get("time") or {}
                time_name = time.get("column", names[0])
                vals = [a[n] for n in names if n != time_name]
                cols = len(vals); rows = len(a); dtype = str(vals[0].dtype) if vals else str(a.dtype)
                axis = a[time_name]
                unit = time.get("unit") or metadata.get("time_unit") or "unix_ms"
                return _make(path, dtype, rows, cols, a.nbytes, "tv", axis[:10000].tolist(), unit, metadata,
                             ts_flags=_timestamp_flags(axis, unit))
            rows = int(a.shape[0]) if a.ndim else 1; cols = math.prod(a.shape[1:]) if a.ndim > 1 else 1
            missing = metadata["has_missing"] if "has_missing" in metadata else (np.isnan(a).any() if a.dtype.kind == "f" else False)
            return _make(path, str(a.dtype), rows, cols, int(a.nbytes), "v", None, None, metadata, missing)
        with path.open(newline="", encoding="utf-8", errors="replace") as f:
            sample = f.read(4096); f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t ") if sample.strip() else csv.excel
            except csv.Error:
                dialect = csv.excel
            rows = list(csv.reader(f, dialect))
        data = [r for r in rows if any(x.strip() for x in r)]
        if not data: return _make(path, "float64", 0, 0, path.stat().st_size, "v", None, None, metadata)
        ncols = max(len(r) for r in data); header = any(not _number(x) for x in data[0])
        body = data[1:] if header else data
        vals = [x for r in body for x in r if x.strip()]
        dtype = _dtype(vals); missing = any(x.strip().lower() in {"", "nan", "na", "null"} for x in vals)
        time_unit = None; ts = None; layout = "v"; ts_flags = (None, None)
        time = metadata.get("time") or {}
        if header and ncols > 1 and (metadata.get("layout") in {"tv", "structured_tv"} or
                                     data[0][0].lower() in {"timestamp", "time", "ts", "datetime"}):
            layout = "tv"
            time_unit = time.get("unit") or metadata.get("time_unit") or "unix_s"
            index = data[0].index(time["column"]) if "column" in time else 0
            tokens = [r[index] if len(r) > index else "" for r in body]
            if all(_number(token) for token in tokens):
                parse = int if time_unit in TICKS_PER_SECOND else float
                axis = np.asarray([parse(token) for token in tokens])
                ts, ts_flags = axis[:10000].tolist(), _timestamp_flags(axis, time_unit)
            else:
                ts_flags = (False, False)
        if header:
            metadata = {**metadata, "_columns": tuple(data[0])}
        return _make(path, dtype, len(body), ncols, path.stat().st_size, layout, ts, time_unit, metadata, missing,
                     ts_flags=ts_flags)
    except (OSError, ValueError, TypeError, UnicodeError):
        return None

def _make(path, dtype, rows, cols, size, layout, ts, unit, metadata, missing=False, *, ts_flags=(None, None)):
    declared_dtype = metadata.get("dtype") or metadata.get("value_dtype")
    declared_columns = metadata.get("columns") or metadata.get("_columns")
    if isinstance(declared_columns, (list, tuple)):
        cols = len(declared_columns)
    elif isinstance(declared_columns, int):
        cols = declared_columns
    declared_rows = metadata.get("row_count") or metadata.get("rows")
    if isinstance(declared_rows, int) and declared_rows > 0:
        rows = declared_rows
    columns_list = tuple(str(x) for x in declared_columns) if isinstance(declared_columns, (list, tuple)) else tuple(f"value_{i + 1}" for i in range(cols))
    raw_shape = metadata.get("field_shape") or (metadata.get("shape") if metadata.get("layout") == "3d_temporal_tensor" else None)
    return BenchItem(path.resolve(), str(declared_dtype or dtype), metadata.get("layout", layout), rows, cols,
                     size // max(rows * max(cols, 1), 1), metadata.get("size_tier", _tier(rows)), bool(metadata.get("has_missing", missing)),
                     unit or metadata.get("time_unit"), tuple(ts) if ts is not None else None,
                     metadata.get("dataset_id"), metadata,
                     Path(metadata["manifest"]).resolve() if metadata.get("manifest") else None, path.resolve(), columns_list,
                     tuple(raw_shape) if raw_shape else None, metadata.get("pool"), *ts_flags)
def _number(x):
    try: float(x); return True
    except (ValueError, TypeError): return False
def _dtype(vals):
    nums = [x for x in vals if _number(x)]
    if not nums: return "float64"
    ints = all(float(x).is_integer() for x in nums)
    if ints:
        lo, hi = min(map(float, nums)), max(map(float, nums))
        if 0 <= lo and hi <= 255: return "uint8"
        if 0 <= lo and hi <= 65535: return "uint16"
        if -(2**31) <= lo and hi < 2**31: return "int32"
        return "int64"
    return "float64"

def _manifest(path):
    try: doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return []
    rows = doc.get("datasets", []) if isinstance(doc, dict) else (doc if isinstance(doc, list) else [])
    out = []
    for row in rows:
        if not isinstance(row, dict): continue
        rel = row.get("path") or row.get("npy_path") or row.get("csv_path")
        if not rel: continue
        p = path.parent / rel
        if p.is_file() and p.suffix.lower() in EXTENSIONS:
            resolved_p = p.resolve()
            effective_manifest: str | None = str(path)
            if not resolved_p.is_relative_to(path.parent.resolve()):
                canonical = next(
                    (
                        root / "canonical_manifest.json"
                        for root in resolved_p.parents
                        if root.name in ROOTS and (root / "canonical_manifest.json").is_file()
                    ),
                    None,
                )
                effective_manifest = str(canonical) if canonical is not None else None
            row = {**row, "manifest": effective_manifest, "dataset_path": str(p)}
            declared_dtype = row.get("dtype") or row.get("value_dtype")
            declared_rows = row.get("row_count") or row.get("rows")
            required = (declared_dtype is not None and isinstance(declared_rows, int) and declared_rows > 0
                        and "columns" in row and "has_missing" in row)
            layout = row.get("layout")
            item = None
            if required and p.suffix.lower() == ".npy" and layout not in {"tv", "structured_tv"}:
                item = _make(p, str(declared_dtype), declared_rows, row.get("columns") if isinstance(row.get("columns"), int) else len(row["columns"]),
                             row.get("file_size_bytes") or row.get("value_bytes", 0) or p.stat().st_size, layout or "v", None, None, row)
            else:
                item = _read(p, row)
            if item: out.append(item)
    return out

def discover(inputs) -> list[BenchItem]:
    result = []; seen = set(); paths = [Path(p) for p in inputs]
    for raw in paths:
        p = raw.expanduser().resolve()
        candidates = []
        if p.is_file() and p.suffix.lower() == ".json": candidates = _manifest(p)
        elif p.is_file() and p.suffix.lower() in EXTENSIONS:
            item = _read(p); candidates = [item] if item else []
        elif p.is_dir():
            manifests = [p / "canonical_manifest.json"] if (p / "canonical_manifest.json").is_file() else []
            manifests += [p / root / "canonical_manifest.json" for root in ROOTS if (p / root / "canonical_manifest.json").is_file()]
            candidates = [x for m in manifests for x in _manifest(m)] if manifests else [_read(x) for x in sorted(p.rglob("*")) if x.is_file() and x.suffix.lower() in EXTENSIONS]
        for item in candidates:
            if item and item.path not in seen: seen.add(item.path); result.append(item)
    return result

discover_inputs = discover
