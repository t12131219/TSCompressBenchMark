from __future__ import annotations

import csv
import gzip
import json
from pathlib import Path

import numpy as np

from tscb.bench.features import extract_features_batch
from tscb.bench.join import join_bench_with_features
from tscb.cli import main


def _read(path):
    opener = gzip.open if str(path).endswith(".gz") else open
    with opener(path, "rt", newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def test_extract_custom_inputs_and_dry_run(tmp_path):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    np.save(inputs / "tiny1d.npy", np.arange(2048, dtype=np.float64))
    (inputs / "pair2d.csv").write_text("left,right\n1,2\n2,3\n3,4\n", encoding="utf-8")
    output = tmp_path / "features"

    preview = extract_features_batch([inputs], output, workers=1, dry_run=True)
    assert preview["status"] == "dry_run"
    assert preview["files"] == 2
    manifest = extract_features_batch([inputs], output, workers=1)
    assert manifest["status"] == "passed"
    assert (output / "univariate.csv.gz").is_file()
    assert (output / "multivariate.csv.gz").is_file()
    assert json.loads((output / "feature_manifest.json").read_text())["files_succeeded"] == 2
    rows = _read(output / "univariate.csv.gz")
    assert {row["dataset_id"] for row in rows} == {"tiny1d", "pair2d"}


def test_join_new_and_legacy_feature_tables(tmp_path):
    bench = tmp_path / "bench"
    bench.mkdir()
    with gzip.open(bench / "wave.csv.gz", "wt", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["dataset_id", "column", "beta_mean"])
        writer.writeheader()
        writer.writerow({"dataset_id": "tiny1d", "column": "value_1", "beta_mean": "bench-value"})
    features = tmp_path / "features"
    features.mkdir()
    for name, fields, row in (
        ("univariate.csv.gz", ["dataset_id", "column", "beta_mean", "acf1"], {"dataset_id": "tiny1d", "column": "value_1", "beta_mean": "1", "acf1": "2"}),
        ("multivariate.csv.gz", ["dataset_id", "col_corr_mean"], {"dataset_id": "tiny1d", "col_corr_mean": "3"}),
    ):
        with gzip.open(features / name, "wt", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader(); writer.writerow(row)
    joined = tmp_path / "joined"
    summary = join_bench_with_features(bench, features, joined)
    assert summary["total_rows"] == 1 and summary["match_rate"] == 1.0
    row = _read(joined / "wave.csv.gz")[0]
    assert row["beta_mean"] == "bench-value" and row["acf1"] == "2" and row["col_corr_mean"] == "3"
    assert (joined / "join_summary.json").is_file()

    legacy = tmp_path / "legacy"
    legacy.mkdir()
    for source, target in ((features / "univariate.csv.gz", legacy / "all_univariate.csv"), (features / "multivariate.csv.gz", legacy / "all_multivariate.csv")):
        rows = _read(source)
        with target.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(rows)
    legacy_summary = join_bench_with_features(bench, legacy, tmp_path / "legacy-joined")
    assert legacy_summary["total_rows"] == 1 and legacy_summary["match_rate"] == 1.0


def test_cli_feature_and_join_help(capsys):
    for command in (("features", "--help"), ("join", "--help")):
        try:
            main(command)
        except SystemExit as exc:
            assert exc.code == 0
        assert command[0] in capsys.readouterr().out
