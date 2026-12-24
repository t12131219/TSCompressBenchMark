from __future__ import annotations

import os


def cpu_budget(requested=None):
    available = len(os.sched_getaffinity(0))
    budget = available if requested is None else requested
    if type(budget) is not int or not 1 <= budget <= available:
        raise ValueError(f"cpu_budget must be an integer in [1, {available}]")
    return budget


def thread_parameter(selection):
    if selection in {'39', '81', '82'}:
        return 'threads'
    if selection == '40':
        return 'workers'
    if selection in {'31', '42', '46', '47', '93'}:
        return 'native_threads'
    return None


def configure(document):
    execution = document.get("execution", {})
    if not isinstance(execution, dict) or execution.keys() - {
        "cpu_budget", "native_threads", "backend", "external_workers", "layout_simd",
        "warmup", "cache_regime", "llc_bytes",
    }:
        raise ValueError(
            "execution permits cpu_budget, native_threads, backend, external_workers, "
            "layout_simd, warmup, cache_regime and llc_bytes"
        )
    params = document.setdefault("params", {})
    selection = str(document.get("selection", ""))
    if "native_threads" in execution:
        threads = execution["native_threads"]
        if type(threads) is not int or threads < 1:
            raise ValueError("execution.native_threads must be a positive integer")
        key = thread_parameter(selection)
        if key is not None:
            value = threads - 1 if selection == '40' else threads
            if key in params and params[key] != value:
                raise ValueError(f"execution.native_threads conflicts with params.{key}")
            params[key] = value
        elif threads != 1:
            raise ValueError(f"selection {selection} does not expose native threading")
    if "backend" in execution and selection in {"9", "10", "14", "15", "31"}:
        backend = execution["backend"]
        if "backend" in params and params["backend"] != backend:
            raise ValueError("execution.backend conflicts with params.backend")
        params["backend"] = backend


def describe(document, info):
    execution = document.get("execution", {})
    budget = cpu_budget(execution.get("cpu_budget"))
    threads = max(info.get("native_threads", 1), info.get("decode_threads", 1))
    requested = execution.get("backend", document.get("params", {}).get("backend", "auto"))
    actual = info.get("backend", "scalar")
    if requested not in ("auto", actual):
        raise ValueError(f"selection {info['selection']} implements backend {actual}, not {requested}")
    if threads > budget:
        raise ValueError(f"selection {info['selection']} requests {threads} native threads with CPU budget {budget}")
    return {"cpu_budget": budget, "external_tasks": 1, "native_threads": threads,
            "requested_backend": requested, "backend": actual}
