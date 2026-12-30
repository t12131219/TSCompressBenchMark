from __future__ import annotations
from dataclasses import dataclass, field, replace
import json, os, struct
from pathlib import Path
from analysis.instrumentation import select_physical_core_groups
from analysis.pipeline import load_registry_index
from .discover import BenchItem, _timestamp_flags
from tscb.runner.execute import DUAL_TIME_SELECTIONS

ROOT = Path(__file__).resolve().parents[2]
WAVE_LIMITS = {
    "01_values_1d_s0_s2": 150,
    "02_values_2d_narrow_s0_s2": 100,
    "03_values_2d_wide_s0_s2": 20,
    "04_values_1d_s3_long": 30,
    "05_values_2d_narrow_s3_long": 20,
    "06_values_2d_wide_s3_long": 5,
    "07_values_1d_s4_ultralong": 10,
    "08_values_2d_s4_ultralong": 5,
    "09_tensor_3d": 2,
    "10_scientific_field": 2,
    "11_missing_1d": 150,
    "12_missing_2d": 100,
    "13_timestamped_tv": 150,
}
HEAVY_WIDE_SELECTIONS = {"49", "51", "66", "67", "68", "69", "70", "71", "72", "73", "74", "75", "76", "77", "78"}
HEAVY_WIDE_WEIGHT = 10

def _load(path, default):
    try: return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError): return default

def load_limits(path=None): return _load(path or ROOT / "configs/runner/limits.json", {})
def load_profiles(): return _load(ROOT / "configs/runner/profiles.json", {})
def registry_selections(): return sorted(load_registry_index(), key=int)

def physical_core_count(*, allow_ht=False):
    logical = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    if allow_ht: return logical
    for count in range(logical, 0, -1):
        try:
            select_physical_core_groups(count)
            return count
        except ValueError:
            continue
    return 1

def _strict(item, whole_second=False):
    strict, whole = item.ts_strict_increasing, item.ts_whole_seconds
    if strict is None or (whole_second and whole is None):
        strict, whole = _timestamp_flags(item.timestamps or (), item.time_unit)
    return strict and (not whole_second or whole)

def _hire_block(rows):
    if rows > 0:
        for power in range(23, -1, -1):
            block = 1 << power
            if rows % block == 0:
                return block
    return None

def _load_corad_models(model):
    """Return the deterministic CORAD model bank keyed by column count."""
    if isinstance(model, dict):
        return model
    if not model:
        return {}
    path = Path(model).expanduser()
    candidates = []
    if path.is_file():
        candidates = [path]
    elif path.is_dir():
        candidates = sorted([p for p in path.glob("*.bin") if p.is_file()] +
                           [p for p in path.glob("*/*.bin") if p.is_file()], key=lambda p: str(p))
    bank = {}
    for candidate in candidates:
        try:
            data = candidate.read_bytes()
            if len(data) < 16:
                continue
            magic, rows, columns, tricklet, atoms, nonzero = struct.unpack("<4sIHHHH", data[:16])
            if magic == b"CRD1" and columns >= 1:
                bank.setdefault(columns, (candidate.resolve(), tricklet))
        except (OSError, struct.error, ValueError):
            continue
    return bank

