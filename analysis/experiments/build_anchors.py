"""Build deterministic anchor and CORAD holdout manifests."""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import random
from pathlib import Path

ROOTS = ("datasets_final", "datasets_final_scientific", "datasets_final_with_timestamp")
NON_TV = {"tv", "structured_tv", "scientific_field", "3d_temporal_tensor"}
LOGGER = logging.getLogger(__name__)

def _float(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None

def _bool(value):
    if isinstance(value, bool): return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}

def _read_json(path):
    try: return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError): return {}

def _load_rows(data_root):
    rows = []
    for root in ROOTS:
        manifest = data_root / root / "canonical_manifest.json"
        if not manifest.is_file(): continue
        doc = _read_json(manifest)
        for raw in doc.get("datasets", doc if isinstance(doc, list) else []):
            rel = raw.get("path") or raw.get("npy_path") or raw.get("csv_path")
            if not rel: continue
            path = (manifest.parent / rel).resolve()
            if path.is_file():
                row = dict(raw)
                row["path"] = str(path)
                row["manifest"] = str(manifest.resolve())
                row.setdefault("dataset_id", path.stem)
                row.setdefault("file_size_bytes", path.stat().st_size)
                row.setdefault("columns", [f"value_{i+1}" for i in range(int(row.get("column_count", 1)))])
                if isinstance(row["columns"], int): row["columns"] = [f"value_{i+1}" for i in range(row["columns"])]
                row.setdefault("row_count", 0)
                row.setdefault("dtype", "float64")
                row.setdefault("layout", "1d_values")
                row.setdefault("pool", "main")
                rows.append(row)
    return rows

def _enrich(rows, data_root, features_dir):
    catalog = data_root / "dataset_catalog.csv"
    by_id, by_rel = {}, {}
    if catalog.is_file():
        with catalog.open(newline="", encoding="utf-8") as f:
            for item in csv.DictReader(f):
                if item.get("dataset_id"): by_id[item["dataset_id"]] = item
                key = (item.get("publish_root"), item.get("relpath"))
                if all(key): by_rel[key] = item
    features = {}
    feature_path = (features_dir / "all_multivariate.csv") if features_dir else None
    if feature_path and feature_path.is_file():
        with feature_path.open(newline="", encoding="utf-8") as f:
            for item in csv.DictReader(f):
                if item.get("dataset_id"): features[item["dataset_id"]] = item
    for row in rows:
        extra = by_id.get(row.get("dataset_id"))
        if extra is None:
            extra = by_rel.get((row.get("publish_root"), row.get("relpath")), {})
        for key in ("open_reproducible_core", "domain", "subdomain", "split_group", "view_type", "file_size_bytes"):
            if row.get(key) in (None, "", []):
                value = extra.get(key)
                if value not in (None, ""):
                    row[key] = _bool(value) if key == "open_reproducible_core" else (int(value) if key == "file_size_bytes" and str(value).isdigit() else value)
        feat = features.get(row.get("dataset_id"), {})
        for key in ("diff_col_corr_mean", "col_abs_corr_mean"):
            value = _float(feat.get(key))
            if value is not None: row[key] = value
        row["open_reproducible_core"] = _bool(row.get("open_reproducible_core", False))
        row["file_size_bytes"] = int(row.get("file_size_bytes") or Path(row["path"]).stat().st_size)
        row["columns_count"] = len(row.get("columns", [])) if isinstance(row.get("columns"), list) else int(row.get("columns", 1))
        row["row_count"] = int(row.get("row_count") or 0)
    return rows

def _eligible(rows, max_mb):
    limit = max_mb * 1024 * 1024
    return [r for r in rows if r.get("pool") != "missing_suite" and r.get("layout") not in {"missing", "missing_1d", "missing_2d"} and int(r.get("file_size_bytes", 0)) <= limit]

