import inspect
import json
import os
from pathlib import Path

import pandas as pd
import pytest

from analysis.pipeline import ROOT
from analysis.experiments import multivariate_compare, run_corpus, simd_ablation, thread_scaling
from analysis.experiments.block_sensitivity import run_block_sensitivity
from analysis.experiments.run_ablation import run_ablation
from analysis.features import extract_from_file
from analysis.instrumentation import affinity, format_affinity, parse_affinity_spec, select_physical_cores


FIXTURES = ROOT / "datasets/codec-input-fixtures-v2"
SINGLE = FIXTURES / "float64-1var-clean-05mb.csv"
MULTI = FIXTURES / "float64-4var-clean-05mb.csv"


def _args(dataset, out, selection):
    return ["--datasets", str(dataset), "--output-dir", str(out), "--selections", str(selection), "--max-rows", "128"]


def _record(row):
    return json.loads((Path(row.run_dir) / "records.json").read_text())


def test_physical_cores_respect_affinity_socket_and_smt(tmp_path, monkeypatch):
    monkeypatch.setattr(affinity, "_CPU_SYSFS", tmp_path)
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {1, 3, 5, 7})
    for cpu, socket, core in [(0, 0, 0), (1, 0, 0), (3, 0, 0), (5, 0, 2), (7, 1, 0)]:
        topology = tmp_path / f"cpu{cpu}" / "topology"
        topology.mkdir(parents=True)
        (topology / "physical_package_id").write_text(str(socket))
        (topology / "core_id").write_text(str(core))
    assert select_physical_cores(2) == (1, 5)
    assert select_physical_cores(1, socket=1) == (7,)
    with pytest.raises(ValueError, match="fewer than 3"):
        select_physical_cores(3)
    (tmp_path / "cpu1/topology/core_id").unlink()
    assert select_physical_cores(3) == (1, 3, 5)


@pytest.mark.parametrize("spec, cpus", [(None, None), ("0", (0,)), ("0,2,4", (0, 2, 4)), ("0-3", (0, 1, 2, 3))])
def test_affinity_formats(spec, cpus):
    assert parse_affinity_spec(spec) == cpus
    assert format_affinity(cpus) == spec


@pytest.mark.parametrize("entry_point", [run_corpus.run_corpus, run_ablation, run_block_sensitivity,
                                         simd_ablation.run_simd_ablation, thread_scaling.run_thread_scaling,
                                         multivariate_compare.run_multivariate_compare])
def test_default_workers(entry_point):
    assert inspect.signature(entry_point).parameters["workers"].default == 1


def test_strict_timing_policy(tmp_path):
    args = _args(SINGLE, tmp_path, 9)
    with pytest.raises(ValueError, match="workers 1"):
        run_corpus.main(args + ["--strict-timing", "--workers", "2"])
    with pytest.raises(ValueError, match="five repetitions"):
        run_corpus.main(args + ["--strict-timing", "--repetitions", "4"])
    rows = run_corpus.main(args + ["--strict-timing", "--backend", "scalar", "--layout-simd", "scalar"])
    row, = rows.itertuples()
    assert row.status == "ok", rows.get("error")
    record = _record(row)
    assert record["repetitions"] == 5
    assert record["execution"]["backend"] == "scalar-unfused"
    assert record["execution"]["layout_simd_requested"] == "scalar"
    assert record["execution"]["cpu_budget"] == 1
    assert row.cpu_affinity == format_affinity(select_physical_cores(1))


def test_audit_and_resume_under_changed_execution_policy(tmp_path):
    cores = (0,) if 0 in os.sched_getaffinity(0) else select_physical_cores(1)
    cases = run_corpus.build_v_case_matrix([9, 10], [SINGLE], max_rows=128)
    run_dirs = []
    for workers, directory, variant, valid in [(1, "build", "native", True), (2, "build", "native", False),
                                               (1, "build-instrument", "instrumented", False)]:
        rows = run_corpus.run_corpus(cases, tmp_path, workers=workers, cpu_affinity=cores,
                                     build_dir=ROOT / directory)
        assert set(rows.status) == {"ok"}, rows.get("error")
        assert set(rows.external_concurrency) == {workers}
        assert set(rows.timing_valid) == {valid}
        assert set(rows.build_variant) == {variant}
        assert set(rows.cpu_affinity) == {format_affinity(cores)}
        for row in rows.itertuples():
            assert _record(row)["execution"]["cpu_budget"] == 1
        run_dirs.extend(rows.run_dir)
    assert len(set(run_dirs)) == 6


