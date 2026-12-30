import csv
import json
from pathlib import Path

import numpy as np

from analysis.experiments.build_anchors import build_anchors
from tscb.bench.discover import discover


def test_build_anchors_is_deterministic_and_writes_disjoint_holdouts(tmp_path, caplog):
    root = tmp_path / "data"
    suites = {
        "datasets_final": [
            ("a", "d1", "s1", 1, 800, "anchor_a"),
            ("aa_anchor_view", "d3", "s3", 1, 4000, "anchor_a"),
            ("phase4", "d4", "s4", 2, 1200, "phase4"),
        ],
        "datasets_final_scientific": [
            ("b", "d2", "s2", 2, 1200, "anchor_b"),
            ("ab_phase4_view", "d5", "s5", 1, 4000, "phase4"),
        ],
        "datasets_final_with_timestamp": [("hold1", "d6", "s6", 1, 4000, "holdout")],
    }
    entries = []
    for suite, specs in suites.items():
        directory = root / suite
        directory.mkdir(parents=True)
        rows = []
        for name, domain, subdomain, cols, count, split_group in specs:
            path = directory / f"{name}.npy"
            values = np.arange(count * cols, dtype="float64")
            np.save(path, values.reshape(count, cols) if cols > 1 else values)
            rows.append({"dataset_id": name, "path": path.name, "domain": domain, "subdomain": subdomain,
                         "dtype": "float64", "size_tier": "S0", "layout": "1d_values" if cols == 1 else "2d_values",
                         "columns": [f"v{i}" for i in range(cols)], "row_count": count,
                         "file_size_bytes": path.stat().st_size, "has_missing": False, "split_group": split_group})
        (directory / "canonical_manifest.json").write_text(json.dumps({"datasets": rows}), encoding="utf-8")
        entries.extend(rows)
    catalog_fields = ["dataset_id", "open_reproducible_core", "domain", "subdomain", "split_group"]
    with (root / "dataset_catalog.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=catalog_fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows({**entry, "open_reproducible_core": "true"} for entry in entries)
    features = root / "features"
    features.mkdir()
    (features / "all_multivariate.csv").write_text("dataset_id,diff_col_corr_mean,col_abs_corr_mean\nb,0.7,0.7\n")

    out1, out2 = tmp_path / "o1", tmp_path / "o2"
    for output in (out1, out2):
        build_anchors(root, features, output, target_count=2, rd_count=3, corad_cols=[1, 2], seed=42)
    assert (out1 / "anchors_manifest.json").read_bytes() == (out2 / "anchors_manifest.json").read_bytes()
    assert (out1 / "anchors_subset_rd.json").read_bytes() == (out2 / "anchors_subset_rd.json").read_bytes()
    found = discover([out1 / "anchors_manifest.json"])
    assert len(found) == 2 and found[0].dataset_id
    manifest = json.loads((out1 / "anchors_manifest.json").read_text())["datasets"]
    rd = json.loads((out1 / "anchors_subset_rd.json").read_text())["datasets"]
    summary = json.loads((out1 / "anchors_summary.json").read_text())
    anchor_paths = {r["path"] for r in manifest}
    assert rd and {r["path"] for r in rd} < anchor_paths
    assert summary["rd_is_strict_subset"] is True
    assert {r["subdomain"]: r["reason"] for r in summary["missing_subdomains"]} == {
        "s2": "rd_selection_limit", **dict.fromkeys(("s3", "s4", "s5", "s6"), "not_selected_in_anchors_manifest")}

    phase4_paths = set()
    for name in ("anchors_2d.txt", "anchors_large_mt.txt", "anchors_2d_wide.txt",
                 "anchors_stream_4_16mb.txt", "anchors_simd.txt", "anchors_block.txt"):
        paths = (out1 / name).read_text().splitlines()
        assert all(Path(path).is_absolute() for path in paths)
        phase4_paths.update(paths)
    phase4_supplement = str(root / "datasets_final" / "phase4.npy")
    assert phase4_supplement in phase4_paths - anchor_paths
    split_groups = {entry["dataset_id"]: entry["split_group"] for entry in entries}
    evaluation_paths = anchor_paths | phase4_paths
    evaluation_groups = {split_groups[Path(path).stem] for path in evaluation_paths}

    train = json.loads((out1 / "corad_train_manifest.json").read_text())
    holdout, = train["datasets"]
    assert holdout["columns"] == 1 and holdout["dataset_id"] == "hold1"
    assert holdout["split_group_disjoint"] is True
    assert holdout["split_group"] not in evaluation_groups
    assert holdout["path"] not in evaluation_paths
    cfg = json.loads(Path(holdout["config_path"]).read_text())
    assert cfg["selection"] == 80 and cfg["training"]["tricklet"] >= 4
    assert cfg["training"]["solver"] == 0
    assert cfg["training"]["solver_max_iter"] == 5000
    assert cfg["training"]["solver_tolerance"] == 1e-6
    assert not (out1 / "corad_train_configs/corad_train_k2.json").exists()
    assert "Skipping CORAD training for 2 columns" in caplog.text


def test_specialized_list_supplements_only_to_minimum(tmp_path):
    data_root = tmp_path / "data"
    suite = data_root / "datasets_final"
    suite.mkdir(parents=True)
    rows = []
    for index in range(9):
        path = suite / f"series_{index}.npy"
        np.save(path, np.ones((512, 2)))
        rows.append({"path": path.name, "domain": "d", "subdomain": "s", "layout": "2d_values",
                     "columns": ["x", "y"], "row_count": 512, "split_group": path.stem})
    (suite / "canonical_manifest.json").write_text(json.dumps({"datasets": rows}))
    output = tmp_path / "anchors"
    build_anchors(data_root, output_dir=output, target_count=1, corad_cols=[2])
    selected, = json.loads((output / "anchors_manifest.json").read_text())["datasets"]
    paths = (output / "anchors_2d.txt").read_text().splitlines()
    assert len(paths) == len(set(paths)) == 6
    assert selected["path"] in paths
    train, = json.loads((output / "corad_train_manifest.json").read_text())["datasets"]
    assert train["path"] not in paths
    assert train["split_group_disjoint"] is True
