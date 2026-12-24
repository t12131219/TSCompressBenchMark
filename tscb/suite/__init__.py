from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import dataclass
import csv
import json
import multiprocessing
from pathlib import Path
import time

from .progress import Progress
from .. import catalog
from ..report import write as write_report
from ..inputs.assessment import InputAssessmentError, SourceInputReject
from ..runner.execute import check, check_window, load_config, resolve_external_axis, recover, run
from ..runner import parallel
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
    selection: str | None = None
    description: dict | None = None
    incompatible: str | None = None
    policy: str | None = None
    threads: int | None = None


def case_reason(case, key):
    if key not in case:
        return None
    value = case[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"suite case {case['name']!r}: {key} must be a nonempty string")
    return value.strip()


def _batch_config(case, doc):
    dataset = case['dataset']
    doc.pop('preset', None)
    thread_key = parallel.thread_parameter(str(doc['selection']))
    if dataset is not None:
        # A replacement data source does not inherit columns or axes tied to the original file.
        for key in ('source', 'fixture', 'value_column', 'coordinate_column', 'time_axis', 'skip_rows'):
            doc['input'].pop(key, None)
    for changes in (dataset or {}, *case['overrides']):
        if thread_key is not None:
            if 'native_threads' in changes.get('execution', {}) and thread_key not in changes.get('params', {}):
                doc.get('params', {}).pop(thread_key, None)
            elif thread_key in changes.get('params', {}) and 'native_threads' not in changes.get('execution', {}):
                doc.get('execution', {}).pop('native_threads', None)
        for section in ('input', 'execution', 'delivery', 'params'):
            if section in changes:
                doc[section] = {**doc.get(section, {}), **changes[section]}
        for key in ('repetitions', 'min_encode_ms', 'min_decode_ms'):
            if key in changes:
                doc[key] = changes[key]
    inp = doc['input']
    if 'time_column' in inp:
        column = inp.pop('time_column')
        if 'source' not in inp or inp['source']['format'] == 'bytes':
            raise ValueError('--time-column requires a CSV, TXT or structured NPY source')
        source = inp['source'] = dict(inp['source'])
        source['time'] = {**source.get('time', {'unit': 'unix_ms'}), 'column': column}
        inp.pop('time_axis', None)


