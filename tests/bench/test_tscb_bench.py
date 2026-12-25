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


def test_profile_timing_bounds_and_wave_overrides():
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import build_plan
    def item(name, tier="small", layout="v", pool=None):
        return BenchItem(Path(name), "float64", row_count=100, columns=1, size_tier=tier, layout=layout, pool=pool)
    plan = build_plan([item("missing", pool="missing_suite"), item("long", tier="S4_ultralong"),
                       item("field", layout="scientific_field"), item("tensor", layout="3d_temporal_tensor")],
                      profile="cr-full", selections=["1"], max_procs=1)
    assert plan.rel_bounds == [0.0001, 0.001, 0.01]
    by_wave = {chunk.wave: chunk for chunk in plan.chunks}
    assert by_wave["11_missing_1d"].rel_bounds == [0.001]
    assert by_wave["07_values_1d_s4_ultralong"].rel_bounds == [0.001]
    assert all(by_wave[wave].force_subprocess for wave in ("07_values_1d_s4_ultralong", "09_tensor_3d", "10_scientific_field"))
    strict = build_plan([], profile="strict-timing", selections=[], max_procs=1)
    assert strict.require_native_build


def test_quadratic_and_native_tv_filters():
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import check_compatibility
    item = BenchItem(Path("x"), "float64", row_count=100, columns=1, size_tier="S4_ultralong")
    assert not check_compatibility(item, "41")[0]
    val_1d = BenchItem(Path("v1d"), "float64", layout="1d_values", row_count=10)
    assert check_compatibility(val_1d, "7", only_v=False)[0]
    assert not check_compatibility(val_1d, "62", only_v=False)[0]
    tv = BenchItem(Path("tv"), "float64", layout="tv", row_count=10, timestamps=(1.0, 2.0))
    assert all(check_compatibility(tv, selection)[0] for selection in ("7", "62", "83"))
    assert all(not check_compatibility(tv, selection)[0] for selection in ("1", "9", "40", "66"))
    stv = BenchItem(Path("stv"), "float64", layout="structured_tv", row_count=10, timestamps=(1.0, 2.0))
    assert all(check_compatibility(stv, selection)[0] for selection in ("7", "62", "83"))
    assert all(not check_compatibility(stv, selection)[0] for selection in ("1", "9", "66"))
    stv_bad = BenchItem(Path("stv_bad"), "float64", layout="structured_tv", row_count=10, timestamps=(2.0, 1.0))
    assert not check_compatibility(stv_bad, "83")[0]


def test_discover_manifest_fast_path_and_missing_suite_wave(tmp_path, monkeypatch):
    from tscb.bench.planner import wave_category
    root = tmp_path / "datasets_final_missing"
    root.mkdir()
    np.save(root / "imp.npy", np.ones(16, dtype="float64"))
    (root / "canonical_manifest.json").write_text(json.dumps({
        "datasets": [{
            "path": "imp.npy",
            "dataset_id": "imp",
            "layout": "1d_values",
            "dtype": "float64",
            "row_count": 16,
            "columns": ["v"],
            "has_missing": False,
            "pool": "missing_suite",
            "file_size_bytes": 256,
        }]
    }), encoding="utf-8")

    def _forbid_np_load(*args, **kwargs):
        raise AssertionError("manifest fast path should not call np.load for non-tv .npy")

    monkeypatch.setattr(np, "load", _forbid_np_load)
    items = discover([tmp_path])
    assert len(items) == 1
    assert items[0].row_count == 16 and items[0].pool == "missing_suite"
    assert wave_category(items[0]) == "11_missing_1d"


def test_strict_profile_rejects_instrumented_build(tmp_path):
    from tscb.bench.planner import build_plan
    from tscb.bench.scheduler import run_plan
    build = tmp_path / "build"
    build.mkdir()
    (build / "CMakeCache.txt").write_text("TSCB_INSTRUMENT:BOOL=ON\n", encoding="utf-8")
    plan = build_plan([], profile="strict-timing", selections=[], max_procs=1)
    try:
        run_plan(plan, tmp_path / "out", build_dir=build)
    except ValueError as exc:
        assert str(exc) == "profile requires a non-instrumented native build"
    else:
        raise AssertionError("instrumented build was accepted")


