import csv, json
from pathlib import Path
import numpy as np
from analysis.experiments.build_anchors import build_anchors
from tscb.bench.discover import discover

def test_build_anchors_is_deterministic_and_writes_holdouts(tmp_path):
    root = tmp_path / "data"
    entries = []
    specs = [("a", "datasets_final", "d1", "s1", 1, 800, "float64", "S0"),
             ("b", "datasets_final_scientific", "d2", "s2", 2, 1200, "float64", "S1"),
             ("hold1", "datasets_final_with_timestamp", "d3", "s3", 1, 4000, "float64", "S-hold"),
             ("hold2", "datasets_final", "d4", "s4", 2, 4000, "float64", "S-hold2")]
    for name, suite, domain, subdomain, cols, rows, dtype, tier in specs:
        d = root / suite; d.mkdir(parents=True, exist_ok=True)
        path = d / f"{name}.npy"; np.save(path, np.arange(rows * cols, dtype=dtype).reshape(rows, cols) if cols > 1 else np.arange(rows, dtype=dtype))
        entries.append((name, suite, domain, subdomain, cols, rows, dtype, tier, path.stat().st_size))
    for suite in ("datasets_final", "datasets_final_scientific", "datasets_final_with_timestamp"):
        d = root / suite; d.mkdir(parents=True, exist_ok=True)
        rows = [e for e in entries if e[1] == suite]
        (d / "canonical_manifest.json").write_text(json.dumps({"datasets":[{"dataset_id":e[0],"path":Path(e[8] and e[0]+".npy").name,"domain":e[2],"subdomain":e[3],"dtype":e[6],"size_tier":e[7],"layout":"1d_values" if e[4]==1 else "2d_values","columns":[f"v{i}" for i in range(e[4])],"row_count":e[5],"file_size_bytes":e[8],"has_missing":False,"split_group":e[0]} for e in rows]}), encoding="utf-8")
    with (root / "dataset_catalog.csv").open("w", newline="") as f:
        w=csv.DictWriter(f, fieldnames=["dataset_id","open_reproducible_core","domain","subdomain","split_group"]); w.writeheader(); w.writerows({"dataset_id":e[0],"open_reproducible_core":"true","domain":e[2],"subdomain":e[3],"split_group":e[0]} for e in entries)
    features = root / "features"; features.mkdir(); (features / "all_multivariate.csv").write_text("dataset_id,diff_col_corr_mean,col_abs_corr_mean\nb,0.7,0.7\n")
    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    build_anchors(root, features, out1, target_count=2, rd_count=3, corad_cols=[1], seed=42)
    build_anchors(root, features, out2, target_count=2, rd_count=3, corad_cols=[1], seed=42)
    assert (out1 / "anchors_manifest.json").read_bytes() == (out2 / "anchors_manifest.json").read_bytes()
    found = discover([out1 / "anchors_manifest.json"]); assert len(found) == 2 and found[0].dataset_id
    for name in ("anchors_2d.txt","anchors_large_mt.txt","anchors_2d_wide.txt","anchors_stream_4_16mb.txt","anchors_simd.txt","anchors_block.txt"):
        assert (out1 / name).is_file()
        assert all(Path(x.strip()).is_absolute() for x in (out1 / name).read_text().splitlines())
    train = json.loads((out1 / "corad_train_manifest.json").read_text())
    assert all(x["split_group_disjoint"] for x in train["datasets"])
    for x in train["datasets"]:
        cfg=json.loads(Path(x["config_path"]).read_text()); assert cfg["selection"] == 80 and cfg["training"]["tricklet"] >= 4