def plan(config: Path | dict, root=None, *, describe=False):
    root = root or Path(__file__).resolve().parents[2]
    spec = config if isinstance(config, dict) else json.loads(config.read_text(encoding="utf-8"))
    directory = root if isinstance(config, dict) else config.resolve().parent
    batch = isinstance(config, dict) and spec.get("batch", False)
    budget = parallel.cpu_budget(spec.get("cpu_budget"))
    workers = spec.get("workers", 1)
    if type(workers) is not int or not 1 <= workers <= budget:
        raise ValueError(f"workers must be an integer in [1, {budget}]")
    cases = spec.get("cases")
    rows = catalog.registry(root) if "select" in spec or describe or batch else None
    filters = catalog.criteria(spec["select"], rows) if "select" in spec else None
    if "cases" not in spec and filters is not None:
        cases = list(catalog.representatives(root, rows))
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
            selection = case.get("selection")
            if selection is None and "config" in case:
                skipped_doc, _ = load_config(directory / case["config"])
                selection = skipped_doc["selection"]
            if filters is None:
                documents.append(Case(name, skip_reason=skip, selection=str(selection) if selection is not None else None))
            elif selection is not None and str(selection) in rows:
                tags = catalog.intrinsic(rows[str(selection)], {})
                tags = {key: tags[key] for key in ("family", "domain", "mechanism")}
                if catalog.matches(tags, filters):
                    documents.append(Case(name, skip_reason=skip, selection=str(selection), description={"tags": tags}))
            continue
        path = directory / case["config"]
        doc, _ = load_config(path)
        for key in ("params", "execution", "input", "delivery"):
            if key in case:
                changes = dict(case[key])
                if key == "input":
                    if changes.keys() - {"skip_rows", "max_rows", "value_column", "time_axis", "impute", "missing_policy"}:
                        raise ValueError("suite input overrides must refer to the configured data source")
                    resolve_external_axis(changes, directory)
                if key == "params" and "model" in changes:
                    changes["model"] = str((directory / changes["model"]).resolve())
                doc[key] = {**doc.get(key, {}), **changes}
        if "repetitions" in case:
            doc["repetitions"] = case["repetitions"]
        selection = str(doc["selection"])
        description = None
        policy = spec['incompatible'] if batch and case['dataset'] else None
        incompatible, threads = None, None
        training = directory / case["training"] if "training" in case else None
        if batch:
            overrides = {k: v for layer in (case['dataset'] or {}, *case['overrides'])
                         for k, v in layer.get('params', {}).items()}
            if 'model' in overrides:
                training = None
            if filters is not None:
                params = {**doc.get('params', {}), **overrides}
                if not catalog.matches(catalog.intrinsic(rows[selection], params), filters, partial=True):
                    continue
        prepared = None
        try:
            if batch:
                _batch_config(case, doc)
            doc['execution'] = dict(doc.get('execution', {}),
                                    cpu_budget=min(budget, parallel.cpu_budget(doc.get('execution', {}).get('cpu_budget'))))
        except ValueError as exc:
            if policy is None:
                raise
            incompatible = str(exc)
        try:
            if rows is not None and selection in rows:
                tags = catalog.intrinsic(rows[selection], doc.get("params", {}))
                if filters is not None and not catalog.matches(tags, filters, partial=True):
                    continue
                prepared = catalog.prepare(doc, path, root=root, configure_execution=False) if policy else None
                description = catalog.describe_case(root, rows[selection], doc, path, prepared=prepared)
        except (ValueError, RuntimeError, OSError, csv.Error) as exc:
            if rows is None or selection not in rows:
                raise
            tags = catalog.intrinsic(rows[selection], doc.get('params', {}))
            tags['type'] = {'group': 'unknown'}
            if batch:
                tags['input'] = (catalog.input_tags(prepared[1]) if prepared is not None
                                 else {'format': doc['input'].get('source', {}).get('format')})
            description = {'tags': tags, 'input_error': str(exc), 'input': doc['input']}
            if policy and incompatible is None:
                incompatible = str(exc)
        if filters is not None:
            if description is None:
                raise ValueError(f"suite case {name!r}: unknown selection {selection!r}")
            if not catalog.matches(description['tags'], filters):
                continue
        if batch:
            dataset = case['dataset']
            source = doc['input'].get('source', {})
            dataset_name = dataset['name'] if dataset else doc['input'].get('fixture', {}).get('dataset')
            origins = {'base': str(path), 'data': dataset['origin'] if dataset else 'base',
                       'overrides': case['override_sources']}
            if dataset and 'manifest' in dataset:
                origins['manifest'] = dataset['manifest']
            if training:
                origins['training'] = str(training)
            description.update(algorithm=rows[selection]['algorithm'], config=str(path),
                               dataset=dataset_name or Path(source.get('path', '')).name,
                               configuration_sources=origins, execution=doc.get('execution', {}),
                               repetitions=doc.get('repetitions', 3),
                               delivery={**doc.get('delivery', {}), **description.get('delivery', {})})
            for key in ('min_encode_ms', 'min_decode_ms'):
                if key in doc:
                    description[key] = doc[key]
        if policy and incompatible is None:
            try:
                parallel.configure(prepared[0])
                info = check_window(root, *prepared, verify_native=True, training=training)
                execution = info['execution']
                threads = execution.get('reserved_threads', execution['native_threads'])
                description['delivery']['time_fields'] = info['time_delivery']
            except (ValueError, RuntimeError, OSError, csv.Error) as exc:
                incompatible = str(exc)
        if incompatible and policy == 'fail':
            raise ValueError(f"suite case {name!r}: {incompatible}")
        documents.append(Case(name, doc, training, expected, selection=selection, description=description,
                              incompatible=incompatible, policy=policy, threads=threads))
    if filters is not None and not documents:
        source = "explicit cases" if "cases" in spec else "registered configurations"
        raise ValueError(f"no configurations match select among {len(cases)} {source}")
    return budget, workers, documents


def summary(documents):
    return {"selection_count": len({case.selection for case in documents if case.selection is not None}),
            "configuration_count": len(documents)}


def preview(root, config):
    _, _, documents = plan(config, root, describe=True)
    totals = summary(documents)
    if isinstance(config, dict) and config.get("batch"):
        totals.update(candidate_count=len(documents), incompatible_count=sum(bool(case.incompatible) for case in documents))
    return {**totals, "cases": [
        {"name": case.name, "selection": case.selection, **(case.description or {}),
         **({"skip_reason": case.skip_reason} if case.skip_reason else {}),
         **({"status": "incompatible", "reason": case.incompatible} if case.incompatible
            else {"status": "ready"} if case.policy else {})} for case in documents]}


def _failure(name, error):
    result = {"name": name, "status": "failed", "reason": str(error)}
    if isinstance(error, InputAssessmentError):
        result["input_status"] = error.status
    return result


def execute(root, config: Path | dict, output: Path, *, progress="off", progress_detail="algorithm", verify_delivery=False):
    budget, workers, documents = plan(config, root, describe=True)
    registry = json.loads((root / "configs/codecs/registry.json").read_text(encoding="utf-8"))["selections"]
    display = Progress(registry, [(case.name, case.selection) for case in documents], progress, progress_detail)
    display.start()
    try:
        result = _execute(root, output, budget, workers, documents, display, verify_delivery)
    except KeyboardInterrupt:
        display.finish(interrupted=True)
        raise
    display.finish()
    return result


