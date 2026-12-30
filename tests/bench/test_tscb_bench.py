from pathlib import Path
import csv
import gzip
import json
import tarfile
from types import SimpleNamespace

import numpy as np
import pytest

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
    from tscb.bench.scheduler import _merge_wave
    wave = "01_values_1d_s0_s2"
    tables = ("selection,status\n7,passed\n", "status,selection\nfailed,8\n",
              "status,integrity_status,selection\npassed,ok,9\n")
    for index, table in enumerate(tables):
        _chunk_csv(tmp_path, wave, index, table)
    result = _merge_wave(tmp_path, wave, [SimpleNamespace(index=i) for i in range(len(tables))])
    assert result["rows"] == 3
    with gzip.open(tmp_path / result["file"], "rt", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == ["selection", "status", "integrity_status"]
        assert list(reader) == [
            {"selection": "7", "status": "passed", "integrity_status": ""},
            {"selection": "8", "status": "failed", "integrity_status": ""},
            {"selection": "9", "status": "passed", "integrity_status": "ok"},
        ]


def _chunk_csv(root, wave, index, text):
    directory = root / "_work" / "chunks" / wave / f"chunk_{index:04d}"
    directory.mkdir(parents=True)
    (directory / "chunk.csv").write_text(text, encoding="utf-8")
    return directory


@pytest.mark.parametrize("table, exception, message", [
    (None, FileNotFoundError, "chunk.csv"),
    ("selection,selection\n7,8\n", ValueError, "duplicate CSV column names"),
    ("selection,status\n8\n", ValueError, "expected 2 fields, got 1"),
    ("selection,status\n8,passed,extra\n", ValueError, "expected 2 fields, got 3"),
])
def test_merge_rejects_missing_or_invalid_chunks(tmp_path, table, exception, message):
    from tscb.bench.scheduler import _merge_wave

    _chunk_csv(tmp_path, "wave", 0, "selection,status\n7,passed\n")
    if table is not None:
        _chunk_csv(tmp_path, "wave", 1, table)
    with pytest.raises(exception, match=message):
        _merge_wave(tmp_path, "wave", [SimpleNamespace(index=0), SimpleNamespace(index=1)])
    assert not list((tmp_path / "results").iterdir())
    assert (tmp_path / "_work" / "chunks" / "wave" / "chunk_0000" / "chunk.csv").is_file()


def test_merge_checks_reported_chunk_row_count(tmp_path):
    from tscb.bench.scheduler import _merge_wave

    directory = _chunk_csv(tmp_path, "wave", 0, "selection,status\n7,passed\n")
    (directory / "chunk.done").write_text(json.dumps({"rows": 2}), encoding="utf-8")
    with pytest.raises(ValueError, match="expected 2 chunk rows, merged 1"):
        _merge_wave(tmp_path, "wave", [SimpleNamespace(index=0)])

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
        handle.write("8,failed,unknown,false\n")
    audit = _audit(tmp_path)
    assert audit["top_failed_codecs"] == [("8", 1)]
    assert audit["top_skipped_codecs"] == [("7", 2)]
    assert audit["per_wave"][0]["failed"] == 1
    assert audit["per_wave"][0]["skipped"] == 2
    assert audit["status"] == "failed"
    assert (audit["total_rows"], audit["passed_rows"], audit["failed_rows"], audit["skipped_rows"]) == (3, 0, 1, 2)
    assert audit["pass_rate"] == 0.0


@pytest.mark.parametrize("line, invalid, malformed", [
    ("8,passed,OK,", ["OK"], 0),
    ("8,passed", [], 1),
    ("8,passed,ok,,extra", [], 1),
])
def test_audit_rejects_invalid_integrity_or_row_width(tmp_path, line, invalid, malformed):
    from tscb.bench.scheduler import _audit

    results = tmp_path / "results"
    results.mkdir()
    with gzip.open(results / "wave.csv.gz", "wt", encoding="utf-8") as handle:
        handle.write(f"selection,status,integrity_status,bound_met\n7,passed,ok,\n{line}\n")
    audit = _audit(tmp_path)
    assert audit["status"] == "failed"
    assert audit["integrity_status"] == "corrupted"
    assert audit["csv_structure_ok"] is False
    assert audit["scheduler_ok"] is True
    assert audit["invalid_integrity_values"] == invalid
    assert audit["malformed_rows"] == malformed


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


def test_external_anchor_manifest_resolves_canonical_publish_root(tmp_path):
    pub = tmp_path / "datasets_final"
    sub = pub / "natural_continuous" / "indexed" / "univariate" / "S0_tiny"
    sub.mkdir(parents=True)
    npy = sub / "sample.npy"
    np.save(npy, np.linspace(0.0, 1.0, 16, dtype="float64"))
    canonical = pub / "canonical_manifest.json"
    canonical.write_text(json.dumps({"datasets": [{"path": npy.relative_to(pub).as_posix()}]}), encoding="utf-8")

    ext_dir = tmp_path / "runs" / "p0_prep"
    ext_dir.mkdir(parents=True)
    anchor_manifest = ext_dir / "anchors_manifest.json"
    anchor_manifest.write_text(json.dumps({
        "datasets": [{
            "path": str(npy),
            "dataset_id": "sample",
            "dtype": "float64",
            "row_count": 16,
            "columns": ["value"],
            "has_missing": False,
            "layout": "1d_values",
        }]
    }), encoding="utf-8")

    items = discover([anchor_manifest])
    assert len(items) == 1
    assert items[0].manifest == canonical.resolve()


def _published_entry(name, values, layout, columns, **metadata):
    dtype = values.dtype[columns[0]].name if values.dtype.names else values.dtype.name
    return {"path": f"{name}.npy", "dataset_id": name, "observation_id": name, "split_group": name,
            "layout": layout, "representation": "tv" if values.dtype.names else "v",
            "view": "natural_continuous", "dtype": dtype, "source_dtype": dtype,
            "numeric_origin": "float" if dtype.startswith("float") else "integer", "columns": columns,
            "row_count": len(values), "has_missing": False, "missing_rule": {"kind": "none"},
            "format": "npy", **metadata}


def _write_publication(root, *datasets):
    root.mkdir()
    for entry, values in datasets:
        np.save(root / entry["path"], values)
    (root / "canonical_manifest.json").write_text(
        json.dumps({"datasets": [entry for entry, _ in datasets]}), encoding="utf-8")


@pytest.mark.parametrize("published", [False, True])
def test_bench_window_rows(tmp_path, capsys, published):
    from tscb.cli import main

    values = np.linspace(-1, 1, 5000)
    source = tmp_path / "signal.npy"
    if published:
        source = tmp_path / "datasets_final"
        _write_publication(source, (_published_entry("signal", values, "1d_values", ["signal"]), values))
    else:
        np.save(source, values)

    items = discover([source])
    unrestricted = build_plan(items, selections=["7", "42"], max_procs=1)
    assert unrestricted.skipped[0]["reason"] == "rows 5000 > 4096"
    config, labels = unrestricted.chunks[0].cases[0]
    assert config["input"]["max_rows"] is None and "window_rows" not in labels

    windowed = build_plan(items, selections=["7", "42"], max_procs=1, window_rows=128)
    assert not windowed.skipped and windowed.cases == 2
    assert items[0].row_count == 5000
    for config, labels in windowed.chunks[0].cases:
        assert config["input"]["max_rows"] == labels["window_rows"] == 128
        assert bool(labels["manifest"]) == published
    oversized = build_plan(items, selections=["7"], max_procs=1, window_rows=6000)
    config, labels = oversized.chunks[0].cases[0]
    assert config["input"]["max_rows"] == labels["window_rows"] == 5000

    output = tmp_path / "out"
    assert main(["bench", "--input", str(source), "--output", str(output), "--selections", "7",
                 "--window-rows", "128", "--max-procs", "1", "--repetitions", "1", "--min-free-ram-gb", "0"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "passed"
    with gzip.open(next((output / "results").glob("*.csv.gz")), "rt", encoding="utf-8") as handle:
        row, = csv.DictReader(handle)
    assert row["status"] == "passed" and row["recovery_exact"] == "True"
    assert row["recovered_rows"] == row["window_rows"] == "128"


@pytest.mark.parametrize("window_rows", [0, -1])
def test_bench_window_rows_must_be_positive(tmp_path, capsys, window_rows):
    from tscb.cli import main

    with pytest.raises(ValueError, match="positive integer"):
        build_plan([], window_rows=window_rows)
    with pytest.raises(SystemExit) as exc:
        main(["bench", "--input", str(tmp_path), "--output", str(tmp_path / "out"), "--window-rows", str(window_rows)])
    assert exc.value.code == 2
    assert "--window-rows must be a positive integer" in capsys.readouterr().err


def test_published_tv_and_2d_field_run_relative_bench(tmp_path, monkeypatch):
    from tscb.bench import planner, scheduler

    tv = []
    for name, step in (("whole", 1000), ("fractional", 1500)):
        data = np.empty(16, dtype=[("clock", "<i8"), ("signal", "<f8")])
        data["clock"] = 1_700_000_000_000 + step * np.arange(len(data))
        data["signal"] = np.arange(len(data)) / 2
        tv.append((_published_entry(name, data, "structured_tv", ["signal"],
                                    time={"column": "clock", "unit": "unix_ms"}), data))
    _write_publication(tmp_path / "datasets_final_with_timestamp", *tv)
    field = np.arange(64, dtype="float64").reshape(16, 4)
    _write_publication(tmp_path / "datasets_final_scientific",
                       (_published_entry("field", field, "scientific_field", ["temperature"],
                                         field_shape=list(field.shape)), field))
    integers = np.arange(16, dtype="int64")
    _write_publication(tmp_path / "datasets_final",
                       (_published_entry("integers", integers, "1d_values", ["value"]), integers))

    monkeypatch.setattr(planner, "physical_core_count", lambda **_: 2)
    items = {item.dataset_id: item for item in discover([tmp_path])}
    assert items["whole"].ts_whole_seconds is True
    assert items["fractional"].ts_whole_seconds is False
    plan = planner.build_plan([items[name] for name in ("whole", "fractional", "field")],
                              profile="cr-full", selections=["31", "62", "63"], max_procs=2, rel_bounds=[0.01])
    cases = {(labels["dataset_id"], cfg["selection"]) for chunk in plan.chunks for cfg, labels in chunk.cases}
    assert cases == {("whole", "62"), ("whole", "63"), ("fractional", "62"), ("field", "31")}
    assert all(cfg["input"] == {"max_rows": None} and labels["manifest"] and labels["dtype"] == "float64"
               for chunk in plan.chunks for cfg, labels in chunk.cases)

    output = tmp_path / "bench"
    assert scheduler.run_plan(plan, output, resume=False, keep_work=True, min_free_ram_gb=0)["status"] == "passed"
    rows = []
    for path in (output / "results").glob("*.csv.gz"):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            rows.extend(csv.DictReader(handle))
    assert {(row["dataset_id"], row["selection"]) for row in rows} == cases
    for row in rows:
        assert row["status"] == "passed", row
        assert row["timing_valid"] == "False"
        assert row["outer_max_procs"] == "2" and row["profile"] == "cr-full"
        expected_range = np.ptp(field) if row["dataset_id"] == "field" else 7.5
        assert float(row["error_bound_requested"]) == pytest.approx(0.01 * expected_range)
    worker_specs = [json.loads(path.read_text()) for path in output.rglob("worker.json")]
    assert len(worker_specs) == len(plan.chunks)
    assert all(spec["outer_max_procs"] == 2 and spec["profile"] == "cr-full" for spec in worker_specs)

    absolute = planner.build_plan([items["integers"]], profile="quick", selections=["31"],
                                  max_procs=1, error_bounds=[0.1, 0.5])
    output = tmp_path / "absolute"
    assert scheduler.run_plan(absolute, output, resume=False)["status"] == "passed"
    with gzip.open(next((output / "results").glob("*.csv.gz")), "rt", encoding="utf-8") as handle:
        row, = csv.DictReader(handle)
    assert row["status"] == "passed" and row["recovery_exact"] == "True", row
    assert not row["error_bound_requested"]


@pytest.mark.parametrize("unit, divisor", [("unix_ms", 1000), ("unix_us", 10**6), ("unix_ns", 10**9)])
def test_structured_tv_checks_full_axis_in_native_units(tmp_path, unit, divisor):
    data = np.zeros(10_002, dtype=[("timestamp", "<i8"), ("signal", "<f8")])
    start = (1_700_000_000 if unit == "unix_ns" else 100) * divisor
    data["timestamp"] = start + divisor * np.arange(len(data), dtype="int64")
    fractional = data.copy()
    fractional["timestamp"][-1] += 1
    duplicate = data.copy()
    duplicate["timestamp"][-1] = duplicate["timestamp"][-2]
    for name, values in (("whole", data), ("fractional", fractional), ("duplicate", duplicate)):
        np.save(tmp_path / f"{name}.npy", values)
    entries = [_published_entry(name, values, "structured_tv", ["signal"], time_unit=unit)
               for name, values in (("whole", data), ("fractional", fractional), ("duplicate", duplicate))]
    manifest = tmp_path / "canonical_manifest.json"
    manifest.write_text(json.dumps({"datasets": entries}), encoding="utf-8")
    whole, fractional, duplicate = discover([manifest])
    assert check_compatibility(whole, "63")[0]
    assert check_compatibility(fractional, "62")[0]
    assert not check_compatibility(fractional, "63")[0]
    assert duplicate.ts_whole_seconds is True and duplicate.ts_strict_increasing is False
    assert not check_compatibility(duplicate, "62")[0]


@pytest.mark.parametrize("timestamps, compatible", [((1.0, 2.0), True), ((1.0, 2.0000000001), False)])
def test_whole_seconds_without_integer_tick_units(timestamps, compatible):
    from tscb.bench.discover import BenchItem

    item = BenchItem(Path("x.csv"), "float64", layout="tv", time_unit="unix_s", timestamps=timestamps)
    assert check_compatibility(item, "63")[0] is compatible


@pytest.mark.parametrize("dtype, columns, params", [
    ("float64", 1, {}), ("int64", 1, {}), ("float32", 2, {"pair_layout": "morton"}),
    ("float32", 1, None), ("float64", 2, None), ("int64", 2, None),
])
def test_acd_word_and_pair_contract(dtype, columns, params):
    from tscb.bench.discover import BenchItem
    from tscb.runner import word

    item = BenchItem(Path("x.npy"), dtype, row_count=16, columns=columns)
    ok, _, actual = check_compatibility(item, "79")
    assert ok is (params is not None)
    if ok:
        assert actual == params
        assert word.options("79", actual, dtype, b"", item.row_count, columns)["pair_layout"] == params.get("pair_layout")


def test_tv_is_rejected_before_corad_model_admission(tmp_path):
    from dataclasses import replace
    import struct
    from tscb.bench.discover import BenchItem

    model = tmp_path / "model.bin"
    model.write_bytes(struct.pack("<4sIHHHH", b"CRD1", 16, 1, 4, 2, 1))
    item = BenchItem(tmp_path / "x.npy", "float64", row_count=16)
    assert check_compatibility(item, "80", model=model)[0]
    assert check_compatibility(replace(item, layout="structured_tv"), "80", model=model) == (
        False, "codec does not accept native time axis", {})


def test_join_preserves_runtime_and_offline_features(tmp_path):
    from tscb.bench.join import join_bench_with_features

    bench = tmp_path / "bench.csv"
    bench.write_text("dataset_id,column,riqd,length,range,std\na,value,0.25,10,12,2\n", encoding="utf-8")
    features = tmp_path / "univariate.csv"
    features.write_text("dataset_id,column,riqd,length,range,std,skew\na,value,0.5,100,20,4,0.2\n", encoding="utf-8")
    output = tmp_path / "joined.csv"
    summary = join_bench_with_features(bench, features, output)
    assert summary["matched_any_rows"] == 1
    with output.open(encoding="utf-8", newline="") as handle:
        row, = csv.DictReader(handle)
    assert row == {"dataset_id": "a", "column": "value", "riqd": "0.25", "length": "10", "range": "12",
                   "std": "2", "feature_riqd": "0.5", "feature_length": "100", "feature_range": "20",
                   "feature_std": "4", "skew": "0.2"}


def test_wide_lpt_isolates_slow_cases_and_keeps_fast_cases_packed():
    from collections import Counter, defaultdict
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import HEAVY_WIDE_SELECTIONS, HEAVY_WIDE_WEIGHT

    items = [BenchItem(Path(f"{name}.npy"), "float64", row_count=rows, columns=width, size_tier=tier)
             for name, rows, width, tier in (("small", 100, 64, "S1_small"), ("large", 2000, 64, "S2_medium"),
                                            ("edge", 256, 32, "S0_tiny"), ("narrow", 400, 4, "S0_tiny"),
                                            ("long", 8000, 48, "S3_long"), ("single", 32, 1, "S0_tiny"))]
    by_path = {str(item.path): item for item in items}
    selections = ["7", "49", "51", "66"]
    plan = build_plan(items, selections=selections, max_procs=1)
    expected = Counter((str(item.path), sel) for item in items for sel in selections
                       if check_compatibility(item, sel)[0])
    found = Counter()
    work_by_wave = defaultdict(list)
    wide_fast_chunks = []
    for chunk in plan.chunks:
        work = 0
        for cfg, labels in chunk.cases:
            item = by_path[labels["path"]]
            selection = cfg["selection"]
            found[labels["path"], selection] += 1
            heavy = item.columns >= 32 and selection in HEAVY_WIDE_SELECTIONS
            if heavy:
                assert chunk.items == [item] and len(chunk.cases) == 1
            work += item.row_count * item.columns * (HEAVY_WIDE_WEIGHT if heavy else 1)
            assert cfg["input"]["max_rows"] is None and cfg["input"]["source"]["columns"] == labels["columns"]
        work_by_wave[chunk.wave].append(work)
        if chunk.wave == "03_values_2d_wide_s0_s2" and len(chunk.cases) > 1:
            wide_fast_chunks.append(chunk)
    assert found == expected
    assert len(wide_fast_chunks) == 1 and {item.path.stem for item in wide_fast_chunks[0].items} == {"small", "large"}
    assert all(work == sorted(work, reverse=True) for work in work_by_wave.values())
    assert len(work_by_wave["01_values_1d_s0_s2"]) == 1


def test_patched_compare_passes_only_planned_1d_files(tmp_path, monkeypatch):
    from tscb.bench import scheduler
    from analysis.patched_codecs import run_paired

    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir(); second.mkdir()
    chosen = [first / "same.npy", second / "same.npy"]
    unexpected = first / "unplanned.npy"
    two_dimensional = first / "matrix.npy"
    single_column_matrix = first / "matrix_1col.npy"
    for index, path in enumerate([*chosen, unexpected]):
        np.save(path, np.arange(8) + index)
    np.save(two_dimensional, np.ones((8, 2)))
    np.save(single_column_matrix, np.ones((8, 1)))
    plan = build_plan(discover([chosen[0], two_dimensional, single_column_matrix, chosen[1]]),
                      profile="patched-compare", selections=["1"])
    seen = []

    def paired(cases, repeats):
        seen.extend((case.dataset, case.values.tolist()) for case in cases)
        return [{"dataset": case.dataset, "codec": "swing", "status": status, "bound_met": bound}
                for case in cases for status, bound in (("ok", True), ("bound_violation", False),
                                                        ("input_domain", None))]

    def launch(command, **kwargs):
        assert command[1:3] == ["-m", "analysis.patched_codecs.run_paired"]
        assert "--dataset-dir" not in command
        return SimpleNamespace(returncode=run_paired.main(command[3:]))

    monkeypatch.setattr(scheduler, "_git_commit", lambda: "test")
    monkeypatch.setattr(scheduler.subprocess, "run", launch)
    monkeypatch.setattr(run_paired, "fixtures", lambda: ())
    monkeypatch.setattr(run_paired, "paired", paired)
    monkeypatch.setattr(run_paired, "library", lambda *args: chosen[0])
    output = tmp_path / "out"
    assert scheduler.run_plan(plan, output)["status"] == "passed"
    assert seen == [(str(path), (np.arange(8) + index).tolist()) for index, path in enumerate(chosen)]
    assert (output / "results/patched_compare.csv").is_file()
    audit = json.loads((output / "audit_summary.json").read_text())
    assert (audit["total_rows"], audit["passed_rows"], audit["failed_rows"], audit["skipped_rows"]) == (6, 2, 2, 2)
    assert audit["excluded_input_files"] == 2
    assert audit["codec_quality_summary"]["bound_violated_rows"] == 2
    summary = (output / "SUMMARY.md").read_text()
    assert "Excluded input files: 2" in summary
    assert "`results/patched_compare.csv` | 6 | 2 | 2 | 2 |" in summary


@pytest.mark.parametrize("selection", ["81", "82"])
def test_hire_exact_blocks_and_relative_epsilon_limits(tmp_path, selection):
    from dataclasses import replace

    from analysis.experiments.run_corpus import _relative_cases, run_corpus
    from tscb.bench.planner import _hire_block

    path = tmp_path / "signal.npy"
    signal = np.linspace(-128, 128, 5000)
    values = signal if selection == "81" else np.column_stack((signal, signal / 2))
    np.save(path, values)
    item, = discover([path])
    compatible, _, params = check_compatibility(item, selection)
    assert compatible
    assert params["block_values"] == 8
    assert item.row_count % params["block_values"] == 0
    assert _hire_block(17) == 1 and _hire_block(1 << 24) == 1 << 23
    assert check_compatibility(replace(item, row_count=0), selection)[:2] == (
        False, "no exact HIRE block_values divisor")

    plan = build_plan([item], selections=[selection], max_procs=1, repetitions=1)
    cases = list(_relative_cases(plan.chunks[0].cases, (0.001, 1e-6, 0.6), "range"))
    assert cases[0][0]["params"]["block_values"] == 8
    assert all("epsilon" not in config["params"] and labels["status"] == "skipped"
               and "normalized epsilon outside" in labels["error"] for config, labels in cases[1:])
    rows = run_corpus(cases, tmp_path / "runs", skip_features=True).to_dict("records")
    passed, *skipped = rows
    assert passed["status"] == "ok", passed.get("error")
    assert passed["bound_met"] is True
    assert all(row["status"] == "skipped" for row in skipped)
    restored = np.fromfile(Path(passed["run_dir"]) / "recovered.bin", dtype="<f8").reshape(values.shape)
    assert np.max(np.abs(values - restored)) <= 0.001 * np.ptp(values)
    np.testing.assert_allclose(restored[-8:], values[-8:], rtol=0, atol=0.001 * np.ptp(values))


def test_audit_separates_csv_scheduler_and_codec_quality(tmp_path):
    from tscb.bench.scheduler import _audit

    results = tmp_path / "results"
    results.mkdir()
    header = "selection,status,integrity_status,bound_met,bound_check_status\n"
    with gzip.open(results / "good.csv.gz", "wt") as out:
        out.write(header + "7,passed,silent_corruption,,not_applicable\n")
    audit = _audit(tmp_path)
    assert audit["csv_structure_ok"] is audit["scheduler_ok"] is True
    assert audit["integrity_status"] == "degraded"
    assert audit["codec_quality_summary"] == {"silent_corruption_rows": 1, "length_mismatch_rows": 0,
                                              "bound_violated_rows": 0, "unverified_rows": 0}

    with gzip.open(results / "failed.csv.gz", "wt") as out:
        out.write(header + "12,failed,unknown,,\n")
    audit = _audit(tmp_path)
    assert audit["status"] == "failed"
    assert audit["csv_structure_ok"] is True and audit["scheduler_ok"] is False
    assert audit["wave_all_failed"] is True and audit["all_failed_waves"] == ["failed"]
    assert audit["codec_quality_summary"]["unverified_rows"] == 1

    state = tmp_path / "_work" / "scheduler_state.json"
    state.parent.mkdir()
    state.write_text(json.dumps({"merged_waves": {"good": {"file": "results/good.csv.gz", "rows": 2}}}))
    audit = _audit(tmp_path)
    assert audit["csv_structure_ok"] is False
    assert audit["integrity_status"] == "corrupted"
    assert audit["codec_quality_summary"]["silent_corruption_rows"] == 1


@pytest.mark.parametrize("content, field", [
    ("selection,status,status\n7,passed,passed\n", "csv_errors"),
    ("selection,status,bound_met\n7,passed,\n", "csv_errors"),
    ("selection,status,integrity_status,bound_met\n7,pending,unknown,\n", "invalid_status_values"),
    ("selection,status,integrity_status,bound_met\n7,passed,ok,yes\n", "invalid_bound_values"),
])
def test_audit_detects_invalid_csv_columns_and_enums(tmp_path, content, field):
    from tscb.bench.scheduler import _audit

    results = tmp_path / "results"
    results.mkdir()
    with gzip.open(results / "wave.csv.gz", "wt") as out:
        out.write(content)
    audit = _audit(tmp_path)
    assert audit[field]
    assert audit["csv_structure_ok"] is False and audit["scheduler_ok"] is True
    assert audit["integrity_status"] == "corrupted"


def test_audit_failed_chunk_is_a_scheduler_failure(tmp_path):
    from tscb.bench.scheduler import _audit

    failed = {"wave": "wave", "chunk": 3, "status": "failed"}
    audit = _audit(tmp_path, state={"chunks": [failed]})
    assert audit["failed_chunks"] == [failed]
    assert audit["scheduler_ok"] is False
    assert audit["csv_structure_ok"] is True
    assert audit["integrity_status"] == "ok"
    assert audit["status"] == "failed"


def test_scientific_2d_ram_estimate_and_per_chunk_launch_gate(tmp_path, monkeypatch):
    import tscb.bench.scheduler as sched
    from tscb.bench.discover import BenchItem
    from tscb.bench.planner import BenchChunk, BenchPlan, build_plan

    # 2D scientific field: discover sets value_bytes = width * dtype_bytes (14400 = 3600 * 4)
    sci = BenchItem(
        path=tmp_path / "sci.npy",
        dtype="float32",
        layout="scientific_field",
        row_count=1800,
        columns=1,
        value_bytes=14400,
        size_tier="spatial_field",
        dataset_id="SDR-CESM-ATM__demo",
        field_shape=(1800, 3600),
    )
    plan = build_plan([sci], profile="cr-full", selections=["31"], only_v=True)
    assert plan.chunks
    # Actual field size is 25.92 MB -> clamped at 0.25 GB, never 3600x inflated (93.3 GB)
    assert all(c.estimated_ram_gb <= 1.0 for c in plan.chunks)

    # A huge future chunk later in queue must NOT throttle earlier small chunks down to 1 core
    small_a = BenchChunk([sci], ["31"], [], estimated_ram_gb=0.25, wave="01_values_1d_s0_s2", index=0)
    small_b = BenchChunk([sci], ["31"], [], estimated_ram_gb=0.25, wave="01_values_1d_s0_s2", index=1)
    huge_later = BenchChunk([sci], ["31"], [], estimated_ram_gb=120.0, wave="10_scientific_field", index=2)
    fake_plan = BenchPlan(
        items=[sci], chunks=[small_a, small_b, huge_later], skipped=[],
        profile="cr-full", execution_mode="hybrid", physical_core_budget=2, limits={}, args={},
    )
    max_concurrent = 0
    running = []

    class FakeProc:
        def __init__(self, spec_path):
            self.spec_path = Path(spec_path)
            self.returncode = 0
            self._polls = 0
            running.append(self)
            nonlocal max_concurrent
            max_concurrent = max(max_concurrent, len(running))

        def poll(self):
            self._polls += 1
            if self._polls < 2:
                return None
            spec = json.loads(self.spec_path.read_text(encoding="utf-8"))
            out = Path(spec["output"])
            (out / "chunk.csv").write_text("selection,status,integrity_status,bound_met,bound_check_status\n31,passed,ok,,not_applicable\n", encoding="utf-8")
            (out / "chunk.done").write_text(json.dumps({"rows": 1}), encoding="utf-8")
            if self in running:
                running.remove(self)
            return 0

        def communicate(self):
            return ("", "")

    monkeypatch.setattr(sched, "_mem_available_gb", lambda: 50.0)
    monkeypatch.setattr(sched, "_core_groups", lambda count, allow_ht: tuple((i,) for i in range(count)))
    monkeypatch.setattr(sched, "_git_commit", lambda: "test")
    monkeypatch.setattr(sched.subprocess, "Popen", lambda cmd, **kw: FakeProc(cmd[-1]))
    out_dir = tmp_path / "run_out"
    manifest = sched.run_plan(fake_plan, out_dir, resume=False, min_free_ram_gb=6.0, keep_work=True)
    assert max_concurrent == 2
    assert manifest["status"] == "passed"
