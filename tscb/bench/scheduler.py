from __future__ import annotations

import csv
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from .planner import BenchPlan, physical_core_count
from .join import join_bench_with_features
from analysis.instrumentation import select_physical_core_groups
from analysis.instrumentation.native_counters import is_instrumented_build

ROOT = Path(__file__).resolve().parents[2]
INTEGRITY_VALUES = {"", "ok", "length_mismatch", "bound_violated", "silent_corruption", "unknown"}


def should_fallback_subprocess(returncode, log_tail):
    text = (log_tail or "").lower()
    return returncode in {-6, -11, -9, 137} or any(
        marker in text for marker in ("double free", "segmentation fault", "memoryerror", "out of memory", "cannot allocate memory")
    )


def _atomic_write(path, data, *, binary=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    if binary:
        temporary.write_bytes(data)
    else:
        temporary.write_text(data, encoding="utf-8")
    temporary.replace(path)


def _write_json(path, value):
    _atomic_write(path, json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n")


def _valid_gzip(path):
    try:
        with gzip.open(path, "rb") as handle:
            handle.read(1)
        return path.is_file() and path.stat().st_size > 0
    except (OSError, EOFError, gzip.BadGzipFile):
        return False


def _read_saved_case(row_path):
    try:
        saved = json.loads(row_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    row = saved.get("row", {})
    if row.get("status") != "failed":
        return None
    record = {
        "config": saved.get("config"),
        "labels": saved.get("labels"),
        "row": row,
    }
    raw_run_dir = row.get("run_dir")
    run_dir = Path(raw_run_dir) if raw_run_dir else (row_path.parent / "run")
    for name in ("frame", "records"):
        candidate = run_dir / f"{name}.json"
        if candidate.is_file():
            try:
                record[name] = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
    return record


def _worker(spec_path):
    from analysis.experiments.run_corpus import _ERROR_PARAMETERS, _parameters, _relative_cases, _run_cases

    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    chunk_dir = Path(spec["output"])
    runs = chunk_dir / "chunk_runs"
    affinity = tuple(spec["cpu_affinity"]) if spec.get("cpu_affinity") else None
    cases = [(case[0], case[1]) for case in spec["cases"]]
    if spec.get("rel_bounds"):
        cases = list(_relative_cases(iter(cases), tuple(spec["rel_bounds"]), "range"))
    elif spec.get("error_bounds"):
        expanded = []
        for config, labels in cases:
            selection = str(config.get("selection"))
            dtype = config.get("input", {}).get("source", {}).get("dtype") or labels.get("dtype", "")
            bounded = selection in _ERROR_PARAMETERS or (selection == "31" and not str(dtype).startswith(("int", "uint")))
            if not bounded:
                expanded.append((config, labels))
                continue
            for bound in spec["error_bounds"]:
                copy = dict(config)
                copy["params"] = {**config.get("params", {}), **_parameters(selection, bound)}
                expanded.append((copy, labels))
        cases = expanded
    _run_cases(
        cases,
        chunk_dir,
        "chunk",
        resume=spec["resume"],
        workers=1,
        cpu_affinity=affinity,
        outer_max_procs=spec["outer_max_procs"],
        profile=spec["profile"],
        build_dir=spec.get("build_dir"),
        skip_features=spec.get("skip_features", True),
        cleanup_binaries=spec.get("cleanup_binaries", True),
        export=True,
        csv_only=True,
    )
    csv_path = chunk_dir / "chunk.csv"
    if not csv_path.is_file() or csv_path.stat().st_size == 0:
        raise RuntimeError(f"worker did not produce {csv_path}")
    with csv_path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        try:
            next(reader)
        except StopIteration as exc:
            raise RuntimeError(f"worker produced an empty CSV header: {csv_path}") from exc
        rows = sum(1 for _ in reader)

    failures = []
    if runs.is_dir():
        for row_path in sorted(runs.glob("case-*/row.json")):
            record = _read_saved_case(row_path)
            if record is not None:
                record.update(wave=spec["wave"], chunk_index=spec["chunk_index"])
                failures.append(record)
    keep = spec.get("keep_case_artifacts", "compact")
    failure_path = chunk_dir / "chunk_failures.jsonl.gz"
    if failures and keep in {"compact", "failed"}:
        temporary = failure_path.with_name(failure_path.name + ".tmp")
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            for record in failures:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        temporary.replace(failure_path)
    if keep in {"compact", "none"}:
        shutil.rmtree(runs, ignore_errors=True)
    elif keep == "failed" and runs.is_dir():
        for case_dir in runs.glob("case-*"):
            try:
                saved = json.loads((case_dir / "row.json").read_text(encoding="utf-8"))
                failed = saved.get("row", {}).get("status") == "failed"
            except (OSError, ValueError):
                failed = False
            if not failed:
                shutil.rmtree(case_dir, ignore_errors=True)
        if not any(runs.iterdir()):
            runs.rmdir()
    _write_json(chunk_dir / "chunk.done", {
        "chunk_index": spec["chunk_index"],
        "wave": spec["wave"],
        "rows": rows,
        "failed_cases": len(failures),
    })
    return 0


def _mem_available_gb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return float("inf")


def _mem_total_gb():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return None


def _git_commit():
    try:
        return subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _core_groups(count, allow_ht):
    if allow_ht:
        cpus = sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else list(range(os.cpu_count() or 1))
        return tuple((cpu,) for cpu in cpus[:count])
    return select_physical_core_groups(count, group_size=1)


def _write_worker_spec(path, chunk, output, resume, affinity, plan, build_dir, keep_case_artifacts="compact"):
    _write_json(path, {
        "cases": chunk.cases,
        "output": str(output),
        "resume": resume,
        "skip_features": True,
        "cleanup_binaries": True,
        "build_dir": str(build_dir) if build_dir else None,
        "cpu_affinity": list(affinity),
        "outer_max_procs": plan.physical_core_budget,
        "profile": plan.profile,
        "rel_bounds": chunk.rel_bounds if chunk.rel_bounds is not None else plan.rel_bounds,
        "error_bounds": plan.error_bounds,
        "wave": chunk.wave,
        "chunk_index": chunk.index,
        "keep_case_artifacts": keep_case_artifacts,
    })


def _append_failure_records(output, records):
    if not records:
        return
    failure_dir = Path(output) / "failures"
    failure_dir.mkdir(parents=True, exist_ok=True)
    target = failure_dir / "failed_cases.jsonl.gz"
    existing = []
    if target.is_file():
        try:
            with gzip.open(target, "rt", encoding="utf-8") as handle:
                existing = [line for line in handle if line.strip()]
        except (OSError, EOFError, gzip.BadGzipFile):
            existing = []
    seen = set(existing)
    temporary = target.with_name(target.name + ".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as handle:
        for line in existing:
            handle.write(line)
        for record in records:
            line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
            if line not in seen:
                handle.write(line)
                seen.add(line)
    temporary.replace(target)


def _merge_wave(output, wave, chunks, *, keep_case_artifacts="compact", keep_work=False):
    output = Path(output)
    chunks_root = output / "_work" / "chunks" / wave
    result_dir = output / "results"
    result_dir.mkdir(parents=True, exist_ok=True)
    paths = [chunks_root / f"chunk_{chunk.index:04d}" / "chunk.csv" for chunk in chunks]
    if not paths:
        return None
    headers = {}
    fields = {}
    for path in paths:
        with path.open(newline="", encoding="utf-8") as inp:
            header = next(csv.reader(inp), [])
        if not header:
            raise ValueError(f"missing CSV header: {path}")
        if len(header) != len(set(header)):
            raise ValueError(f"duplicate CSV column names: {path}")
        headers[path] = header
        fields.update(dict.fromkeys(header))
    fieldnames = list(fields)
    target = result_dir / f"{wave}.csv.gz"
    temporary = target.with_name(target.name + ".tmp")
    merged = expected = 0
    try:
        with gzip.open(temporary, "wt", newline="", encoding="utf-8") as out:
            writer = csv.DictWriter(out, fieldnames=fieldnames)
            writer.writeheader()
            for path, header in headers.items():
                rows = 0
                with path.open(newline="", encoding="utf-8") as inp:
                    reader = csv.reader(inp)
                    next(reader)
                    for rows, row in enumerate(reader, 1):
                        if len(row) != len(header):
                            raise ValueError(f"{path}:{reader.line_num}: expected {len(header)} fields, got {len(row)}")
                        writer.writerow(dict(zip(header, row)))
                        merged += 1
                done = path.with_name("chunk.done")
                expected += json.loads(done.read_text(encoding="utf-8"))["rows"] if done.is_file() else rows
        if merged != expected:
            raise ValueError(f"{wave}: expected {expected} chunk rows, merged {merged}")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    failure_records = []
    for chunk in chunks:
        directory = chunks_root / f"chunk_{chunk.index:04d}"
        for candidate in (directory / "chunk_failures.jsonl.gz", directory / "chunk_runs" / "chunk_failures.jsonl.gz"):
            if not candidate.is_file():
                continue
            try:
                with gzip.open(candidate, "rt", encoding="utf-8") as handle:
                    failure_records.extend(json.loads(line) for line in handle if line.strip())
            except (OSError, ValueError, EOFError, gzip.BadGzipFile):
                pass
            break
        if keep_case_artifacts == "failed":
            runs = directory / "chunk_runs"
            failed_root = output / "failures" / "cases" / wave / f"chunk_{chunk.index:04d}"
            if runs.is_dir():
                for case_dir in runs.glob("case-*"):
                    try:
                        failed = json.loads((case_dir / "row.json").read_text(encoding="utf-8")).get("row", {}).get("status") == "failed"
                    except (OSError, ValueError):
                        failed = False
                    if failed:
                        failed_root.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(case_dir), str(failed_root / case_dir.name))
    _append_failure_records(output, failure_records if keep_case_artifacts in {"compact", "failed"} else [])
    if _valid_gzip(target) and keep_case_artifacts != "all" and not keep_work:
        shutil.rmtree(chunks_root, ignore_errors=True)
    return {"file": f"results/{wave}.csv.gz", "rows": merged}


def _audit(output, *, state=None, paired=False, process_ok=True, excluded_files=0):
    output = Path(output)
    status_counts, integrity_counts, bound_counts = Counter(), Counter(), Counter()
    failed_codecs, skipped_codecs = Counter(), Counter()
    invalid_integrity_values, invalid_status_values, invalid_bound_values = set(), set(), set()
    csv_errors = []
    per_wave = []
    malformed_rows = unverified_rows = 0
    state_path = output / "_work" / "scheduler_state.json"
    if state is None and not paired and state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            process_ok = False
    state = state or {}
    failed_chunks = [entry for entry in state.get("chunks", []) if entry.get("status") == "failed"]
    if failed_chunks:
        _write_json(output / "failures" / "failed_chunks.json", failed_chunks)

    expected = state.get("merged_waves", {})
    results = output / "results"
    if paired:
        from analysis.patched_codecs.run_paired import FIELDS

        paths = {"patched_compare": results / "patched_compare.csv"}
        required = set(FIELDS)
    else:
        paths = {path.name[:-7]: path for path in sorted(results.glob("*.csv.gz"))}
        paths.update({wave: output / entry["file"] for wave, entry in expected.items()})
        required = {"selection", "status"}
    for wave, path in paths.items():
        rows = passed = failed = skipped = integrity_ok = bound_false = 0
        try:
            with (open if paired else gzip.open)(path, "rt", newline="", encoding="utf-8") as handle:
                reader = csv.reader(handle, strict=True)
                header = next(reader, [])
                if not required.issubset(header) or "" in header or len(header) != len(set(header)):
                    csv_errors.append(f"{path.name}: invalid CSV header")
                for values in reader:
                    rows += 1
                    if len(values) != len(header):
                        malformed_rows += 1
                        continue
                    row = dict(zip(header, values))
                    current_status = row.get("status", "")
                    status_counts[current_status] += 1
                    integrity = row.get("integrity_status", "unknown")
                    bound = row.get("bound_met", "")
                    bound_counts[row.get("bound_met", "unknown")] += 1
                    if bound.lower() not in {"", "true", "false"}:
                        invalid_bound_values.add(bound)
                    if paired:
                        operation, _, error_code = current_status.partition(":")
                        if current_status == "ok":
                            category, integrity = "passed", "ok"
                        elif current_status in {"input_domain", "rejected_decimal"}:
                            category = "skipped"
                        elif (current_status in {"invalid_output", "not_exact", "bound_violation"}
                              or (operation in {"encode_error", "decode_error"} and error_code.removeprefix("-").isdecimal())):
                            category = "failed"
                            integrity = {"not_exact": "silent_corruption", "bound_violation": "bound_violated"}.get(
                                current_status, "unknown")
                        else:
                            category = None
                    else:
                        category = ("passed" if current_status in {"ok", "passed", "pass", "success"} else
                                    "skipped" if current_status in {"skipped", "not_applicable"} else
                                    "failed" if current_status == "failed" else None)
                    if integrity not in INTEGRITY_VALUES:
                        invalid_integrity_values.add(integrity)
                    integrity_counts[integrity] += 1
                    bad_bound = bound.lower() == "false" or integrity == "bound_violated"
                    bound_false += bad_bound
                    integrity_ok += integrity == "ok"
                    unchecked_bound = row.get("bound_check_status") in {
                        "missing_bound", "missing_input_columns", "no_valid_input", "unaligned"}
                    unverified_rows += not bad_bound and (integrity in {"", "unknown"}
                                                          or (integrity == "ok" and unchecked_bound))
                    codec = row.get("codec" if paired else "selection", "unknown")
                    if category == "passed":
                        passed += 1
                    elif category == "failed":
                        failed += 1
                        failed_codecs[codec] += 1
                    elif category == "skipped":
                        skipped += 1
                        skipped_codecs[codec] += 1
                    else:
                        invalid_status_values.add(current_status)
                if not paired and passed and not {"integrity_status", "bound_met"}.issubset(header):
                    csv_errors.append(f"{path.name}: missing result quality columns")
        except (OSError, EOFError, csv.Error, UnicodeError) as exc:
            csv_errors.append(f"{path.name}: {exc}")
        if wave in expected and rows != expected[wave]["rows"]:
            csv_errors.append(f"{path.name}: expected {expected[wave]['rows']} rows, found {rows}")
        per_wave.append({"wave": wave, "file": f"results/{path.name}", "rows": rows, "passed": passed,
                         "failed": failed, "skipped": skipped, "integrity_ok": integrity_ok,
                         "bound_met_false": bound_false, "size_bytes": path.stat().st_size if path.is_file() else 0})
    total = sum(wave["rows"] for wave in per_wave)
    passed_rows, failed_rows, skipped_rows = (sum(wave[key] for wave in per_wave)
                                              for key in ("passed", "failed", "skipped"))
    all_failed_waves = [wave["wave"] for wave in per_wave if wave["rows"] and wave["failed"] == wave["rows"]]
    csv_structure_ok = not (csv_errors or malformed_rows or invalid_status_values or invalid_integrity_values or invalid_bound_values)
    scheduler_ok = process_ok and not (failed_chunks or all_failed_waves)
    codec_quality_summary = {
        "silent_corruption_rows": integrity_counts["silent_corruption"],
        "length_mismatch_rows": integrity_counts["length_mismatch"],
        "bound_violated_rows": sum(wave["bound_met_false"] for wave in per_wave),
        "unverified_rows": unverified_rows,
    }
    quality_issues = any(codec_quality_summary[key] for key in ("silent_corruption_rows", "length_mismatch_rows", "bound_violated_rows"))
    return {
        "status": "passed" if csv_structure_ok and scheduler_ok and (passed_rows or not failed_rows) else "failed",
        "integrity_status": "corrupted" if not csv_structure_ok else "degraded" if quality_issues else "ok",
        "csv_structure_ok": csv_structure_ok,
        "scheduler_ok": scheduler_ok,
        "codec_quality_summary": codec_quality_summary,
        "wave_all_failed": bool(all_failed_waves),
        "all_failed_waves": all_failed_waves,
        "total_rows": total,
        "passed_rows": passed_rows,
        "failed_rows": failed_rows,
        "skipped_rows": skipped_rows,
        "pass_rate": passed_rows / total if total else 0.0,
        "malformed_rows": malformed_rows,
        "csv_errors": csv_errors,
        "invalid_status_values": sorted(invalid_status_values),
        "invalid_integrity_values": sorted(invalid_integrity_values),
        "invalid_bound_values": sorted(invalid_bound_values),
        "status_counts": dict(status_counts),
        "integrity_status_counts": dict(integrity_counts),
        "bound_met_counts": dict(bound_counts),
        "top_failed_codecs": failed_codecs.most_common(10),
        "top_skipped_codecs": skipped_codecs.most_common(10),
        "per_wave": per_wave,
        "failed_chunks": failed_chunks,
        **({"excluded_input_files": excluded_files} if paired else {}),
    }


def _write_wave_index(output, rows):
    target = Path(output) / "results" / "wave_index.csv"
    target.parent.mkdir(parents=True, exist_ok=True)
    fields = ["wave", "file", "rows", "passed", "failed", "skipped", "integrity_ok", "bound_met_false", "size_bytes"]
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(target)


def _format_bytes(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def _summary(output, manifest, audit, *, keep_case_artifacts):
    hw = manifest.get("hardware", {})
    mem_total = hw.get("mem_total_gb")
    mem_text = f"{mem_total:.1f} GiB RAM" if isinstance(mem_total, (int, float)) else "unknown RAM"
    hw_text = f"{hw.get('physical_cores', '?')} physical cores / {hw.get('logical_cpus', '?')} logical CPUs / {mem_text}"
    lines = [
        "# TSCB Benchmark Summary", "",
        f"- Run status: **{manifest.get('status')}**",
        f"- Profile: `{manifest.get('profile')}`",
        f"- Git commit: `{manifest.get('git_commit')}`",
        f"- Build variant: `{manifest.get('build_variant')}`",
        f"- Duration: {manifest.get('duration_seconds', 0):.2f}s",
        f"- Hardware: {hw_text}",
        f"- OOM events: {manifest.get('oom_events', 0)}",
        f"- Fallback events: {len(manifest.get('fallback_events', []))}",
        f"- Artifact retention: `{keep_case_artifacts}`",
        f"- CSV structure valid: `{audit['csv_structure_ok']}`",
        f"- Scheduler execution complete: `{audit['scheduler_ok']}`",
        f"- Result integrity: `{audit['integrity_status']}`",
    ]
    if "excluded_input_files" in audit:
        lines.append(f"- Excluded input files: {audit['excluded_input_files']}")
    lines.extend([
        "",
        "| Wave | Result File | Rows | Passed | Failed | Skipped | Integrity OK | Bound Violated | Size |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for wave in audit.get("per_wave", []):
        lines.append(
            f"| {wave['wave']} | `{wave['file']}` | {wave['rows']} | {wave['passed']} | "
            f"{wave['failed']} | {wave['skipped']} | {wave['integrity_ok']} | "
            f"{wave['bound_met_false']} | {_format_bytes(wave['size_bytes'])} |"
        )
    lines.extend([
        "", "## Status breakdown", "", f"`{audit.get('status_counts', {})}`",
        "", "## Integrity breakdown", "", f"`{audit.get('integrity_status_counts', {})}`",
        "", "## Codec quality", "", f"`{audit['codec_quality_summary']}`",
        "", "## Bound breakdown", "", f"`{audit.get('bound_met_counts', {})}`",
        "", "## Top Failed Codecs", "", f"`{audit.get('top_failed_codecs', [])}`",
        "", "## Top Skipped Codecs", "", f"`{audit.get('top_skipped_codecs', [])}`",
        "", "## Directory guide", "", "- `results/` contains merged wave tables and `wave_index.csv`.",
        "- `run_manifest.json` contains provenance, hardware, and limits.",
        "- `audit_summary.json` contains machine-readable audit results.",
        "- `_work/scheduler_state.json` contains resume state.",
    ])
    lines.append("- `failures/` contains failed-case diagnostics." if (Path(output) / "failures").exists() else "- No failures directory was created.")
    if (Path(output) / "joined").exists():
        lines.append("- `joined/` contains benchmark tables enriched with feature columns.")
    _atomic_write(Path(output) / "SUMMARY.md", "\n".join(lines) + "\n")


def _manifest(plan, output, state, status, started, build_dir, keep_case_artifacts, keep_work, join_summary=None):
    result = {
        "status": status,
        "profile": plan.profile,
        "limits": plan.limits,
        "cli_args": plan.args,
        "git_commit": _git_commit(),
        "build_variant": "instrumented" if build_dir and is_instrumented_build(build_dir) else "native",
        "hardware": {
            "physical_cores": physical_core_count(allow_ht=bool(plan.args.get("allow_ht", False))),
            "logical_cpus": os.cpu_count(),
            "mem_total_gb": _mem_total_gb(),
            "mem_available_gb": _mem_available_gb(),
        },
        "oom_events": state.get("oom_events", 0),
        "fallback_events": state.get("fallback_events", []),
        "keep_case_artifacts": keep_case_artifacts,
        "keep_work": keep_work,
        "outputs": {
            "summary": "SUMMARY.md",
            "manifest": "run_manifest.json",
            "audit": "audit_summary.json",
            "wave_index": "results/wave_index.csv",
            "results": "results/",
        },
        "duration_seconds": time.time() - started,
    }

    if join_summary is not None:
        result["outputs"]["joined"] = "joined/"
        result["join_summary"] = {key: join_summary[key] for key in ("total_rows", "matched_any_rows", "match_rate", "added_feature_columns_count")}
    return result


def run_plan(plan: BenchPlan, output: Path, *, resume=True, min_free_ram_gb=6.0, build_dir=None, timeout=None, model=None, keep_case_artifacts="compact", keep_work=False, join_features: Path | None = None):
    output = Path(output)
    effective_build = Path(build_dir) if build_dir else (ROOT / "build")
    if plan.require_native_build and is_instrumented_build(effective_build):
        raise ValueError("profile requires a non-instrumented native build")
    output.mkdir(parents=True, exist_ok=True)
    (output / "_work").mkdir(exist_ok=True)
    started = time.time()
    if keep_case_artifacts not in {"compact", "failed", "none", "all"}:
        raise ValueError("invalid keep_case_artifacts")

    if plan.profile == "patched-compare":
        import numpy as np

        paths = []
        for item in plan.items:
            path = Path(item.path)
            if path.suffix.lower() != ".npy" or item.columns != 1 or item.layout not in {"v", "1d_values"}:
                continue
            values = np.load(path, mmap_mode="r", allow_pickle=False)
            if values.ndim == 1 and values.size and values.dtype.kind in "iuf":
                paths.append(str(path.resolve()))
        paired = output / "results" / "patched_compare.csv"
        paired.parent.mkdir(parents=True, exist_ok=True)
        paired.unlink(missing_ok=True)
        process = subprocess.run(
            [sys.executable, "-m", "analysis.patched_codecs.run_paired", "--output", str(paired), "--files", *paths],
            cwd=str(ROOT), capture_output=True, text=True, timeout=timeout,
        )
        audit = _audit(output, paired=True, process_ok=process.returncode == 0,
                       excluded_files=len(plan.items) - len(paths))
        status = audit["status"]
        state = {"status": status, "chunks": [], "merged_waves": {}, "oom_events": 0, "fallback_events": []}
        _write_json(output / "_work" / "scheduler_state.json", state)
        manifest = _manifest(plan, output, state, status, started, build_dir, keep_case_artifacts, keep_work)
        _write_json(output / "run_manifest.json", manifest)
        _write_json(output / "audit_summary.json", audit)
        _write_wave_index(output, audit["per_wave"])
        _summary(output, manifest, audit, keep_case_artifacts=keep_case_artifacts)
        return manifest

    state_path = output / "_work" / "scheduler_state.json"
    state = {"status": "running", "chunks": [], "merged_waves": {}, "oom_events": 0, "fallback_events": [], "started_at": started}
    if resume and state_path.is_file():
        try:
            state.update(json.loads(state_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
    for key, default in (("chunks", []), ("merged_waves", {}), ("oom_events", 0), ("fallback_events", [])):
        state.setdefault(key, default)
    chunks_root = output / "_work" / "chunks"
    chunks_root.mkdir(parents=True, exist_ok=True)
    wave_groups = {}
    wave_chunks = Counter()
    for chunk in plan.chunks:
        wave_groups.setdefault(chunk.wave, []).append(chunk)
        wave_chunks[chunk.wave] += 1

    queue = []
    finished_by_wave = Counter()

    def _upsert_chunk_state(chunk, entry):
        state["chunks"] = [
            item for item in state["chunks"]
            if not (item.get("wave") == chunk.wave and item.get("chunk") == chunk.index)
        ]
        state["chunks"].append(entry)

    for wave, chunks in wave_groups.items():
        result_path = output / "results" / f"{wave}.csv.gz"
        if resume and wave in state["merged_waves"] and result_path.is_file() and result_path.stat().st_size > 0:
            continue
        for chunk in chunks:
            directory = chunks_root / wave / f"chunk_{chunk.index:04d}"
            if resume and (directory / "chunk.done").is_file() and (directory / "chunk.csv").is_file():
                finished_by_wave[wave] += 1
                continue
            queue.append(chunk)
        if finished_by_wave[wave] == wave_chunks[wave]:
            merged = _merge_wave(output, wave, chunks, keep_case_artifacts=keep_case_artifacts, keep_work=keep_work)
            if merged:
                state["merged_waves"][wave] = merged
                _write_json(state_path, state)

    allow_ht = bool(plan.args.get("allow_ht", False))
    max_procs = max(1, min(plan.physical_core_budget, len(queue) or 1))
    requested_max = plan.args.get("max_procs")
    max_procs_limit = max(1, min(requested_max or plan.physical_core_budget, plan.physical_core_budget))
    groups = list(_core_groups(max_procs, allow_ht))
    free_groups = list(groups)
    active = {}
    cap = max_procs
    clean_streak = 0
    oom_streak = 0
    oom_ram_floor_gb = 0.0
    est_ram_gb = queue[0].estimated_ram_gb if queue else 1.0
    cooldown_until = 0.0

    def launch(chunk, affinity):
        chunk_dir = chunks_root / chunk.wave / f"chunk_{chunk.index:04d}"
        chunk_dir.mkdir(parents=True, exist_ok=True)
        spec_path = chunk_dir / "worker.json"
        _write_worker_spec(spec_path, chunk, chunk_dir, resume, affinity, plan, build_dir, keep_case_artifacts)
        force = chunk.force_subprocess or plan.execution_mode == "subprocess"
        env = os.environ.copy()
        env["TSCB_IN_PROCESS"] = "0" if force else "1"
        if timeout is not None:
            env["TSCB_CASE_TIMEOUT"] = str(timeout)
        command = [
            sys.executable, "-c",
            "from tscb.bench.scheduler import _worker; import sys; raise SystemExit(_worker(sys.argv[1]))",
            str(spec_path),
        ]
        if shutil.which("taskset") and affinity:
            command = ["taskset", "-c", ",".join(map(str, affinity)), *command]
        proc = subprocess.Popen(
            command, cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        return proc, chunk, affinity, time.time()

    state["status"] = "running"
    state["cap"] = cap
    state["est_ram_gb"] = est_ram_gb
    state["cooldown_until"] = cooldown_until
    _write_json(state_path, state)

    while queue or active:
        now = time.time()
        while (
            queue
            and len(active) < cap
            and free_groups
            and (now >= cooldown_until)
            and (_mem_available_gb() >= min_free_ram_gb + max(queue[0].estimated_ram_gb, oom_ram_floor_gb) or not active)
        ):
            chunk = queue.pop(0)
            est_ram_gb = max(chunk.estimated_ram_gb, oom_ram_floor_gb)
            affinity = free_groups.pop(0)
            proc, chunk, affinity, launched_at = launch(chunk, affinity)
            active[proc] = (chunk, affinity, launched_at)

        completed = []
        for proc, (chunk, affinity, launched_at) in list(active.items()):
            if proc.poll() is None:
                continue
            stdout, stderr = proc.communicate()
            tail = (stderr or stdout or "")[-4000:]
            completed.append((proc, chunk, affinity, proc.returncode, tail))

        if not completed:
            time.sleep(0.05)
            continue

        for proc, chunk, affinity, rc, tail in completed:
            del active[proc]
            free_groups.append(affinity)
            lower_tail = tail.lower()
            oom = rc in {-9, 137} or any(
                marker in lower_tail for marker in ("out of memory", "cannot allocate memory", "memoryerror")
            )
            crash = rc in {-6, -11} or any(
                marker in lower_tail for marker in ("double free", "segmentation fault")
            )
            if rc and (oom or crash) and getattr(chunk, "retry_count", 0) < 1:
                chunk.retry_count = getattr(chunk, "retry_count", 0) + 1
                chunk.force_subprocess = True
                queue.insert(0, chunk)
                if oom:
                    state["oom_events"] += 1
                    oom_streak += 1
                    cap = max(1, cap // 2)
                    cooldown_until = time.time() + min(60, 5 * oom_streak)
                    base_ram = max(chunk.estimated_ram_gb, oom_ram_floor_gb)
                    oom_ram_floor_gb = min(40.0, max(base_ram * 1.8, base_ram + 2.0))
                    est_ram_gb = oom_ram_floor_gb
                else:
                    state["fallback_events"].append({
                        "chunk": chunk.index,
                        "wave": chunk.wave,
                        "returncode": rc,
                        "log_tail": tail,
                    })
                _upsert_chunk_state(chunk, {
                    "chunk": chunk.index,
                    "wave": chunk.wave,
                    "status": "retry",
                    "returncode": rc,
                    "error": tail,
                })
                continue
            if rc:
                _upsert_chunk_state(chunk, {
                    "chunk": chunk.index,
                    "wave": chunk.wave,
                    "status": "failed",
                    "returncode": rc,
                    "error": tail,
                })
                clean_streak = 0
            else:
                _upsert_chunk_state(chunk, {
                    "chunk": chunk.index,
                    "wave": chunk.wave,
                    "status": "passed",
                    "cpu_affinity": list(affinity),
                })
                finished_by_wave[chunk.wave] += 1
                clean_streak += 1
                oom_streak = 0
                if finished_by_wave[chunk.wave] == wave_chunks[chunk.wave]:
                    merged = _merge_wave(
                        output,
                        chunk.wave,
                        wave_groups[chunk.wave],
                        keep_case_artifacts=keep_case_artifacts,
                        keep_work=keep_work,
                    )
                    if merged:
                        state["merged_waves"][chunk.wave] = merged

        if clean_streak >= 6 and _mem_available_gb() >= min_free_ram_gb + 6.0 and cap < max_procs_limit:
            cap += 1
            clean_streak = 0

        state["status"] = "running"
        state["cap"] = cap
        state["est_ram_gb"] = est_ram_gb
        state["cooldown_until"] = cooldown_until
        _write_json(state_path, state)

    failed_chunks = [entry for entry in state["chunks"] if entry.get("status") == "failed"]
    audit = _audit(output, state=state)
    status = state["status"] = audit["status"]
    state["finished_at"] = time.time()
    _write_json(state_path, state)
    if not failed_chunks and not keep_work and keep_case_artifacts != "all":
        shutil.rmtree(chunks_root, ignore_errors=True)
    _write_json(output / "audit_summary.json", audit)
    _write_wave_index(output, audit["per_wave"])
    join_summary = None
    if join_features is not None:
        join_summary = join_bench_with_features(output, Path(join_features), output / "joined")
    manifest = _manifest(plan, output, state, status, started, build_dir, keep_case_artifacts, keep_work, join_summary)
    _write_json(output / "run_manifest.json", manifest)
    _summary(output, manifest, audit, keep_case_artifacts=keep_case_artifacts)
    return manifest
