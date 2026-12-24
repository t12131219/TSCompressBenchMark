from pathlib import Path
import json
import tarfile
import numpy as np
from tscb.bench.discover import discover
from tscb.bench.planner import build_plan, check_compatibility
from tscb.bench.scheduler import should_fallback_subprocess

def test_custom_directory_discovery_and_plan(tmp_path):
    (tmp_path / "a.csv").write_text("value\n1\n2\n3\n", encoding="utf-8")
    np.save(tmp_path / "b.npy", np.ones((4, 2), dtype="float32"))
    items = discover([tmp_path])
    assert {p.path.suffix for p in items} == {".csv", ".npy"}
    assert build_plan(items, selections=["79"]).cases == 1

def test_manifest_scientific_layout_is_accepted(tmp_path):
    root = tmp_path / "datasets_final_scientific"; root.mkdir()
    np.save(root / "field.npy", np.ones((2, 2, 2), dtype="float32"))
    (root / "canonical_manifest.json").write_text(json.dumps({"datasets": [{"path": "field.npy", "dataset_id": "field", "layout": "3d_temporal_tensor", "dtype": "float32", "columns": ["x", "y"]}]}))
    items = discover([tmp_path])
    assert items[0].metadata["layout"] == "3d_temporal_tensor"

def test_declarative_limits():
    from tscb.bench.discover import BenchItem
    def item(dtype="float64", rows=10, cols=1): return BenchItem(Path("x"), dtype, row_count=rows, columns=cols)
    assert not check_compatibility(item(rows=8193), "73")[0]
    assert check_compatibility(item(rows=65535), "7")[0]
    assert not check_compatibility(item(rows=65536), "7")[0]
    assert check_compatibility(item("float32", cols=2), "79")[2]["pair_layout"] == "morton"
    assert check_compatibility(item("float64"), "80")[1] == "requires --model"

def test_fallback_signals():
    assert should_fallback_subprocess(-6, "double free")
    assert should_fallback_subprocess(-9, "")
    assert should_fallback_subprocess(1, "segmentation fault")
    assert not should_fallback_subprocess(1, "ordinary error")

def test_real_registry_and_physical_budget():
    from tscb.bench.planner import registry_selections, physical_core_count
    ids = registry_selections()
    assert "94" in ids
    assert all(str(i) not in ids for i in range(22, 28))
    assert build_plan([], selections=[], allow_ht=False).physical_core_budget <= physical_core_count(allow_ht=False)

def test_tensor_manifest_and_zfp_acceptance(tmp_path):
    root = tmp_path / "datasets_final_scientific"; root.mkdir()
    np.save(root / "tensor.npy", np.ones((16, 4, 1), dtype="float64"))
    (root / "canonical_manifest.json").write_text(json.dumps({"datasets": [{"path": "tensor.npy", "dataset_id": "tensor", "layout": "3d_temporal_tensor", "shape": [16, 4, 1], "dtype": "float64", "columns": ["a", "b", "c", "d"]}]}))
    item = discover([tmp_path])[0]
    assert item.layout == "3d_temporal_tensor"
    assert item.field_shape == (16, 4, 1)
    assert item.columns == 4
    assert check_compatibility(item, "31")[0]

def test_multi_chunk_wave_merge(tmp_path):
    import gzip
    from types import SimpleNamespace
    from tscb.bench.scheduler import _merge_wave
    wave = "01_values_1d_s0_s2"
    for index, value in enumerate(("a", "b")):
        directory = tmp_path / "_work" / "chunks" / wave / f"chunk_{index:04d}"; directory.mkdir(parents=True)
        (directory / "chunk.csv").write_text("selection,status\n7,passed\n" + f"{value},passed\n", encoding="utf-8")
    _merge_wave(tmp_path, wave, [SimpleNamespace(index=0), SimpleNamespace(index=1)])
    with gzip.open(tmp_path / "results" / f"{wave}.csv.gz", "rt", encoding="utf-8") as handle:
        rows = handle.read().splitlines()
    assert rows[0] == "selection,status"
    assert len(rows) == 5
    assert "a,passed" in rows and "b,passed" in rows

def test_wave_category_uses_size_tier_and_dry_run_breakdown():
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import WAVE_LIMITS, wave_category, format_dry_run, BenchChunk, BenchPlan
    def item(tier, cols, shape):
        return BenchItem(Path(f"x{cols}.csv"), "float64", columns=cols, size_tier=tier, field_shape=shape)
    assert list(WAVE_LIMITS) == [
        "01_values_1d_s0_s2", "02_values_2d_narrow_s0_s2", "03_values_2d_wide_s0_s2",
        "04_values_1d_s3_long", "05_values_2d_narrow_s3_long", "06_values_2d_wide_s3_long",
        "07_values_1d_s4_ultralong", "08_values_2d_s4_ultralong", "09_tensor_3d",
        "10_scientific_field", "11_missing_1d", "12_missing_2d", "13_timestamped_tv",
    ]
    assert wave_category(item("S3_long", 1, (1,))) == "04_values_1d_s3_long"
    assert wave_category(item("S3_long", 2, None)) == "05_values_2d_narrow_s3_long"
    assert wave_category(item("S3_long", 64, (64,))) == "06_values_2d_wide_s3_long"
    assert wave_category(item("S4_ultralong", 1, (1, 2))) == "07_values_1d_s4_ultralong"
    assert wave_category(item("S4_ultralong", 2, None)) == "08_values_2d_s4_ultralong"
    chunk = BenchChunk([item("S3_long", 2, None)], ["7"], [({}, {})], wave="05_values_2d_narrow_s3_long")
    plan = BenchPlan([], [chunk], [], "quick", "hybrid", 1, {}, {})
    assert "05_values_2d_narrow_s3_long: 1 files, 1 chunks, 1 cases" in format_dry_run(plan)