def test_lossless_profile_runs_dual_mode_codecs_losslessly(tmp_path):
    import csv
    import gzip
    from tscb.bench.scheduler import run_plan
    from tscb.cli import main as cli_main

    data = tmp_path / "data"
    data.mkdir()
    np.save(data / "f64.npy", np.linspace(1.0, 4.0, 16, dtype="float64"))
    np.save(data / "f32_2c.npy", np.linspace(0.5, 8.25, 32, dtype="float32").reshape(16, 2))

    assert cli_main([
        "bench",
        "--input", str(data),
        "--profile", "lossless",
        "--selections", "31", "79", "90",
        "--only-v",
        "--dry-run",
        "--output", str(tmp_path / "dry"),
    ]) == 0

    items = discover([data])
    plan = build_plan(items, profile="lossless", selections=["31", "79", "90"], only_v=True, max_procs=1)
    assert plan.rel_bounds is None
    assert plan.chunks
    assert all(chunk.rel_bounds is None for chunk in plan.chunks)
    assert all(case[0]["execution"]["warmup"] == 0 for chunk in plan.chunks for case in chunk.cases)

    out = tmp_path / "out"
    manifest = run_plan(plan, out, resume=False)
    assert manifest["status"] == "passed"

    rows = []
    for path in sorted((out / "results").glob("*.csv.gz")):
        with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
            rows.extend(csv.DictReader(handle))

    assert rows
    assert {row["selection"] for row in rows} == {"31", "79", "90"}
    for row in rows:
        assert row["status"] == "passed", row
        assert row["recovery_exact"] in {"True", "true", "1"}, row
        max_err = row.get("max_abs_error", "")
        assert max_err == "" or float(max_err) == 0.0, row


def test_corad_model_loading_and_contract(tmp_path):
    import struct
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import _load_corad_models, check_compatibility, build_plan
    model = tmp_path / "model.bin"
    model.write_bytes(struct.pack("<4sIHHHHdQ", b"CRD1", 0, 2, 8, 4, 2, .8, 0) + b"\0" * 32)
    item = BenchItem(tmp_path / "x.npy", "float64", row_count=16, columns=2)
    ok, reason, params = check_compatibility(item, "80", model=model)
    assert ok and reason == "compatible" and params["model"] == str(model.resolve())
    assert not check_compatibility(BenchItem(item.path, "float32", row_count=16, columns=2), "80", model=model)[0]
    assert not check_compatibility(BenchItem(item.path, "float64", row_count=7, columns=2), "80", model=model)[0]
    assert not check_compatibility(BenchItem(item.path, "float64", row_count=16, columns=2, has_missing=True), "80", model=model)[0]
    assert not check_compatibility(BenchItem(item.path, "float64", row_count=16, columns=3), "80", model=model)[0]
    bad = tmp_path / "bad.bin"; bad.write_bytes(b"not a model")
    assert _load_corad_models(bad) == {}
    bank = tmp_path / "bank"; (bank / "cols_1").mkdir(parents=True); (bank / "cols_4").mkdir()
    (bank / "cols_1" / "model.bin").write_bytes(struct.pack("<4sIHHHH", b"CRD1", 0, 1, 4, 16, 2) + b"\0" * 32)
    (bank / "cols_4" / "model.bin").write_bytes(struct.pack("<4sIHHHH", b"CRD1", 0, 4, 4, 16, 2) + b"\0" * 32)
    one = BenchItem(tmp_path / "one.npy", "float64", row_count=16, columns=1)
    four = BenchItem(tmp_path / "four.npy", "float64", row_count=16, columns=4)
    plan = build_plan([one, four], selections=["80"], model=bank, max_procs=1)
    models = {case[0]["input"]["source"]["path"]: case[0]["params"]["model"] for chunk in plan.chunks for case in chunk.cases}
    assert models[str(one.path)] == str((bank / "cols_1" / "model.bin").resolve())
    assert models[str(four.path)] == str((bank / "cols_4" / "model.bin").resolve())
