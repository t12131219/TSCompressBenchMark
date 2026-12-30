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


def test_fixed_blocks_use_full_window_and_decoder_metadata(tmp_path, monkeypatch):
    import numpy as np

    source = tmp_path / "full.npy"
    np.save(source, np.linspace(-1, 1, 4099))
    seen = []
    delivery_bytes = thread_scaling._delivery_bytes

    def check_directory(summaries):
        blocks = sorted(summaries, key=lambda block: block["index"])
        directory, offset = [], 0
        for block in blocks:
            directory.append({"offset": offset, "length": block["length"], "row_start": block["row_start"],
                              "rows": block["rows"], "frame": block["frame"]})
            offset += block["length"]
        metadata = json.dumps({"format": "tscb-table-v1", "blocks": directory}, ensure_ascii=False,
                              sort_keys=True, separators=(",", ":")) + "\n"
        assert "recovery_exact" not in metadata and "max_abs_error" not in metadata
        sizes = delivery_bytes(summaries)
        assert sizes == (offset, len(metadata.encode()))
        seen.append([(block["row_start"], block["rows"], block["length"]) for block in blocks])
        return sizes

    monkeypatch.setattr(thread_scaling, "_delivery_bytes", check_directory)
    rows = thread_scaling.main(["--datasets", str(source), "--selections", "1", "--output-dir", str(tmp_path / "out"),
                                "--mode", "external-block", "--threads", "1", "2", "--fixed-blocks", "4"])
    assert list(rows.num_blocks) == [4, 4]
    assert rows.block_partition_mode.eq("fixed").all() and seen[0] == seen[1]
    assert list(rows.external_workers_observed) == [1, 2]
    assert rows.affinity_applied.all() and rows.build_variant.eq("native").all()
    assert rows.actual_rows.eq(4099).all() and rows.actual_columns.eq(1).all()
    assert rows.logical_bytes.eq(4099 * 8).all() and rows.bytes_per_block.eq(4099 * 8 / 4).all()
    assert rows.complete_delivery_bytes.nunique() == 1
    assert rows.complete_delivery_bytes.eq(rows.payload_bytes + rows.frame_metadata_bytes).all()
    assert rows.encode_wall_ns_median.gt(0).all() and rows.decode_wall_ns_median.gt(0).all()


def test_stream_throughput_across_sockets(tmp_path, monkeypatch):
    import os

    from analysis.instrumentation import affinity

    cores = sorted(os.sched_getaffinity(0))[:4]
    if len(cores) < 4:
        pytest.skip("four available CPUs are required for the worker processes")
    for index, cpu in enumerate(cores):
        path = tmp_path / f"cpu{cpu}"
        socket = index // 2
        (path / "topology").mkdir(parents=True)
        (path / "topology/physical_package_id").write_text(str(socket))
        (path / "topology/core_id").write_text(str(index % 2))
        (path / f"node{socket}").mkdir()
    monkeypatch.setattr(affinity, "_CPU_SYSFS", tmp_path)
    monkeypatch.setattr(affinity.os, "sched_getaffinity", lambda pid: set(cores))
    rows = stream_throughput.run_stream_throughput([SINGLE], tmp_path / "out", selections=["1"], threads=(1, 4),
                                                   max_rows=64, min_seconds=0.01, min_rounds=1)
    assert list(rows.numa_nodes_used) == [1, 2]
    assert list(rows.cores_used) == [[cores[0]], [cores[0], cores[2], cores[1], cores[3]]]
    assert list(rows.actual_assigned_streams) == [1, 4]
    assert list(rows.total_logical_bytes) == [64 * 8, 4 * 64 * 8]
    assert rows.per_worker_bytes_min.eq(64 * 8).all() and rows.per_worker_bytes_max.eq(64 * 8).all()
    assert rows.throughput_basis.eq("logical_input_bytes").all()
