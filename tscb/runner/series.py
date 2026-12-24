from __future__ import annotations

import json
import math
import struct
from pathlib import Path

from ..metrics.stages import adapter_stage, input_preparation_stages
from .native import int_option, measure
from . import abba, cameo, corad, mixsim, parallel, transforms

FAMILIES = {selection: module for module in (abba, cameo, mixsim, transforms) for selection in module.CODECS}
CODECS = {selection: family.CODECS[selection] for selection, family in FAMILIES.items()}


def inspect(selection, values, rows, params, timestamps, dtype="float64"):
    codec, family = CODECS[selection], FAMILIES[selection]
    minimum = 2 if selection in {"43", "62"} else 1
    limit = cameo.DCT_LIMIT if selection == "53" else family.LIMIT
    if not minimum <= rows <= limit:
        raise ValueError(f"{codec} requires {minimum} to {limit} rows per window")
    if selection == "53":
        if any(not math.isfinite(x) for x, in struct.iter_unpack(cameo.DCT_TYPES[dtype], values)):
            raise ValueError(f"DCT requires finite {dtype} values")
        return cameo.options(selection, params)
    if family is transforms:
        settings = transforms.options(selection, params, values, dtype)
        transforms.validate(selection, values, settings, dtype)
        return settings
    fill = selection == "43" or selection == "42" and "fillm" in params
    if any((not math.isfinite(x) and not (fill and math.isnan(x))) or abs(x) > 1e150
           for x, in struct.iter_unpack("<d", values)):
        raise ValueError(f"{codec} requires float64 values with magnitudes up to 1e150")
    if fill:
        settings = family.options(selection, params)
        method = settings["fill_value"] if selection == "43" else settings["fillm"]
        if method in ("mean", "median") and all(math.isnan(x) for x, in struct.iter_unpack("<d", values)):
            raise ValueError(f"{codec} mean/median requires at least one observed value")
        return settings
    if family is mixsim:
        return mixsim.options(selection, params, timestamps)
    settings = family.options(selection, params)
    if selection in cameo.PREFIX_SELECTIONS and "kappa" in settings:
        settings["codec_input_rows"] = cameo.line_prefix_rows(rows, settings)
    return settings


def open_codec(root, selection, dtype="float64"):
    family = FAMILIES[selection]
    if selection == "53" or family is transforms:
        return family.Codec(root, selection, dtype)
    return family.Codec(root, selection)


def quality(values, restored, dtype="float64"):
    fmt = "<f" if dtype == "float32" else "<d"
    errors = [abs(x - y) for (x,), (y,) in zip(struct.iter_unpack(fmt, values),
              struct.iter_unpack(fmt, restored), strict=True)]
    if any(not math.isfinite(v) for v in errors):
        raise RuntimeError("codec produced a nonfinite reconstruction error")
    maximum = max(errors)
    rmse = maximum * math.sqrt(math.fsum((v / maximum) ** 2 for v in errors) / len(errors)) if maximum else 0.0
    return {"bitwise_exact": values == restored, "max_abs_error": maximum,
            "rmse": rmse, "compared_values": len(errors)}