def check_compatibility(item: BenchItem, selection: str, *, only_v=False, model=None, limits=None, _corad_models=None):
    limits = limits or load_limits(); rule = limits.get("rules", {}).get(str(selection), {})
    params = {}
    is_tv = (not only_v) and item.layout in {"tv", "structured_tv"}
    if is_tv:
        allowed = set(limits.get("TV_CAPABLE_SELS") or DUAL_TIME_SELECTIONS) & set(DUAL_TIME_SELECTIONS)
        if str(selection) not in allowed:
            return False, "codec does not accept native time axis", params
    if str(selection) == "80":
        if not model:
            return False, "requires --model", params
        if item.dtype != "float64":
            return False, "CORAD requires float64", params
        if item.has_missing:
            return False, "CORAD does not accept missing values", params
        if not 1 <= item.columns <= 64:
            return False, "CORAD requires 1 <= columns <= 64", params
        if not 1 <= item.row_count <= 1_000_000:
            return False, "CORAD requires 1 <= rows <= 1000000", params
        if item.row_count * item.columns > 8_000_000:
            return False, "CORAD requires rows * columns <= 8000000", params
        bank = _corad_models if _corad_models is not None else _load_corad_models(model)
        if not bank:
            return False, "no valid CRD1 model found", params
        match = bank.get(item.columns)
        if match is None:
            return False, f"no CORAD model for {item.columns} columns", params
        model_path, tricklet = match
        if item.row_count < tricklet:
            return False, f"rows {item.row_count} < CORAD tricklet {tricklet}", params
        params["model"] = str(model_path)
        return True, "compatible", params
    mode = "tv" if is_tv else "only-v"
    for key in (item.size_tier, item.layout):
        if str(selection) in set(limits.get("quadratic_exclusion", {}).get(key, [])):
            return False, f"excluded as quadratic on {key}", params
    if rule.get("time_modes") and mode not in rule["time_modes"]: return False, "requires " + "/".join(rule["time_modes"]), params
    if rule.get("dtype") and item.dtype not in rule["dtype"]: return False, f"dtype {item.dtype} not in {rule['dtype']}", params
    if rule.get("ncols") and item.columns not in rule["ncols"]: return False, f"ncols {item.columns} not in {rule['ncols']}", params
    if rule.get("max_rows") and item.row_count > rule["max_rows"]: return False, f"rows {item.row_count} > {rule['max_rows']}", params
    if rule.get("min_rows") and item.row_count < rule["min_rows"]: return False, f"rows {item.row_count} < {rule['min_rows']}", params
    if rule.get("requires_model") and not model: return False, "requires --model", params
    if rule.get("strictly_increasing_timestamps") and not _strict(item): return False, "timestamps are not strictly increasing", params
    if rule.get("strictly_increasing_whole_second_timestamps") and not _strict(item, True): return False, "timestamps are not strictly increasing whole seconds", params
    if rule.get("tv_strict_increasing") and is_tv and not _strict(item): return False, "timestamps are not strictly increasing", params
    if str(selection) == "79":
        layout = rule.get("layouts", {"float32:2": {"pair_layout": "morton"}, "int64:1": {}, "float64:1": {}})
        key = f"{item.dtype}:{item.columns}"
        if key not in layout:
            return False, "ACD requires one int64 or float64 column, or two float32 columns", params
        params.update(layout[key])
    if str(selection) in {"81", "82"}:
        block = _hire_block(item.row_count)
        if block is None: return False, "no exact HIRE block_values divisor", params
        params["block_values"] = block
    if is_tv and rule.get("timestamp_dtype") and item.metadata and item.metadata.get("time_dtype") not in (None, rule["timestamp_dtype"]):
        return False, f"timestamp dtype must be {rule['timestamp_dtype']}", params
    return True, "compatible", params

def wave_category(item: BenchItem):
    meta = item.metadata or {}
    if item.layout in {"structured_tv", "tv"}:
        return "13_timestamped_tv"
    if item.layout == "3d_temporal_tensor":
        return "09_tensor_3d"
    if item.layout == "scientific_field":
        return "10_scientific_field"
    if item.layout == "missing" or item.pool == "missing_suite" or item.has_missing or str(meta.get("view", "")).endswith("missing"):
        return "12_missing_2d" if item.columns > 1 else "11_missing_1d"
    if item.size_tier == "S4_ultralong":
        return "08_values_2d_s4_ultralong" if item.columns > 1 else "07_values_1d_s4_ultralong"
    if item.size_tier == "S3_long":
        if item.columns <= 1:
            return "04_values_1d_s3_long"
        return "06_values_2d_wide_s3_long" if item.columns > 32 else "05_values_2d_narrow_s3_long"
    if item.columns <= 1:
        return "01_values_1d_s0_s2"
    return "03_values_2d_wide_s0_s2" if item.columns > 32 else "02_values_2d_narrow_s0_s2"


def _work_shape(item):
    if item.layout == "scientific_field" and item.field_shape and len(item.field_shape) == 2:
        return item.field_shape
    return item.row_count, max(item.columns, 1)


def _wide_groups(entries, limit):
    packed = []
    for item, cases in entries:
        fast = []
        for case in cases:
            if _work_shape(item)[1] >= 32 and case[0]["selection"] in HEAVY_WIDE_SELECTIONS:
                yield [(item, [case])]
            else:
                fast.append(case)
        if fast:
            packed.append((item, fast))
    for start in range(0, len(packed), limit):
        yield packed[start:start + limit]