def test_simd_ablation(tmp_path):
    rows = simd_ablation.main(_args(SINGLE, tmp_path, 9))
    assert set(rows.status) == {"passed"}, rows.get("error")
    assert set(rows.requested_backend) == {"scalar-unfused", "falp-avx2"}
    assert rows.cpu_affinity.nunique() == 1 and rows.timing_valid.all()
    scalar, simd = rows.itertuples()
    assert simd.decode_speedup == pytest.approx(simd.decode_bytes_per_second / scalar.decode_bytes_per_second)
    assert simd.cr_delta == pytest.approx(0)
    assert len(pd.read_csv(tmp_path / "simd_ablation.csv")) == 2


def test_corpus_multivariate_features_exclude_integer_missing_values(tmp_path):
    dataset = FIXTURES / "int64-4var-missing-05mb.npy"
    rows = run_corpus.main(_args(dataset, tmp_path, 31) + ["--delivery-columns", "joint", "--error-bounds"])
    row, = rows.itertuples()
    assert row.status == "ok", rows.get("error")
    assert row.delivery_columns == "joint"
    expected = extract_from_file(dataset, max_rows=128)["multivariate"]
    assert row.col_corr_mean == pytest.approx(expected["col_corr_mean"])
    assert row.pca_pc1_ratio == pytest.approx(expected["pca_pc1_ratio"])


def test_thread_scaling_rejects_non_native_selection(tmp_path):
    with pytest.raises(ValueError, match="do not support native threading"):
        thread_scaling.main(_args(SINGLE, tmp_path, 9) + ["--threads", "1", "2"])


@pytest.mark.parametrize("mode, dataset, selection", [("native", SINGLE, 31), ("external-workers", MULTI, 9)])
def test_thread_scaling(tmp_path, mode, dataset, selection):
    rows = thread_scaling.main(_args(dataset, tmp_path, selection) + ["--threads", "1", "2", "--mode", mode])
    assert set(rows.status) == {"passed"}, rows.get("error")
    assert list(rows.cpu_budget) == [1, 2]
    assert rows.timing_valid.all()
    single, dual = rows.itertuples()
    assert single.speedup_vs_t1 == 1
    assert dual.speedup_vs_t1 == pytest.approx(single.wall_ns / dual.wall_ns)
    assert dual.parallel_efficiency == pytest.approx(dual.speedup_vs_t1 / 2)
    assert len(pd.read_csv(tmp_path / "thread_scaling.csv")) == 2
    if mode == "native":
        assert dual.native_threads == 2
        assert single.cpu_ns > 0
        assert pd.isna(dual.cpu_ns) and _record(dual)["encode_cpu_ns_median"] is None
    else:
        assert (rows.cpu_ns > 0).all()
        assert _record(dual)["execution"]["external_workers_requested"] == 2


@pytest.mark.parametrize("cr_only", [False, True])
def test_multivariate_compare(tmp_path, cr_only):
    args = _args(MULTI, tmp_path, 31)
    if cr_only:
        with pytest.raises(ValueError, match="workers 1"):
            multivariate_compare.main(args + ["--workers", "2"])
        args += ["--cr-only", "--workers", "2"]
    rows = multivariate_compare.main(args)
    assert set(rows.status) == {"passed"}, rows.get("error")
    assert set(rows.timing_valid) == {not cr_only}
    assert set(rows.external_concurrency) == {2 if cr_only else 1}
    assert rows.col_corr_mean.notna().all() and rows.pca_pc1_ratio.between(0, 1).all()
    joint, separate = rows.itertuples()
    assert joint.delivery_columns == "joint" and separate.delivery_columns == "separate"
    assert all(len(_record(row)["shape"]) == 2 and _record(row)["shape"][1] == 4 for row in (joint, separate))
    assert separate.cr_gain == pytest.approx(joint.compression_ratio_complete_delivery /
                                             separate.compression_ratio_complete_delivery)
    assert len(pd.read_csv(tmp_path / "multivariate_compare.csv")) == 2