def train(root, config_path, output: Path, *, cpu_budget_limit=None):
    from .execute import _inspect, _input_for, load_config, load_window, prepare

    input_stages = []
    document, prepared, load_ns = prepare(config_path, project_root=root, input_stages=input_stages)
    selection = str(document.get("selection"))
    if selection not in {"28", "29", "43", "80", "40"} or "model" in document.get("params", {}):
        raise ValueError("train requires selection 28, 29, 40, 43 or 80 and no existing model")
    if selection == "28" and document.get("params", {}).get("operation") == "symbols16":
        raise ValueError("FSE symbols16 builds its coding table during compression; train accepts byte windows")
    if cpu_budget_limit is not None:
        execution = document.setdefault("execution", {})
        execution["cpu_budget"] = min(cpu_budget_limit, parallel.cpu_budget(execution.get("cpu_budget")))
    settings = _inspect(document, prepared, load_ns)
    params = document.get("training", {})
    if not isinstance(params, dict):
        raise ValueError("training must be an object")
    for stage in input_stages:
        stage.pop("reused_by", None)
    stages = input_preparation_stages(load_ns, settings["input_bytes"], input_stages)
    if selection == "43":
        for stage in stages:
            stage["series"] = 1
    stats = None
    fit_threads = 1
    fit_fields = {}
    if selection in {"28", "29", "40"}:
        from .lzbench_extended import Codec
        from .entropy import Entropy
        _, _, data, _ = _input_for(document, prepared)
        training_steps = []
        model_bytes, trained = (Codec(root, selection).train(data, params, stages=training_steps) if selection == "40"
                                else Entropy(root).train(selection, data, params, stages=training_steps))
        output.mkdir(parents=True, exist_ok=False)
        destination = output / "model.bin"
        _, written = measure(destination.write_bytes, model_bytes)
        stages.extend(step for step in training_steps if step['name'] == 'dictionary_prepare_samples')
        stages.append({"name": "dictionary_fit", "scope": "native_training", "direction": "forward", "calls": 1,
                       "wall_ns": trained.wall_ns, "cpu_ns": trained.cpu_ns, "native_threads": 1,
                       "input_bytes": len(data), "output_bytes": len(model_bytes) if selection == "40" else None})
        stages.extend(step for step in training_steps if step['name'] != 'dictionary_prepare_samples')
        stages.append({**adapter_stage("dictionary_write", "forward", [
            (written.wall_ns, written.cpu_ns, len(model_bytes), len(model_bytes), None)]), "scope": "delivery"})
        record = {"status": "passed", "selection": selection, "codec": settings["codec"], "format": "Zstandard dictionary" if selection == "40" else "ETB1",
                  "model_bytes": len(model_bytes), "model": str(destination.resolve()), "rows": prepared.shape[0],
                  "columns": list(prepared.columns), "training": params, "performance": {"stages": stages},
                  "input_representation": settings["input_representation"],
                  "cpu_budget": settings["execution"]["cpu_budget"]}
        if "byte_value_schema" in settings:
            record["byte_value_schema"] = settings["byte_value_schema"]
        (output / "records.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return record
    if selection == "80":
        model, trained, dictionary_bytes, layout, preparation, stats = corad.Codec(root, selection).train(
            prepared.values, *prepared.shape, settings, params)
        if layout:
            timing, before, after, size = layout
            stages.append(adapter_stage("column_major_layout", "forward",
                                        [(timing.wall_ns, timing.cpu_ns, before, after, size)],
                                        copied_bytes=after, in_place=False))
        timing, before, after, size = preparation
        stages.append(adapter_stage("corad_prepare_training_tricklets", "forward",
                                    [(timing.wall_ns, timing.cpu_ns, before, after, size)],
                                    copied_bytes=after if params.get("normalize") == 0 else 0, in_place=False))
        fit_fields = {"input_bytes": after, "output_bytes": dictionary_bytes}
    else:
        windows = [prepared]
        more = params.get("series")
        if more is not None:
            if not isinstance(more, list) or not more:
                raise ValueError("training.series must be a nonempty list of additional input windows")
            for spec in more:
                extra, typed = load_config(config_path, {"selection": 43, "params": document["params"], "input": spec})
                extra_stages = []
                additional, ns = load_window(extra, typed, project_root=root, input_stages=extra_stages)
                additional_settings = _inspect(extra, additional, ns)
                windows.append(additional)
                for stage in input_preparation_stages(ns, additional_settings["input_bytes"], extra_stages):
                    stage.pop("reused_by", None)
                    stages.append({**stage, "series": len(windows)})
        budget = settings["execution"]["cpu_budget"]
        jobs = int_option(params, "n_jobs", 1, -budget, budget)
        if jobs == 0:
            raise ValueError("QABBA training.n_jobs must not be zero")
        threads = jobs if jobs > 0 else budget + 1 + jobs
        codec = abba.Codec(root, selection)
        parts, lengths = [], []
        for index, window in enumerate(windows, 1):
            data, rows = window.column(0), window.shape[0]
            if abba.needs_fill(data):
                data, fill = codec.fill(data, rows, settings["fill_value"])
                stages.extend({**stage, "series": index} for stage in abba.fill_stages("qabba_fill", [fill]))
            parts.append(data)
            lengths.append(rows)
        values = parts[0]
        if len(parts) > 1:
            values, packing = measure(b"".join, parts)
            size = len(values)
            stages.append(adapter_stage("qabba_join_training_series", "forward",
                                        [(packing.wall_ns, packing.cpu_ns, size, size, size)],
                                        copied_bytes=size, in_place=False))
        model, trained, stats = codec.fit(values, lengths, settings, params, threads)
        stats["segment_workers_requested"] = threads
        fit_threads = stats["segment_workers"]
    output.mkdir(parents=True, exist_ok=False)
    destination = output / "model.bin"
    destination.write_bytes(model.data)
    stages.extend([
        {"name": "model_fit", "scope": "native_training", "wall_ns": trained.wall_ns, "cpu_ns": trained.cpu_ns,
         "native_threads": fit_threads, **fit_fields},
        {"name": "model_write", "scope": "native_serialization", "wall_ns": model.timing.wall_ns,
         "cpu_ns": model.timing.cpu_ns, "output_bytes": len(model.data), "allocated_bytes": model.buffer_bytes},
    ])
    record = {"status": "passed", "selection": selection, "codec": settings["codec"], "format": model.data[:4].decode("ascii"),
              "model_bytes": len(model.data), "model": str(destination.resolve()), "rows": prepared.shape[0],
              "columns": list(prepared.columns), "training": params, "training_statistics": stats,
              "cpu_budget": settings["execution"]["cpu_budget"],
              "performance": {"stages": stages}}
    (output / "records.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return record