def _execute(root, output, budget, workers, documents, display, verify_delivery):
    output.mkdir(parents=True, exist_ok=False)
    configs = output / "configs"
    configs.mkdir()
    pending, active, results = [], {}, {}
    def complete(name, result):
        results[name] = result
        display.set(name, "finished", result["status"])

    preparation_started = time.perf_counter_ns()
    for case in documents:
        name, doc = case.name, case.document
        if case.incompatible:
            complete(name, {"name": name, "status": "incompatible", "reason": case.incompatible})
            continue
        if case.skip_reason:
            complete(name, {"name": name, "status": "skipped", "reason": case.skip_reason})
            continue
        display.set(name, "input check")
        path = configs / f"{name}.json"
        try:
            if case.training is not None:
                trained = train(root, case.training, output / "models" / name, cpu_budget_limit=budget)
                doc["params"]["model"] = trained["model"]
            write_json(path, doc)
        except (ValueError, RuntimeError, OSError) as exc:
            complete(name, _failure(name, exc))
            continue
        if case.threads is not None and case.training is None:
            pending.append((name, path, case.threads))
            display.set(name, "queued")
            continue
        try:
            info = check(path, root)
        except (ValueError, RuntimeError, OSError) as exc:
            if (isinstance(exc, SourceInputReject) and case.expect_rejection
                    and case.expect_rejection in str(exc)):
                complete(name, {"name": name, "status": "rejected_as_expected", "reason": str(exc),
                                "input_status": exc.status})
            elif case.policy:
                if case.policy == "fail":
                    raise ValueError(f"suite case {name!r}: {exc}") from exc
                complete(name, {"name": name, "status": "incompatible", "reason": str(exc)})
            else:
                complete(name, _failure(name, exc))
        else:
            if case.expect_rejection:
                complete(name, _failure(name, f"input was accepted; expected rejection containing {case.expect_rejection!r}"))
            else:
                execution = info["execution"]
                pending.append((name, path, execution.get("reserved_threads", execution["native_threads"])))
                display.set(name, "queued")

    started = time.perf_counter_ns()
    preparation_ns = started - preparation_started
    peak_tasks = peak_reserved_threads = 0
    pool_args = {"max_workers": workers, "mp_context": multiprocessing.get_context("spawn")}
    with ProcessPoolExecutor(**pool_args) as pool:
        while pending or active:
            used = sum(threads for _, threads, _, _ in active.values())
            while len(active) < workers:
                index = next((i for i, (_, _, threads) in enumerate(pending) if used + threads <= budget), None)
                if index is None:
                    break
                name, path, threads = pending.pop(index)
                display.set(name, "encode and decode")
                future = pool.submit(run, root, path, output / name)
                active[future] = name, threads, "run", None
                used += threads
            peak_tasks = max(peak_tasks, len(active))
            peak_reserved_threads = max(peak_reserved_threads, used)
            if not active:
                break
            finished, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in finished:
                name, threads, operation, row = active.pop(future)
                destination = output / name
                try:
                    record = future.result()
                except (ValueError, RuntimeError, OSError) as exc:
                    complete(name, _failure(name, exc))
                    continue
                if operation == "run":
                    row = {"name": name, "status": record["status"], "record": f"{name}/records.json",
                           "input_bytes": record["input_bytes"], "native_threads": threads}
                    if verify_delivery and row["status"] == "passed":
                        display.set(name, "independent recovery")
                        execution = record["execution"]
                        recovery_options = {"layout_simd": execution.get("layout_simd_requested")}
                        if record.get("column_delivery", {}).get("origin") == "framework":
                            recovery_options.update(external_workers=execution["external_workers"],
                                                    cpu_budget=execution["cpu_budget"])
                        next_task = pool.submit(recover, root, destination, destination / "restored.bin", **recovery_options)
                        active[next_task] = name, threads, "recover", row
                    else:
                        complete(name, row)
                elif operation == "recover":
                    write_json(destination / "recovery.json", record)
                    display.set(name, "generate report")
                    next_task = pool.submit(write_report, destination, destination / "report.csv")
                    active[next_task] = name, threads, "report", row
                else:
                    complete(name, row)
    elapsed = time.perf_counter_ns() - started
    rows = [{"selection": case.selection, **(case.description or {}), **results[case.name]} for case in documents]
    statuses = {r["status"] for r in rows}
    status = "failed" if "failed" in statuses else "skipped" if statuses and statuses <= {"skipped", "incompatible"} else "passed"
    input_bytes = sum(r.get("input_bytes", 0) for r in rows)
    result = {"status": status, **summary(documents),
              "cpu_budget": budget, "workers_requested": workers, "peak_external_tasks": peak_tasks,
              "peak_reserved_native_threads": peak_reserved_threads,
              "preparation_ns": preparation_ns, "batch_wall_ns": elapsed, "input_bytes": input_bytes,
              "batch_bytes_per_second": input_bytes * 1_000_000_000 / elapsed, "cases": rows}
    if any("configuration_sources" in row for row in rows):
        result.update(candidate_count=len(rows), success_count=sum(r["status"] == "passed" for r in rows),
                      incompatible_count=sum(r["status"] == "incompatible" for r in rows),
                      failure_count=sum(r["status"] == "failed" for r in rows))
    write_json(output / "records.json", result)
    return result
