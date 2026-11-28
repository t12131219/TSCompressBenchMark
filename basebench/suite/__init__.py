from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass
import json
import multiprocessing
from pathlib import Path
import time

from ..inputs.assessment import InputAssessmentError, SourceInputReject
from ..runner.execute import check, load_config, resolve_external_axis, run
from ..runner.parallel import cpu_budget
from ..runner.series import train


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@dataclass
class Case:
    name: str
    document: dict | None = None
    training: Path | None = None
    expect_rejection: str | None = None
    skip_reason: str | None = None


def case_reason(case, key):
    if key not in case:
        return None
    value = case[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"suite case {case['name']!r}: {key} must be a nonempty string")
    return value.strip()


def plan(config: Path):
    spec = json.loads(config.read_text(encoding="utf-8"))
    budget = cpu_budget(spec.get("cpu_budget"))
    workers = spec.get("workers", 1)
    if type(workers) is not int or not 1 <= workers <= budget:
        raise ValueError(f"workers must be an integer in [1, {budget}]")
    cases = spec.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("suite requires a nonempty cases list")
    names, documents = set(), []
    for case in cases:
        name = case["name"]
        if not isinstance(name, str) or not name or name.startswith(".") or Path(name).name != name or name in names | {"configs", "models", "records.json"}:
            raise ValueError(f"suite case name must be a unique directory name: {name!r}")
        names.add(name)
        expected = case_reason(case, "expect_rejection")
        skip = case_reason(case, "skip_reason")
        if skip:
            if expected:
                raise ValueError(f"suite case {name!r}: choose either skip_reason or expect_rejection")
            documents.append(Case(name, skip_reason=skip))
            continue
        doc, _ = load_config(config.parent / case["config"])
        for key in ("params", "execution", "input"):
            if key in case:
                changes = dict(case[key])
                if key == "input":
                    if changes.keys() - {"skip_rows", "max_rows", "value_column", "time_axis", "impute", "missing_policy"}:
                        raise ValueError("suite input overrides must refer to the configured data source")
                    resolve_external_axis(changes, config.parent)
                if key == "params" and "model" in changes:
                    changes["model"] = str((config.parent / changes["model"]).resolve())
                doc[key] = {**doc.get(key, {}), **changes}
        if "repetitions" in case:
            doc["repetitions"] = case["repetitions"]
        doc["execution"] = dict(doc.get("execution", {}), cpu_budget=min(budget, cpu_budget(doc.get("execution", {}).get("cpu_budget"))))
        training = config.parent / case["training"] if "training" in case else None
        documents.append(Case(name, doc, training, expected))
    return budget, workers, documents


def _failure(name, error):
    result = {"name": name, "status": "failed", "reason": str(error)}
    if isinstance(error, InputAssessmentError):
        result["input_status"] = error.status
    return result


def execute(root, config: Path, output: Path):
    budget, workers, documents = plan(config.resolve())
    output.mkdir(parents=True, exist_ok=False)
    configs = output / "configs"
    configs.mkdir()
    pending, active, results = [], {}, {}
    preparation_started = time.perf_counter_ns()
    for case in documents:
        name, doc = case.name, case.document
        if case.skip_reason:
            results[name] = {"name": name, "status": "skipped", "reason": case.skip_reason}
            continue
        path = configs / f"{name}.json"
        try:
            if case.training is not None:
                trained = train(root, case.training, output / "models" / name, cpu_budget_limit=budget)
                doc["params"]["model"] = trained["model"]
            write_json(path, doc)
        except (ValueError, RuntimeError, OSError) as exc:
            results[name] = _failure(name, exc)
            continue
        try:
            info = check(path, root)
        except (ValueError, RuntimeError, OSError) as exc:
            if (isinstance(exc, SourceInputReject) and case.expect_rejection
                    and case.expect_rejection in str(exc)):
                results[name] = {"name": name, "status": "rejected_as_expected", "reason": str(exc),
                                 "input_status": exc.status}
            else:
                results[name] = _failure(name, exc)
        else:
            if case.expect_rejection:
                results[name] = _failure(name, f"input was accepted; expected rejection containing {case.expect_rejection!r}")
            else:
                pending.append((name, path, info["execution"]["native_threads"]))

    started = time.perf_counter_ns()
    preparation_ns = started - preparation_started
    peak_tasks = peak_reserved_threads = 0
    pool_args = {"max_workers": workers, "mp_context": multiprocessing.get_context("spawn")}
    with ProcessPoolExecutor(**pool_args) as pool:
        while pending or active:
            used = sum(threads for _, threads in active.values())
            while len(active) < workers:
                index = next((i for i, (_, _, threads) in enumerate(pending) if used + threads <= budget), None)
                if index is None:
                    break
                name, path, threads = pending.pop(index)
                future = pool.submit(run, root, path, output / name)
                active[future] = name, threads
                used += threads
            peak_tasks = max(peak_tasks, len(active))
            peak_reserved_threads = max(peak_reserved_threads, used)
            if not active:
                break
            finished, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                name, threads = active.pop(future)
                try:
                    record = future.result()
                    results[name] = {"name": name, "status": record["status"], "record": f"{name}/records.json",
                                     "input_bytes": record["input_bytes"], "native_threads": threads}
                except (ValueError, RuntimeError, OSError) as exc:
                    results[name] = _failure(name, exc)
    elapsed = time.perf_counter_ns() - started
    rows = [results[case.name] for case in documents]
    statuses = {r["status"] for r in rows}
    status = "failed" if "failed" in statuses else "skipped" if statuses == {"skipped"} else "passed"
    input_bytes = sum(r.get("input_bytes", 0) for r in rows)
    result = {"status": status,
              "cpu_budget": budget, "workers_requested": workers, "peak_external_tasks": peak_tasks,
              "peak_reserved_native_threads": peak_reserved_threads,
              "preparation_ns": preparation_ns, "batch_wall_ns": elapsed, "input_bytes": input_bytes,
              "batch_bytes_per_second": input_bytes * 1_000_000_000 / elapsed, "cases": rows}
    write_json(output / "records.json", result)
    return result