def _estimated_work(group):
    work = 0
    for item, cases in group:
        rows, columns = _work_shape(item)
        work += rows * columns * sum(
            HEAVY_WIDE_WEIGHT if columns >= 32 and config["selection"] in HEAVY_WIDE_SELECTIONS else 1
            for config, _ in cases
        )
    return work


@dataclass
class BenchChunk:
    items: list[BenchItem]
    selections: list[str]
    cases: list[tuple[dict, dict]] = field(default_factory=list)
    estimated_ram_gb: float = 1.0
    force_subprocess: bool = False
    wave: str = "01_values_1d_s0_s2"
    index: int = 0
    rel_bounds: list[float] | None = None

@dataclass
class BenchPlan:
    items: list[BenchItem]
    chunks: list[BenchChunk]
    skipped: list[dict]
    profile: str
    execution_mode: str
    physical_core_budget: int
    limits: dict
    args: dict = field(default_factory=dict)
    rel_bounds: list[float] | None = None
    error_bounds: list[float] | None = None
    require_native_build: bool = False
    @property
    def waves(self): return len({c.wave for c in self.chunks})
    @property
    def cases(self): return sum(len(c.cases) for c in self.chunks)

def build_plan(items, *, profile="quick", selections=None, limits_path=None, only_v=False, main_first=False,
               size_tiers=None, max_files=None, max_procs=None, allow_ht=False, model=None,
               execution_mode=None, repetitions=None, rel_bounds=None, error_bounds=None, args=None,
               window_rows=None):
    if window_rows is not None:
        if type(window_rows) is not int or window_rows < 1:
            raise ValueError("window_rows must be a positive integer")
        if profile == "patched-compare":
            raise ValueError("--window-rows is not supported by the patched-compare profile")
    limits = load_limits(limits_path); profiles = load_profiles(); cfg = profiles.get(profile, profiles.get("quick", {}))
    corad_models = _load_corad_models(model) if model else None
    effective_rel_bounds = rel_bounds if rel_bounds is not None else (None if error_bounds is not None else cfg.get("rel_bounds"))
    execution_defaults = {key: cfg[key] for key in ("warmup", "cache_regime", "llc_bytes") if key in cfg}
    high_risk = set(limits.get("high_risk_subprocess", []))
    selections = [str(x) for x in (selections or registry_selections())]
    ordered = list(items)
    if only_v: ordered = [x for x in ordered if x.layout not in {"structured_tv", "tv"}]
    if size_tiers: ordered = [x for tier in size_tiers for x in ordered if x.size_tier == tier]
    if main_first: ordered.sort(key=lambda x: (0 if x.pool == "main" else 1, str(x.path)))
    if max_files: ordered = ordered[:max_files]
    skipped = []; by_wave = {name: [] for name in WAVE_LIMITS}
    for item in ordered:
        wave = wave_category(item); item_cases = []
        effective_rows = min(item.row_count, window_rows) if window_rows is not None else None
        window = replace(item, row_count=effective_rows) if effective_rows is not None else item
        for sel in selections:
            ok, reason, override = check_compatibility(window, sel, only_v=only_v, model=model, limits=limits, _corad_models=corad_models)
            if not ok:
                skipped.append({"path": str(item.path), "selection": sel, "reason": reason}); continue
            columns = list(item.columns_list or [f"value_{i + 1}" for i in range(item.columns)])
            input_spec = {"max_rows": effective_rows}
            if not item.manifest:
                source = {"path": str(item.dataset_path or item.path), "format": item.path.suffix.lower().lstrip("."), "dtype": item.dtype, "columns": columns}
                if item.path.suffix.lower() in {".csv", ".txt"}:
                    source["header"] = bool((item.metadata or {}).get("_columns"))
                    source["delimiter"] = "," if item.path.suffix.lower() == ".csv" else " "
                    source["decimal"] = "."
                if item.time_unit: source["time"] = {"column": columns[0] if columns else "timestamp", "unit": item.time_unit}
                input_spec["source"] = source
            cfg_case = {"selection": sel, "input": input_spec,
                        "delivery": {"time_mode": "tv" if item.layout in {"tv", "structured_tv"} else "only-v"},
                        "params": override, "repetitions": repetitions or cfg.get("repetitions", 1),
                        "execution": {"native_threads": 1, **execution_defaults}}
            for key in ("min_encode_ms", "min_decode_ms"):
                if key in cfg and cfg[key] > 0:
                    cfg_case[key] = cfg[key]
            labels = {"dataset_id": item.dataset_id or item.path.stem, "path": str(item.path), "dataset_path": str(item.dataset_path or item.path),
                      "manifest": str(item.manifest) if item.manifest else None, "columns": columns, "field_shape": list(item.field_shape) if item.field_shape else None,
                      "pool": item.pool, "size_tier": item.size_tier, "layout": item.layout, "dtype": item.dtype, "wave": wave}
            if effective_rows is not None:
                labels["window_rows"] = effective_rows
            item_cases.append((cfg_case, labels))
        if item_cases: by_wave[wave].append((window, item_cases))
    chunks = []
    max_workers = max_procs or cfg.get("max_procs") or physical_core_count(allow_ht=allow_ht)
    for wave, entries in by_wave.items():
        if not entries: continue
        limit = WAVE_LIMITS[wave]
        wide = any(_work_shape(item)[1] >= 32 for item, _ in entries)
        groups = (sorted(_wide_groups(entries, limit), key=_estimated_work, reverse=True) if wide else
                  (entries[start:start + limit] for start in range(0, len(entries), limit)))
        for group in groups:
            unique = [item for item, _ in group]
            cases = [case for _, item_cases in group for case in item_cases]
            est = max(0.25, sum(rows * columns * max(item.value_bytes, 1)
                                for item in unique for rows, columns in [_work_shape(item)]) / 1e9)
            wave_rel_bounds = None if error_bounds is not None else (rel_bounds if rel_bounds is not None else (
                cfg.get("missing_rel_bounds", effective_rel_bounds) if wave in {"11_missing_1d", "12_missing_2d"} else
                cfg.get("s4_ultralong_rel_bounds", effective_rel_bounds) if wave in {"07_values_1d_s4_ultralong", "08_values_2d_s4_ultralong"} else effective_rel_bounds))
            chunks.append(BenchChunk(unique, selections, cases, est, any(i.size_tier in high_risk or i.layout in high_risk for i in unique), wave, len(chunks), wave_rel_bounds))
    return BenchPlan(ordered, chunks, skipped, profile, execution_mode or cfg.get("execution_mode", "hybrid"),
                     min(max_workers, physical_core_count(allow_ht=allow_ht)), limits, args or {}, effective_rel_bounds, error_bounds, bool(cfg.get("require_native_build", False)))

