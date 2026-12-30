import json
import multiprocessing as mp
from pathlib import Path
from types import SimpleNamespace

import numpy as np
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


def test_external_block_skips_incompatible_dtype(tmp_path):
    rows = thread_scaling.run_thread_scaling([SINGLE], tmp_path, selections=["18", "9"], threads=(1,),
                                             mode="external-block", max_rows=64, repetitions=5)
    assert dict(zip(rows.selection, rows.status, strict=True)) == {"9": "passed", "18": "skipped"}
    assert "dtype float64" in rows.loc[rows.selection == "18", "skip_reason"].item()
    assert rows.loc[rows.selection == "9", "recovery_exact"].item()


def test_external_block_uses_effective_rows_for_compatibility(tmp_path):
    source = tmp_path / "signal.npy"
    np.save(source, np.linspace(-1, 1, 4097))
    full = thread_scaling.run_thread_scaling([source], tmp_path / "full", selections=["42"], threads=(1,),
                                             mode="external-block", repetitions=5)
    assert full.status.item() == "skipped"
    assert full.skip_reason.item() == "rows 4097 > 4096"
    window = thread_scaling.run_thread_scaling([source], tmp_path / "window", selections=["42"], threads=(1,),
                                               mode="external-block", max_rows=128, repetitions=5)
    assert window.status.item() == "passed"
    assert window.actual_rows.item() == 128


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
    assert rows.build_variant.eq("native").all()
    assert rows.affinity_applied.all() and rows.timing_valid.all()
    exported = pd.read_csv(tmp_path / "stream_throughput.csv")
    pd.testing.assert_frame_equal(rows[["build_variant", "affinity_applied", "timing_valid"]],
                                  exported[["build_variant", "affinity_applied", "timing_valid"]])


def test_stream_throughput_with_unpinned_worker(tmp_path, monkeypatch):
    core, = stream_throughput._stream_cores(1)
    monkeypatch.setattr(stream_throughput, "_stream_cores", lambda k: (core, 1_000_000)[:k])
    rows = stream_throughput.run_stream_throughput([SINGLE], tmp_path, selections=["1"], threads=(1, 2),
                                                   max_rows=64, min_seconds=0.01, min_rounds=1)
    assert rows.status.eq("passed").all() and rows.build_variant.eq("native").all()
    assert list(rows.external_workers_observed) == [1, 2]
    assert list(rows.affinity_applied) == list(rows.timing_valid) == [True, False]


def test_stream_throughput_with_instrumented_build(tmp_path, monkeypatch):
    build = ROOT / "build-instrument"
    if not (build / "native/codecs/xor/elf-selfstar-native/libtscb_elf.so").is_file():
        pytest.skip("instrumented ELF build is required")
    monkeypatch.setenv("BUILD_DIR", str(build))
    rows = stream_throughput.run_stream_throughput([SINGLE], tmp_path, selections=["1"], threads=(1,),
                                                   max_rows=64, min_seconds=0.01, min_rounds=1)
    assert rows.status.item() == "passed" and rows.build_variant.item() == "instrumented"
    assert rows.affinity_applied.item() and not rows.timing_valid.item()


def test_fixed_blocks_use_full_window_and_decoder_metadata(tmp_path, monkeypatch):
    source = tmp_path / "full.npy"
    np.save(source, np.linspace(-1, 1, 4099))
    seen = []

    def capture_metadata(doc, **kwargs):
        text = json.dumps(doc, **kwargs)
        seen.append((json.loads(text), len((text + "\n").encode())))
        return text

    monkeypatch.setattr(thread_scaling, "json", SimpleNamespace(dump=json.dump, dumps=capture_metadata))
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
    metadata, metadata_bytes = seen[0]
    assert rows.frame_metadata_bytes.eq(metadata_bytes).all()
    groups = metadata.pop("groups")
    assert metadata == {"format": "tscb-table-v1", "selection": "1", "version": groups[0]["frame"]["version"],
                        "codec": "ELF", "dtype": "float64", "column_dtypes": ["float64"], "columns": ["value_1"],
                        "rows": 4099, "time_delivery": "V", "payload_bytes": int(rows.payload_bytes.iloc[0]),
                        "shared_time_bytes": None}
    offset = row_start = 0
    for group in groups:
        assert set(group) == {"offset", "length", "row_start", "rows", "frame", "columns", "native_threads"}
        assert group["offset"] == offset and group["row_start"] == row_start
        assert group["columns"] == [0] and group["native_threads"] == 1
        assert group["length"] == group["frame"]["payload_bytes"] and group["rows"] == group["frame"]["rows"]
        offset += group["length"]
        row_start += group["rows"]
    assert offset == metadata["payload_bytes"] and row_start == metadata["rows"]
    assert rows.encode_wall_ns_median.gt(0).all() and rows.decode_wall_ns_median.gt(0).all()
    exported = pd.read_csv(tmp_path / "out" / "thread_scaling.csv")
    for kind in ("encode", "decode"):
        metric = f"{kind}_kernel_work_ns_median"
        assert rows[metric].gt(0).all()
        assert list(exported[metric]) == list(rows[metric])


def test_external_block_sums_formal_encode_work_before_median(tmp_path, monkeypatch):
    # Each worker processes two blocks per formal round using known timings.
    context = mp.get_context("fork")
    monkeypatch.setattr(thread_scaling, "mp", SimpleNamespace(get_context=lambda _: context))
    run_prepared = execute._run_prepared
    calls = 0

    def run_with_timings(root, doc, part, *, encode_only=False):
        nonlocal calls
        result = run_prepared(root, doc, part, encode_only=encode_only)
        if encode_only:
            calls += 1
            return {**result, "encode_wall_ns": (1 + (calls - 1) // 2) * part.shape[0]}
        result[0]["encode_ns_median"] = 1
        return result

    monkeypatch.setattr(execute, "_run_prepared", run_with_timings)
    rows = thread_scaling.run_thread_scaling([SINGLE], tmp_path, selections=["1"], threads=(1, 2),
                                             mode="external-block", max_rows=64, repetitions=5, fixed_blocks=4)
    two_workers = rows.loc[rows.threads == 2].iloc[0]
    assert two_workers.encode_kernel_work_ns_warmup == 4
    assert two_workers.encode_kernel_work_ns_median == 3 * 64
    assert two_workers.decode_kernel_work_ns_median > 0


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