def test_audit_counts_failed_and_skipped_separately(tmp_path):
    import gzip
    from tscb.bench.scheduler import _audit
    result_dir = tmp_path / "results"
    result_dir.mkdir()
    with gzip.open(result_dir / "01_values_1d_s0_s2.csv.gz", "wt", encoding="utf-8", newline="") as handle:
        handle.write("selection,status,integrity_status,bound_met\n")
        handle.write("7,skipped,unknown,\n")
        handle.write("7,not_applicable,unknown,\n")
        handle.write("8,failed,failed,false\n")
    audit = _audit(tmp_path)
    assert audit["top_failed_codecs"] == [("8", 1)]
    assert audit["top_skipped_codecs"] == [("7", 2)]
    assert audit["per_wave"][0]["failed"] == 1
    assert audit["per_wave"][0]["skipped"] == 2


def test_run_plan_compact_layout_and_resume(tmp_path, monkeypatch):
    import gzip
    import subprocess
    from tscb.bench.scheduler import run_plan

    data = tmp_path / "data"
    data.mkdir()
    np.save(data / "tiny.npy", np.array([1.25, 2.5, 3.75, 4.125], dtype="float64"))
    items = discover([data])
    plan = build_plan(items, selections=["7"], max_procs=1, repetitions=1)
    assert plan.cases == 1
    out = tmp_path / "out"

    manifest = run_plan(plan, out, resume=True)
    assert manifest["status"] == "passed"
    assert (out / "SUMMARY.md").is_file()
    assert (out / "run_manifest.json").is_file()
    assert (out / "audit_summary.json").is_file()
    assert (out / "results" / "wave_index.csv").is_file()
    wave_csv = out / "results" / "01_values_1d_s0_s2.csv.gz"
    assert wave_csv.is_file()
    with gzip.open(wave_csv, "rt", encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    assert len(lines) == 2
    assert not (out / "failures").exists()
    assert not (out / "_work" / "chunks").exists()
    assert not list(out.rglob("chunk_runs"))
    assert not list(out.rglob("case-*"))
    state = json.loads((out / "_work" / "scheduler_state.json").read_text(encoding="utf-8"))
    assert state["chunks"] and state["chunks"][0]["cpu_affinity"]
    assert "01_values_1d_s0_s2" in state["merged_waves"]

    real_popen = subprocess.Popen

    def _forbid_worker_popen(cmd, *args, **kwargs):
        if any("_worker" in str(part) for part in (cmd if isinstance(cmd, (list, tuple)) else [cmd])):
            raise AssertionError("resume should skip already-merged wave without launching workers")
        return real_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _forbid_worker_popen)
    resumed = run_plan(plan, out, resume=True)
    assert resumed["status"] == "passed"


def test_compact_modes_preserve_unverified_and_archive_verified(tmp_path):
    import gzip
    from tscb.bench.compact import compact_directory
    wave = tmp_path / "wave"
    chunk = wave / "chunk_0000"
    runs = chunk / "chunk_runs"
    runs.mkdir(parents=True)
    (chunk / "chunk.csv").write_text("status\nfailed\n", encoding="utf-8")
    case = runs / "case-0000"
    case.mkdir()
    (case / "row.json").write_text(json.dumps({"row": {"status": "failed"}}), encoding="utf-8")
    unverified = tmp_path / "unverified_runs"
    unverified.mkdir()
    dry = compact_directory(tmp_path, mode="archive-and-prune")
    assert dry["dry_run"] is True and dry["modified"] is False and runs.exists()
    report = compact_directory(tmp_path, mode="archive-and-prune", yes=True)
    archive = chunk / "chunk_0000_runs_archive.tar.gz"
    assert report["modified"] is True and archive.is_file() and not runs.exists() and unverified.exists()
    with tarfile.open(archive, "r:gz") as tar:
        assert tar.getmembers()
    with gzip.open(chunk / "failed_cases.jsonl.gz", "rt", encoding="utf-8") as handle:
        assert json.loads(handle.readline())["row"]["status"] == "failed"


def test_compact_prune_verified_merges_multi_chunk_failures(tmp_path):
    import gzip
    from tscb.bench.compact import compact_directory
    wave = tmp_path / "wave_multi"
    wave.mkdir()
    with gzip.open(wave / "wave_wide.csv.gz", "wt", encoding="utf-8") as handle:
        handle.write("selection,status\n7,failed\n8,failed\n")
    for idx, sel in ((0, "7"), (1, "8")):
        runs = wave / f"chunk_{idx:04d}" / "chunk_runs"
        case = runs / f"case-{idx:04d}"
        case.mkdir(parents=True)
        (case / "row.json").write_text(json.dumps({"row": {"status": "failed", "selection": sel}}), encoding="utf-8")
    report = compact_directory(wave, mode="prune-verified", yes=True)
    assert report["modified"] is True
    assert not (wave / "chunk_0000" / "chunk_runs").exists()
    assert not (wave / "chunk_0001" / "chunk_runs").exists()
    with gzip.open(wave / "failed_cases.jsonl.gz", "rt", encoding="utf-8") as handle:
        selections = {json.loads(line)["row"]["selection"] for line in handle if line.strip()}
    assert selections == {"7", "8"}