def format_dry_run(plan: BenchPlan) -> str:
    reasons = {}
    for row in plan.skipped: reasons[row["reason"]] = reasons.get(row["reason"], 0) + 1
    lines = [f"profile: {plan.profile}", f"files: {len(plan.items)}", f"waves: {plan.waves}", f"chunks: {len(plan.chunks)}", f"estimated cases: {plan.cases}",
             f"execution mode: {plan.execution_mode}", f"physical core budget: {plan.physical_core_budget}", f"skipped: {len(plan.skipped)}"]
    if plan.rel_bounds is not None: lines.append(f"rel_bounds: {plan.rel_bounds}")
    timing = {}
    for key in ("warmup", "min_encode_ms", "min_decode_ms"):
        values = {case[0].get("execution", {}).get(key, case[0].get(key)) for chunk in plan.chunks for case in chunk.cases if case[0].get("execution", {}).get(key, case[0].get(key)) is not None}
        if values: timing[key] = next(iter(values))
    if timing: lines.append("timing: " + ", ".join(f"{key}={value}" for key, value in timing.items()))
    if reasons: lines.append("skip reasons: " + "; ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
    by_wave = {}
    for chunk in plan.chunks:
        entry = by_wave.setdefault(chunk.wave, {"files": set(), "chunks": 0, "cases": 0})
        entry["files"].update(str(item.path) for item in chunk.items)
        entry["chunks"] += 1
        entry["cases"] += len(chunk.cases)
    for wave in sorted(by_wave):
        entry = by_wave[wave]
        lines.append(f"{wave}: {len(entry['files'])} files, {entry['chunks']} chunks, {entry['cases']} cases")
    return "\n".join(lines)
