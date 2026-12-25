import json
from pathlib import Path

import pandas as pd
import pytest

from analysis.experiments import stream_throughput, thread_scaling
from analysis.experiments.run_corpus import build_v_case_matrix
from tscb.runner import execute

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "datasets/codec-input-fixtures-v2"
SINGLE = FIXTURES / "float64-1var-clean-05mb.csv"
MULTI = FIXTURES / "float64-4var-clean-05mb.csv"


def _prepared(tmp_path, selection="31", dataset=SINGLE):
    config = build_v_case_matrix([selection], [dataset], max_rows=64, error_bounds=(), repetitions=1,
                                 native_threads=1, delivery_columns="single")[0]
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    doc, prepared, _ = execute.prepare(path, project_root=ROOT)
    doc["repetitions"] = 1
    doc["execution"] = {**doc.get("execution", {}), "warmup": 0}
    return doc, prepared


def test_encode_only_does_not_decode(tmp_path):
    doc, prepared = _prepared(tmp_path)
    result = execute._run_prepared(ROOT, doc, prepared, encode_only=True)
    assert result["status"] == "passed"
    assert result["encode_wall_ns"] > 0
    normal = execute._run_prepared(ROOT, doc, prepared)
    assert normal[0]["status"] == "passed"
    assert normal[0]["decode_ns_median"] > 0


@pytest.mark.parametrize("selection", ["1", "31"])
def test_external_block_persistent_workers(tmp_path, selection):
    before = {p.name for p in Path("/dev/shm").glob("psm_*")}
    rows = thread_scaling.run_thread_scaling([SINGLE], tmp_path, selections=[selection], threads=(1, 2),
                                             mode="external-block", max_rows=64, repetitions=5)
    assert set(rows.status) == {"passed"}
    assert (rows.wall_ns > 0).all() and (rows.decode_wall_ns > 0).all()
    assert rows.iloc[0].speedup_vs_t1 == 1.0
    assert rows.recovery_exact.all() and rows.cr_delta_pct.map(pd.notna).all()
    assert before == {p.name for p in Path("/dev/shm").glob("psm_*")}


def test_external_columns(tmp_path):
    rows = thread_scaling.run_thread_scaling([MULTI], tmp_path, selections=["9"], threads=(1, 2),
                                             mode="external-columns", max_rows=64, repetitions=5)
    assert (rows.wall_ns > 0).all() and (rows.decode_wall_ns > 0).all()
    assert rows.timing_valid.all()


def test_compare_keeps_mode_specific_baselines(tmp_path):
    rows = thread_scaling.run_thread_scaling([SINGLE], tmp_path, selections=["31"], threads=(1, 2),
                                             mode="compare", max_rows=64, repetitions=5)
    assert set(rows["mode"]) == {"native", "external-block"}
    assert rows.loc[rows.threads == 1, "speedup_vs_t1"].eq(1.0).all()


def test_stream_throughput(tmp_path):
    rows = stream_throughput.run_stream_throughput([SINGLE], tmp_path, selections=["1", "9"], threads=(1, 2),
                                                   max_rows=64, min_seconds=0.15, min_rounds=2)
    assert set(rows.selection.astype(str)) == {"1", "9"}
    assert (rows.aggregate_encode_gbps > 0).all()
    assert (rows.aggregate_decode_gbps > 0).all()
    assert rows.loc[rows.threads == 1, "encode_speedup_vs_t1"].eq(1.0).all()
    assert (tmp_path / "stream_throughput.csv").is_file()