def _choose(pool, selected, rng, limit=None):
    pool = [r for r in pool if r["path"] not in selected]
    pool.sort(key=lambda r: (str(r.get("dataset_id", "")), str(r["path"])))
    rng.shuffle(pool)
    pool.sort(key=lambda r: (0 if r.get("open_reproducible_core") else 1, r.get("split_group") in selected, str(r.get("dataset_id", ""))))
    return pool[:limit] if limit is not None else pool

def _add(pool, selected, rng, target):
    if len(selected) >= target: return
    for row in _choose(pool, {r["path"] for r in selected} | {r.get("split_group") for r in selected}, rng):
        selected.append(row)
        if len(selected) >= target: break

def _coupling(row):
    for key in ("diff_col_corr_mean", "mean_abs_col_corr", "col_abs_corr_mean"):
        value = _float(row.get(key))
        if value is not None: return value
    return None

def _write_lines(path, rows):
    values = sorted({str(r["path"]) for r in rows})
    path.write_text("".join(v + "\n" for v in values), encoding="utf-8")
    return values

def build_anchors(data_root, features_dir=None, output_dir=None, target_count=140, rd_count=72,
                  max_anchor_mb=350.0, corad_cols=(1, 2, 3, 4, 5, 8, 9), seed=42):
    data_root, output_dir = Path(data_root).resolve(), Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = _enrich(_load_rows(data_root), data_root, Path(features_dir).resolve() if features_dir else None)
    pool = _eligible(rows, max_anchor_mb)
    rng = random.Random(seed)
    selected = []
    # Mandatory strata are covered deterministically when budget permits.
    for key in ("subdomain", "domain", "dtype", "size_tier", "layout"):
        for value in sorted({r.get(key) for r in pool if r.get(key) not in (None, "")}):
            candidates = [r for r in pool if r.get(key) == value]
            if candidates and len(selected) < target_count:
                pick = _choose(candidates, {r["path"] for r in selected}, rng, 1)
                if pick: selected.extend(pick)
    for predicate, count in [
        (lambda r: r.get("layout") not in NON_TV and int(r.get("file_size_bytes", 0)) < 4*1024*1024, 16),
        (lambda r: r.get("layout") not in NON_TV and 48*1024*1024 <= int(r.get("file_size_bytes", 0)) <= max_anchor_mb*1024*1024, 10),
    ]:
        _add([r for r in pool if predicate(r)], selected, rng, min(target_count, len(selected)+count))
    for regime in ("low", "mid", "high"):
        def pred(r, regime=regime):
            c = _coupling(r)
            return r.get("layout") not in NON_TV and int(r.get("columns_count", 1)) >= 2 and c is not None and ((regime == "low" and c < .2) or (regime == "mid" and .2 <= c < .6) or (regime == "high" and c >= .6))
        _add([r for r in pool if pred(r)], selected, rng, min(target_count, len(selected)+3))
    _add([r for r in pool if r.get("layout") not in NON_TV and int(r.get("columns_count", 1)) >= 16], selected, rng, min(target_count, len(selected)+3))
    while len(selected) < min(target_count, len(pool)):
        groups = {}
        for row in pool:
            if row["path"] not in {x["path"] for x in selected}:
                groups.setdefault((row.get("domain"), row.get("size_tier"), row.get("dtype")), []).append(row)
        if not groups: break
        progressed = False
        for key in sorted(groups, key=str):
            pick = _choose(groups[key], {x["path"] for x in selected}, rng, 1)
            if pick: selected.extend(pick); progressed = True
            if len(selected) >= target_count: break
        if not progressed: break
    selected = selected[:target_count]
    manifest = {"schema": "tscb-anchors-v1", "seed": seed, "datasets": selected}
    (output_dir / "anchors_manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    anchor_paths = {r["path"] for r in selected}
    rd_pool = [r for r in selected if r.get("layout") not in NON_TV and r["file_size_bytes"] <= 32 * 1024 * 1024]
    rd_limit = min(rd_count, max(0, len(anchor_paths) - 1), len(rd_pool))
    rd_rng = random.Random(seed)
    rd = []
    for subdomain in sorted({r["subdomain"] for r in rd_pool if r.get("subdomain")}):
        _add([r for r in rd_pool if r.get("subdomain") == subdomain], rd, rd_rng,
             min(rd_limit, len(rd) + 1))
    rd_seen = {r["path"] for r in rd}
    rd_groups = {}
    for row in rd_pool:
        if row["path"] not in rd_seen:
            rd_groups.setdefault((row.get("domain"), row.get("dtype"), row.get("layout")), []).append(row)
    buckets = [iter(_choose(rd_groups[key], set(), rd_rng)) for key in sorted(rd_groups, key=str)]
    while len(rd) < rd_limit and buckets:
        remaining = []
        for bucket in buckets:
            pick = next(bucket, None)
            if pick is not None:
                rd.append(pick)
                remaining.append(bucket)
                if len(rd) == rd_limit:
                    break
        buckets = remaining

    def subdomains(items):
        return {r["subdomain"] for r in items if r.get("subdomain")}

    missing_subdomains = []
    eligible, anchored, rd_eligible = map(subdomains, (pool, selected, rd_pool))
    for subdomain in sorted(subdomains(rows) - subdomains(rd)):
        if subdomain not in eligible:
            reason = "no_eligible_anchor_input"
        elif subdomain not in anchored:
            reason = "not_selected_in_anchors_manifest"
        elif subdomain not in rd_eligible:
            reason = "no_non_tv_anchor_at_most_32_mib"
        else:
            reason = "rd_selection_limit"
        missing_subdomains.append({"subdomain": subdomain, "reason": reason})
    (output_dir / "anchors_subset_rd.json").write_text(json.dumps({"schema":"tscb-anchors-rd-v1","seed":seed,"datasets":rd}, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    def chosen_or_supp(pred, minimum=6):
        current = [r for r in selected if pred(r)]
        if len(current) < minimum:
            current += _choose([r for r in pool if pred(r)], {r["path"] for r in current},
                               random.Random(seed), limit=minimum - len(current))
        return current
    lists = {
        "anchors_2d.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and int(r.get("columns_count",1)) >= 2),
        "anchors_large_mt.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and 32*1024*1024 <= int(r.get("file_size_bytes",0)) <= max_anchor_mb*1024*1024),
        "anchors_2d_wide.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and int(r.get("columns_count",1)) >= 16),
        "anchors_stream_4_16mb.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and 4*1024*1024 <= int(r.get("file_size_bytes",0)) <= 16*1024*1024),
        "anchors_simd.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and .5*1024*1024 <= int(r.get("file_size_bytes",0)) <= 16*1024*1024 and r.get("dtype") in {"float64","float32","int64"}),
        "anchors_block.txt": chosen_or_supp(lambda r: r.get("layout") not in NON_TV and int(r.get("row_count",0)) >= 262144),
    }
    phase4_counts = {name: len(_write_lines(output_dir / name, items)) for name, items in lists.items()}
    evaluation_paths = anchor_paths | {r["path"] for r in rd}
    evaluation_paths.update(r["path"] for items in lists.values() for r in items)
    anchor_groups = {r.get("split_group") for r in rows if r["path"] in evaluation_paths}
    config_dir = output_dir / "corad_train_configs"
    config_dir.mkdir(exist_ok=True)
    train_manifest = []
    for k in corad_cols:
        candidates = [r for r in pool
                      if r["path"] not in evaluation_paths and r.get("split_group")
                      and r["split_group"] not in anchor_groups and r.get("layout") not in NON_TV
                      and r.get("dtype") == "float64" and not r.get("has_missing")
                      and r["columns_count"] == k and 400 <= r["row_count"] <= 1_000_000
                      and r["row_count"] * k <= 8_000_000]
        cfg_path = config_dir / f"corad_train_k{k}.json"
        if not candidates:
            LOGGER.warning("Skipping CORAD training for %d columns: no eligible dataset outside evaluation split groups", k)
            cfg_path.unlink(missing_ok=True)
            continue
        row = min(candidates, key=lambda r: (not r["open_reproducible_core"],
                  not (2000 <= r["row_count"] <= 65536), str(r.get("dataset_id"))))
        rows_n = row["row_count"]
        max_rows = min(rows_n, 16384)
        tricklet = min(40, max(4, max_rows // 8), max_rows)
        atoms = min(128, max(16, max_rows // tricklet))
        cfg = {"selection": 80, "input": {"source": {"path": row["path"],
               "format": Path(row["path"]).suffix.lower().lstrip("."), "dtype": "float64",
               "columns": row["columns"] or [f"value_{i+1}" for i in range(k)]}, "max_rows": max_rows},
               "params": {"nonzero": min(4, tricklet, atoms)},
               "training": {"tricklet": tricklet, "atoms": atoms, "solver": 0, "max_iter": 10, "seed": seed,
                            "solver_max_iter": 5000, "solver_tolerance": 1e-6}}
        cfg_path.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        train_manifest.append({"columns": k, "config_path": str(cfg_path.resolve()), "dataset_id": row.get("dataset_id"),
                               "path": row["path"], "split_group": row["split_group"], "split_group_disjoint": True,
                               "row_count": rows_n, "tricklet": tricklet, "atoms": atoms,
                               "recommended_output": f"corad_models/cols_{k}"})
    (output_dir / "corad_train_manifest.json").write_text(json.dumps({"schema":"tscb-corad-train-v1","seed":seed,"datasets":train_manifest}, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    coupling = {"low":0,"mid":0,"high":0}
    for r in selected:
        c = _coupling(r)
        if c is not None: coupling["low" if c < .2 else "mid" if c < .6 else "high"] += 1
    summary = {
        "anchors": len(selected), "rd_subset": len(rd),
        "rd_is_strict_subset": {r["path"] for r in rd} < anchor_paths,
        "missing_subdomains": missing_subdomains, "phase4": phase4_counts,
        "covered_domains": sorted({r["domain"] for r in selected if r.get("domain")}),
        "covered_subdomains": sorted(anchored),
        "covered_dtypes": sorted({r["dtype"] for r in selected if r.get("dtype")}),
        "covered_size_tiers": sorted({r["size_tier"] for r in selected if r.get("size_tier")}),
        "covered_layouts": sorted({r["layout"] for r in selected if r.get("layout")}),
        "hot_cache_count": sum(r["file_size_bytes"] < 4 * 1024 * 1024 for r in selected),
        "cold_cache_count": sum(48 * 1024 * 1024 <= r["file_size_bytes"] <= max_anchor_mb * 1024 * 1024
                                for r in selected),
        "coupling_regime_counts": coupling,
        "open_reproducible_core_ratio": sum(r["open_reproducible_core"] for r in selected) / len(selected) if selected else 0,
        "corad_holdout_disjoint": len(train_manifest), "corad_holdout_count": len(train_manifest),
    }
    (output_dir / "anchors_summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True)+"\n", encoding="utf-8")
    return manifest

def main(argv=None):
    p=argparse.ArgumentParser()
    p.add_argument("--data-root",required=True,type=Path); p.add_argument("--features-dir",type=Path); p.add_argument("--output-dir",required=True,type=Path); p.add_argument("--target-count",type=int,default=140); p.add_argument("--rd-count",type=int,default=72); p.add_argument("--max-anchor-mb",type=float,default=350.0); p.add_argument("--corad-cols",nargs="+",type=int,default=[1,2,3,4,5,8,9]); p.add_argument("--seed",type=int,default=42)
    a=p.parse_args(argv); build_anchors(a.data_root,a.features_dir,a.output_dir,a.target_count,a.rd_count,a.max_anchor_mb,a.corad_cols,a.seed); return 0
if __name__ == "__main__": raise SystemExit(main())
