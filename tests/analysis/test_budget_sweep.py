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
