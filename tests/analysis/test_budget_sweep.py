import gzip
import json

import numpy as np
import pandas as pd

from analysis.experiments.budget_sweep import main


def test_budget_sweep(tmp_path):
    source = tmp_path / "smooth.npy"
    np.save(source, np.sin(np.linspace(0, 8, 256)) + np.linspace(0, 1, 256))
    output = tmp_path / "out"
    expected = ("52", "53", "56", "61", "66", "72", "90")
    assert main(["--input", str(source), "--selections", *expected, "--max-rows", "256", "--output-dir", str(output)]) == 0
    csv = output / "budget_sweep.csv.gz"
    summary = output / "budget_sweep_summary.json"
    assert csv.is_file() and summary.is_file()
    frame = pd.read_csv(gzip.open(csv, "rt"))
    passed = frame[frame.status.isin(["passed", "ok"])]
    assert set(expected) <= set(passed.selection.astype(str))
    assert all(passed[passed.selection.astype(str) == selection].sweep_value.nunique() > 1 for selection in expected)
    dwt_hard = passed[passed.selection.astype(str) == "56"]
    assert dwt_hard["sweep_abs_epsilon"].gt(0).all()
    fpzip = passed[passed.selection.astype(str) == "90"]
    assert bool(fpzip.loc[fpzip.sweep_value == 0, "recovery_exact"].iloc[0])
    lossy = fpzip[fpzip.sweep_value == 16]
    assert not lossy.empty and (lossy.max_abs_error.gt(0).any() or (~lossy.recovery_exact.astype(bool)).any())
    assert json.loads(summary.read_text())["passed"] == len(passed)


def test_budget_sweep_common_window_from_manifest(tmp_path):
    source = tmp_path / "smooth.npy"
    np.save(source, np.sin(np.linspace(0, 8, 292)))
    manifest = tmp_path / "canonical_manifest.json"
    manifest.write_text(json.dumps({"datasets": [{
        "path": source.name, "dataset_id": "smooth", "observation_id": "smooth", "split_group": "smooth",
        "representation": "v", "view": "natural_continuous", "source_dtype": "float64", "dtype": "float64",
        "layout": "1d_values", "format": "npy", "numeric_origin": "float", "columns": ["signal"],
        "missing_rule": {"kind": "none"}, "row_count": 292, "has_missing": False,
    }]}))
    output = tmp_path / "out"
    assert main(["--manifest", str(manifest), "--selections", "52", "56", "90", "41",
                 "--window-rows", "5000", "--max-rows", "64", "--output-dir", str(output)]) == 0
    rows = pd.read_csv(output / "budget_sweep.csv.gz")
    assert set(rows.selection.astype(str)) == {"52", "56", "90"}
    assert rows.status.eq("passed").all(), rows.get("error")
    assert rows.window_start.eq(0).all() and rows.window_rows.eq(292).all() and rows.window_columns.eq(1).all()
    assert rows.column.eq("signal").all() and rows.manifest.eq(str(manifest)).all()
    assert rows.loc[rows.selection == 56, "sweep_abs_epsilon"].gt(0).all()
