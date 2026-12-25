from __future__ import annotations
import ctypes
import json
import math
import re
import statistics
import struct
import sys
import time
from bisect import bisect_left
from contextvars import ContextVar
from pathlib import Path
from dataclasses import replace
from ..inputs.assessment import SourceInputReject, read_artifact
from ..inputs.published_dataset import resolve_published
from ..inputs.typed_input import WIDTH, checked_rule, impute, load, select_column, select_coordinate_column, time_operation
from ..metrics.stages import adapter_stage, codec_observations, input_preparation_stages
from . import delivery as table_delivery, parallel
from .elf import _api as elf_api, block_values_max as elf_block_values_max, encode as elf_encode, decode as elf_decode, validate_values as validate_elf_values, Transport
from .chimp import _api as chimp_api, validate_values as validate_chimp_values, encode_column as chimp_encode_column, decode_column as chimp_decode_column
from . import camel, fpzip, gorilla
from . import lzbench, lz4_continuation, lzbench_extended
from .native import Timing, measure, int_option, float_option, configured_field_shape
from .table import Layout, LayoutTiming
from . import entropy
from . import alp
from . import pcodec
from . import serf
from . import neats
from . import fpc
from . import tsx
from . import sprintz
from . import mgardx, sz, sz2, sz3, zfp
from . import series, mixsim, models, spline, word, corad, hire, tba, timed_models

class _EncodeOnlyDone(Exception):
    def __init__(self, wall_ns):
        super().__init__(wall_ns)
        self.wall_ns = wall_ns


ELF_MODES = {"1": 0, "2": 1, "3": 2, "4": 3}
CHIMP_MODES = {"5": 0, "6": 1}
CAMEL_SELECTIONS = set(camel.CODECS)
FPZIP_SELECTIONS = set(fpzip.CODECS)
GORILLA_SELECTIONS = {"7", "8"}
LZBENCH_SELECTIONS = set(lzbench.CODECS)
ENTROPY_SELECTIONS = set(entropy.CODECS)
BYTE_SELECTIONS = LZBENCH_SELECTIONS | ENTROPY_SELECTIONS
ALP_SELECTIONS = set(alp.CODECS)
PCODEC_SELECTIONS = set(pcodec.CODECS)
SERF_SELECTIONS = set(serf.CODECS)
NEATS_SELECTIONS = set(neats.CODECS)
FPC_SELECTIONS = set(fpc.CODECS)
TSX_SELECTIONS = set(tsx.CODECS)
SPRINTZ_SELECTIONS = set(sprintz.CODECS)
ZFP_SELECTIONS = set(zfp.CODECS)
MGARDX_SELECTIONS = set(mgardx.CODECS)
SZ2_SELECTIONS = set(sz2.CODECS)
SZ3_SELECTIONS = set(sz3.CODECS)
SZ_FAMILIES = {**dict.fromkeys(SZ2_SELECTIONS, sz2), **dict.fromkeys(SZ3_SELECTIONS, sz3)}
SZ_SELECTIONS = SZ2_SELECTIONS | SZ3_SELECTIONS
SERIES_SELECTIONS = set(series.CODECS)
MIXSIM_SELECTIONS = set(mixsim.CODECS)
MODEL_SELECTIONS = set(models.CODECS)
WORD_SELECTIONS = set(word.CODECS)
TABLE_FAMILIES = {selection: family for family in (corad, hire, tba) for selection in family.CODECS}
TABLE_SELECTIONS = set(TABLE_FAMILIES)
NATIVE_MULTICOLUMN = FPZIP_SELECTIONS | TSX_SELECTIONS | SPRINTZ_SELECTIONS | ZFP_SELECTIONS | SZ_SELECTIONS | MGARDX_SELECTIONS | spline.SELECTIONS | {"80", "82", "88"}
FLOAT_DTYPES = {"float32", "float64"}
BINARY64_WORD_SELECTIONS = FPC_SELECTIONS | GORILLA_SELECTIONS | TSX_SELECTIONS
DECODE_FRAME_PREPARATION = {camel.FRAME_UNPACK, neats.MODEL_LOAD, "elf_prepare_bit_lengths", "elf_prepare_packet_lengths", "alp_inspect_header", "zfp_frame_unpack", "cameo_frame_unpack", "dct_frame_unpack", "tsf2_unpack_coefficients", "tsf2_unpack_model"}
ENCODE_FRAME_EXPORT = {camel.FRAME_PACK, "mgardx_copy_payload", "sz_copy_payload", "elf_copy_encoded_payload", "elf_export_bit_lengths", "elf_export_packet_lengths",
                      "chimp_copy_encoded_blocks", "chimp_join_encoded_blocks",
                       "alp_copy_encoded_frame", "neats_copy_encoded_frame",
                       "sprintz_copy_native_encoded_blocks", "sprintz_copy_encoded_blocks", "sprintz_frame_pack", "zfp_frame_pack", "zfp_copy_encoded_frame",
                       "cameo_frame_pack", "cameo_copy_encoded_frame", "abba_copy_encoded_frame",
                       "qabba_copy_encoded_symbols", "qabba_symbol_frame_pack", "transform_copy_encoded_frame",
                       "titchy_collect_packets", "cof_copy_encoded_frame", mixsim.FRAME_COPY, "dct_frame_pack", "tsf2_pack_coefficients", "tsf2_pack_model"}
ENCODE_LAYOUT_COPY_STAGES = {"column_major_layout", "pair_lane_layout"}
DECODE_COPY_STAGES = {"fpzip_copy_decoded", camel.DECODE_COPY, mixsim.AXIS_COPY, "elf_copy_output", "chimp_copy_blocks", "chimp_join_blocks", "alp_copy_output", "neats_copy_output", "zfp_copy_output", "copy_decoded_values",
                      "qabba_symbol_frame_unpack", "actsd_split_values_and_time_axis", "actsd_copy_row_major_values",
                      "restore_row_major_layout", "restore_pair_lane_layout"}


def resolve_external_axis(input_spec, directory):
    axis = input_spec.get("time_axis")
    if isinstance(axis, dict) and axis.get("op") == "add_external":
        path = axis.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError("external time axis requires a file path")
        input_spec["time_axis"] = {**axis, "path": str((directory / path).resolve())}


def _published_input(doc, path, dataset):
    inp = doc.setdefault("input", {})
    if not isinstance(inp, dict):
        raise ValueError("configuration requires an input object")
    if "fixture" in inp:
        raise ValueError("--dataset conflicts with input.fixture")
    source = dataset.source()
    if (dataset.layout in {"scientific_field", "3d_temporal_tensor"}
            and dataset.field_shape is not None and len(dataset.field_shape) == 2):
        # The manifest names one field; the NPY reader names its matrix columns.
        source.pop("columns")
    if "source" in inp:
        explicit = inp["source"]
        if not isinstance(explicit, dict):
            raise ValueError("--dataset conflicts with input.source")
        explicit = dict(explicit)
        if isinstance(explicit.get("path"), str):
            explicit["path"] = str((path.parent / explicit["path"]).resolve())
        if any(key not in source or source[key] != value for key, value in explicit.items()):
            raise ValueError("--dataset conflicts with input.source")
    if dataset.dtype not in WIDTH:
        raise SourceInputReject(f"unsupported published dtype: {dataset.dtype}")
    try:
        checked_rule(dataset.missing_rule, dataset.dtype)
    except ValueError as exc:
        raise SourceInputReject(str(exc)) from exc
    if dataset.layout not in {"1d_values", "2d_values", "structured_tv", "scientific_field", "3d_temporal_tensor"}:
        raise SourceInputReject(f"unsupported published layout: {dataset.layout}")
    inp["source"] = source
    delivery = doc.setdefault("delivery", {})
    if not isinstance(delivery, dict):
        raise ValueError("delivery must be an object")
    delivery["time_mode"] = "tv" if dataset.time is not None else "only-v"


def load_config(path: Path, document=None, *, dataset=None):
    path = path.resolve()
    doc = json.loads(path.read_text(encoding="utf-8")) if document is None else document
    if not isinstance(doc, dict):
        raise ValueError("configuration must be a JSON object")
    if dataset is not None:
        _published_input(doc, path, dataset)
    if "input" not in doc or not isinstance(doc["input"], dict):
        raise ValueError("configuration requires an input object")
    params = doc.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    if "preset" in doc:
        name = doc["preset"]
        selection = str(doc.get("selection", ""))
        if not isinstance(name, str) or not name or not selection.isdecimal() or Path(name).name != name or name.startswith("."):
            raise ValueError("preset must be a name for the selected algorithm")
        preset_path = Path(__file__).resolve().parents[2] / "configs" / "presets" / selection / (name + ".json")
        preset = json.loads(preset_path.read_text(encoding="utf-8"))
        params = {**preset.get("params", {}), **params}
        doc["params"] = params
        if "version" in preset:
            doc.setdefault("version", preset["version"])
    if (dataset is not None and dataset.layout in {"scientific_field", "3d_temporal_tensor"}
            and len(dataset.field_shape) > 2):
        rank = len(dataset.field_shape)
        is_zfp_field = str(doc.get("selection")).split(".", 1)[0] in ZFP_SELECTIONS and params.get("operation", "field") == "field"
        if dataset.layout == "scientific_field" and not is_zfp_field:
            raise SourceInputReject(f"direct published {rank}D scientific fields require ZFP field mode")
        if is_zfp_field:
            if rank == 4 and params.get("backend") == "cuda":
                raise SourceInputReject("ZFP CUDA does not support 4D fields")
            shape = list(reversed(dataset.field_shape))
            if params.get("field_shape", shape) != shape:
                raise ValueError("params.field_shape conflicts with the published field shape")
            if (doc["input"].get("skip_rows", 0) or
                    doc["input"].get("max_rows", math.prod(shape)) not in (None, math.prod(shape)) or
                    doc["delivery"].get("independent_rows") is not None or doc["delivery"].get("columns") == "separate"):
                raise SourceInputReject("published multidimensional ZFP fields require the complete input")
            params["field_shape"] = shape
            doc["params"] = params
    if "model" in params:
        params["model"] = str((path.parent / params["model"]).resolve())
    inp = dict(doc["input"])
    resolve_external_axis(inp, path.parent)
    if ("source" in inp) == ("fixture" in inp):
        raise ValueError("input requires exactly one of source or fixture")
    if "source" in inp:
        if not isinstance(inp["source"], dict) or not all(isinstance(inp["source"].get(key), str) and inp["source"][key]
                                                          for key in ("path", "format")):
            raise ValueError("input.source requires path and format strings")
        source = dict(inp["source"])
        source["path"] = str((path.parent / source["path"]).resolve())
        inp["source"] = source
        typed = {"input_mode": "typed", "source": source}
    elif "fixture" in inp:
        if not isinstance(inp["fixture"], dict) or not all(isinstance(inp["fixture"].get(key), str) and inp["fixture"][key]
                                                           for key in ("manifest", "dataset")):
            raise ValueError("input.fixture requires manifest and dataset strings")
        fixture = dict(inp["fixture"])
        fixture["manifest"] = str((path.parent / fixture["manifest"]).resolve())
        if "source_manifest" in fixture:
            fixture["source_manifest"] = str((path.parent / fixture["source_manifest"]).resolve())
        inp["fixture"] = fixture
        typed = {"input_mode": "typed", "fixture": fixture}
    for key in ("skip_rows", "max_rows", "value_column", "retain_missing_mask", "time_axis", "missing_policy", "impute"):
        if key in inp:
            typed[key] = inp[key]
    doc["input"] = inp
    return doc, typed


def load_window(doc, typed_config, *, project_root=None, input_stages=None):
    started = time.perf_counter_ns()
    selection = str(doc.get("selection"))
    if selection == "43" and (typed_config.get("missing_policy", "preserve") not in ("preserve", "raw", "reject")
                              or typed_config.get("impute")):
        raise ValueError("QABBA missing values are handled by params.fill_value")
    if selection == "42" and "fillm" in doc.get("params", {}):
        if typed_config.get("missing_policy", "preserve") not in ("preserve", "raw") or typed_config.get("impute"):
            raise ValueError("fABBA fillm requires the original NaN values; choose one missing-value operation")
    coordinate_column = doc["input"].get("coordinate_column")
    if "coordinate_column" in doc["input"]:
        if selection not in models.PIECEWISE_MODES.keys() | models.PLR_SELECTIONS or not isinstance(coordinate_column, str) or not coordinate_column:
            raise ValueError("coordinate_column must name a float64 coordinate column for PLR or Piecewise")
        if "value_column" in typed_config or typed_config.get("impute"):
            raise ValueError("coordinate_column requires both columns and cannot be combined with imputation")
    if selection in PCODEC_SELECTIONS:
        bit_patterns = ("float16", "float32", "float64")
    elif selection in NEATS_SELECTIONS | BINARY64_WORD_SELECTIONS | CAMEL_SELECTIONS:
        bit_patterns = ("float64",)
    elif selection in ALP_SELECTIONS | FPZIP_SELECTIONS | ELF_MODES.keys() | CHIMP_MODES.keys():
        bit_patterns = FLOAT_DTYPES
    else:
        bit_patterns = (tba.BIT_PATTERN_DTYPES.get(selection),)
    layout_simd = doc.get('execution', {}).get('layout_simd', 'auto')
    layout_root = project_root or Path(__file__).resolve().parents[2]
    layout = Layout(layout_root, layout_simd) if coordinate_column is not None or layout_simd != 'auto' else None

    def observe_transform(operation, before, options):
        nonlocal layout
        if operation is select_column:
            if not isinstance(before.values, bytes) or before.shape[1] == 1 or options not in before.columns:
                return operation(before, options)
            if layout is None:
                layout = Layout(layout_root, layout_simd)
            widths = tuple(WIDTH[d] for d in before.dtypes)
            index = before.columns.index(options)
            (values, vector), timing = layout.extract_column(before.values, before.shape[0], sum(widths),
                                                              widths[index], sum(widths[:index]))
            if input_stages is not None:
                size = len(values)
                stage = adapter_stage('input_select_column', 'forward',
                                      [(timing.wall_ns, timing.cpu_ns, len(before.values), size, 2 * size)],
                                      copied_bytes=2 * size, in_place=False)
                Layout.annotate(stage, [vector])
                stage.update(measurement='once_per_window', reused_by='all_repetitions')
                input_stages.append(stage)
            return select_column(before, options, values=values)
        if input_stages is None:
            return operation(before, options)
        after, timing = measure(operation, before, options)
        if operation is time_operation:
            op = options['op']
            name = f"input_time_axis_{op}"
            source, result = len(before.time_axis or b""), len(after.time_axis or b"")
            if op == "add_synthetic":
                # A writable axis and its immutable copy coexist during conversion.
                copied, allocated, peak = result, 2 * result, 2 * result
            elif op == "drop":
                copied = allocated = peak = 0
            elif options["format"] == "i64le":
                source = result
                copied, allocated, peak = 0, result, result
            else:
                # Text parsing validates the entire file and materializes only the selected timestamps.
                source = Path(options["path"]).stat().st_size
                copied, allocated, peak = result, 2 * result, 2 * result
        else:
            source = sum(map(len, before.value_buffers))
            result = sum(map(len, after.value_buffers))
            name = "input_impute"
            retained = peak = 0
            for original, filled in zip(before.value_buffers, after.value_buffers, strict=True):
                if filled is not original:
                    peak = max(peak, retained + 2 * len(filled))
                    retained += len(filled)
            copied = allocated = 2 * retained
        stage = adapter_stage(name, "forward",
                              [(timing.wall_ns, timing.cpu_ns, source, result, allocated, peak)],
                              copied_bytes=copied, in_place=False)
        stage.update(scope="input_transform", measurement="once_per_window", reused_by="all_repetitions")
        if operation is time_operation and options["op"] == "add_external":
            stage["source_format"] = options["format"]
        if operation is impute:
            filled_bytes = sum(WIDTH[t] * n for t, n in zip(before.dtypes, before.missing["before"], strict=True))
            stage["filled_value_bytes"] = stage["samples"][0]["filled_value_bytes"] = filled_bytes
        input_stages.append(stage)
        return after

    npy_stages = {}

    def observe_npy(name, resources, operation, *args):
        result, timing = measure(operation, *args)
        source, output, copied, allocated, peak = resources
        sample = dict(repetition=None, calls=1, wall_ns=timing.wall_ns, cpu_ns=timing.cpu_ns,
                      input_bytes=source, output_bytes=output, copied_bytes=copied,
                      allocated_bytes=allocated, temporary_peak_bytes=peak)
        if name not in npy_stages:
            stage = dict(sample, name=name, scope="input_transform", direction="forward", in_place=False,
                         measurement="total_per_window", reused_by="all_repetitions", source_format="npy",
                         native_threads=1, backend="scalar", samples=[sample])
            del stage["repetition"]
            npy_stages[name] = stage
            input_stages.append(stage)
        else:
            stage = npy_stages[name]
            for key in ("calls", "wall_ns", "cpu_ns", "input_bytes", "output_bytes", "copied_bytes", "allocated_bytes"):
                stage[key] += sample[key]
            stage["temporary_peak_bytes"] = max(stage["temporary_peak_bytes"], peak)
            stage["samples"].append(sample)
        return result

    def observe_byte_window(read):
        result, timing = measure(read)
        name = "byte_input_window_read"
        stage = adapter_stage(name, "forward", [(timing.wall_ns, timing.cpu_ns, None,
                              sum(map(len, result.value_buffers)), None)], in_place=False)
        stage.update(scope="input_transform", measurement="once_per_window", reused_by="all_repetitions",
                     source_format=result.provenance["format"], output_layout="row-major" if isinstance(result.values, bytes) else "typed-columns")
        if npy_stages:
            stage["includes"] = list(npy_stages)
        input_stages.append(stage)
        return result

    byte_window = (selection in BYTE_SELECTIONS and typed_config.get("source", {}).get("format") != "bytes"
                   and doc.get("params", {}).get("operation") != "symbols16")
    source_csv = typed_config.get("source", {}).get("format") == "csv"
    actsd_csv = selection == "88" and source_csv
    params = doc.get("params", {})
    missing = params.get("missing", "reject") if actsd_csv else None
    if selection == "88" and "missing" in params and not actsd_csv:
        raise ValueError("ACTSD missing policy requires a CSV source")
    if actsd_csv and missing not in ("reject", "drop", "nan"):
        raise ValueError("ACTSD missing must be reject, drop or nan")
    if actsd_csv and (typed_config.get("impute") or typed_config.get("missing_policy", "preserve") not in ("preserve", "raw")):
        raise ValueError("ACTSD CSV missing coordinates are handled by params.missing")
    prepared = load(typed_config, apply_operations=True, need_masks=True, bit_pattern_dtypes=bit_patterns,
                    apply_transform=observe_transform,
                    read_window=observe_byte_window if input_stages is not None and byte_window else None,
                    observe_npy=observe_npy if input_stages is not None else None,
                    actsd_csv_policy=missing, allow_empty=selection in ELF_MODES.keys() | CHIMP_MODES.keys() | GORILLA_SELECTIONS | PCODEC_SELECTIONS | {"86", "88"},
                    native_csv=source_csv and selection in {"86", "87", "88"})
    if actsd_csv and set(prepared.dtypes) == {"float32"}:
        prepared = tba.prepare_actsd_csv(project_root or Path(__file__).resolve().parents[2],
                                        prepared, missing, input_stages, typed_config.get("retain_missing_mask", False))
    if coordinate_column is not None:
        prepared = _time_delivery(doc, prepared)

        def split(raw, rows, x):
            (pair, vector), timing = measure(layout.split_piecewise_columns, raw, rows, x)
            if input_stages is not None:
                size = len(raw)
                name = "split_plr_columns" if selection in models.PLR_SELECTIONS else "split_piecewise_columns"
                stage = adapter_stage(name, "forward",
                    [(timing.wall_ns, timing.cpu_ns, size, size, 2 * size)], copied_bytes=2 * size, in_place=False)
                Layout.annotate(stage, [vector])
                stage.update(measurement='once_per_window', reused_by='all_repetitions')
                input_stages.append(stage)
            return pair

        prepared = select_coordinate_column(prepared, coordinate_column, split)
    return prepared, time.perf_counter_ns() - started


DUAL_TIME_SELECTIONS = (GORILLA_SELECTIONS | TSX_SELECTIONS | MIXSIM_SELECTIONS | models.PIECEWISE_MODES.keys()
                        | models.PLR_SELECTIONS | timed_models.PROFILES.keys() | {"88"})


def _time_delivery(doc, prepared):
    delivery = doc.get("delivery", {})
    if not isinstance(delivery, dict) or delivery.keys() - {"time_mode", "columns", "independent_rows"}:
        raise ValueError("delivery permits time_mode, columns and independent_rows")
    requested = delivery.get("time_mode", "auto")
    if requested not in ("auto", "tv", "only-v"):
        raise ValueError("delivery.time_mode must be auto, tv or only-v")
    selection = str(doc.get("selection"))
    if selection in CAMEL_SELECTIONS | FPZIP_SELECTIONS and (requested == "tv" or
            (requested == "auto" and prepared.time_axis is not None)):
        raise SourceInputReject(f"{camel.CODECS.get(selection, fpzip.CODECS.get(selection))} supports only value delivery; set delivery.time_mode=only-v to exclude timestamps")
    if selection not in DUAL_TIME_SELECTIONS and requested == "auto":
        return prepared
    if prepared.start_axis is not None and prepared.time_axis is None:
        raise SourceInputReject("a start_time column without a time axis cannot be delivered")
    if requested == "tv" and prepared.time_axis is None:
        raise SourceInputReject("delivery.time_mode=tv requires a time axis")
    if requested == "only-v" and prepared.time_axis is not None:
        provenance = dict(prepared.provenance, excluded_time_fields=["T", "ST"] if prepared.start_axis is not None else ["T"])
        return replace(prepared, time_axis=None, start_axis=None, provenance=provenance)
    return prepared


def prepare(config_path: Path, *, model: Path | None = None, project_root=None, input_stages=None, dataset=None):
    doc, typed_config = load_config(config_path, dataset=dataset)
    _timing_options(doc)
    configured = {**doc, "execution": {key: value for key, value in doc.get("execution", {}).items()
                                        if key not in _TIMING_OPTIONS}}
    parallel.configure(configured)
    doc["params"] = configured["params"]
    if model is not None:
        doc.setdefault("params", {})["model"] = str(model.resolve())
    prepared, load_ns = load_window(doc, typed_config, project_root=project_root, input_stages=input_stages)
    return doc, _time_delivery(doc, prepared), load_ns


def _table_codec(root, selection, layout_simd):
    family = TABLE_FAMILIES[selection]
    if family in (tba, corad):
        return family.Codec(root, selection, layout_simd=layout_simd)
    return family.Codec(root, selection)


def _input_for(doc, prepared):
    selection = str(doc.get("selection", ""))
    if prepared.provenance.get("format") == "bytes" and selection not in BYTE_SELECTIONS | {"85"}:
        raise SourceInputReject(f"selection {selection} does not accept raw byte input")
    if selection not in (ELF_MODES.keys() | CHIMP_MODES.keys() | CAMEL_SELECTIONS | FPZIP_SELECTIONS | GORILLA_SELECTIONS | LZBENCH_SELECTIONS
                         | ENTROPY_SELECTIONS | ALP_SELECTIONS | PCODEC_SELECTIONS | SERF_SELECTIONS
                         | NEATS_SELECTIONS | FPC_SELECTIONS | TSX_SELECTIONS
                         | ZFP_SELECTIONS | SZ_SELECTIONS | MGARDX_SELECTIONS | SPRINTZ_SELECTIONS | SERIES_SELECTIONS | MODEL_SELECTIONS | WORD_SELECTIONS | TABLE_SELECTIONS):
        raise ValueError(f"selection {selection!r} is unavailable in this build")
    if selection in LZBENCH_SELECTIONS:
        codec = lzbench.CODECS[selection][1]
    elif selection in ENTROPY_SELECTIONS:
        codec = entropy.CODECS[selection][1]
    elif selection in ALP_SELECTIONS:
        codec = alp.CODECS[selection][1]
    elif selection in PCODEC_SELECTIONS:
        codec = pcodec.CODECS[selection]
    elif selection in SERF_SELECTIONS:
        codec = serf.CODECS[selection]
    elif selection in NEATS_SELECTIONS:
        codec = neats.CODECS[selection]
    elif selection in FPC_SELECTIONS:
        codec = fpc.CODECS[selection]
    elif selection in TSX_SELECTIONS:
        codec = tsx.CODECS[selection]
    elif selection in SPRINTZ_SELECTIONS:
        codec = sprintz.CODECS[selection]
    elif selection in MGARDX_SELECTIONS:
        codec = mgardx.CODECS[selection]
    elif selection in SZ_SELECTIONS:
        codec = SZ_FAMILIES[selection].CODECS[selection]
    elif selection in ZFP_SELECTIONS:
        codec = zfp.CODECS[selection]
    elif selection in SERIES_SELECTIONS:
        codec = series.CODECS[selection]
    elif selection in MODEL_SELECTIONS:
        codec = models.CODECS[selection]
    elif selection in WORD_SELECTIONS:
        codec = word.CODECS[selection]
    elif selection in TABLE_SELECTIONS:
        codec = TABLE_FAMILIES[selection].CODECS[selection]
    elif selection in ELF_MODES:
        codec = "ELF"
    elif selection in CHIMP_MODES:
        codec = "Chimp" if selection == "5" else "ChimpN"
    elif selection in FPZIP_SELECTIONS:
        codec = fpzip.CODECS[selection]
    elif selection in CAMEL_SELECTIONS:
        codec = camel.CODECS[selection]
    else:
        codec = "Gorilla" if selection == "7" else "Gorilla XOR2"
    serialization = doc.get("params", {}).get("serialization")
    if selection in BYTE_SELECTIONS and serialization not in (None, "row-major"):
        raise ValueError("byte serialization must be row-major")
    byte_table = selection in BYTE_SELECTIONS and serialization == "row-major"
    if byte_table and len(set(prepared.dtypes)) != 1:
        raise ValueError("byte table serialization requires homogeneous value columns")
    acd_pair = selection == "79" and doc.get("params", {}).get("pair_layout") is not None
    if acd_pair and len(set(prepared.dtypes)) != 1:
        raise SourceInputReject("ACD pair input requires homogeneous value columns")
    if selection not in NATIVE_MULTICOLUMN and not byte_table and not acd_pair and prepared.shape[1] != 1:
        raise SourceInputReject(f"{codec} native input requires one value column")
    dtype = prepared.dtypes[0]
    if selection in SPRINTZ_SELECTIONS and (dtype not in sprintz.WIDTHS or len(set(prepared.dtypes)) != 1):
        raise SourceInputReject(f"{codec} requires homogeneous uint8 or uint16 columns")
    if selection in SERF_SELECTIONS and dtype not in serf.WIDTHS:
        raise SourceInputReject(f"{codec} native input requires float32 or float64; received {dtype}")
    if ((selection in FPC_SELECTIONS and dtype != "float64")
            or (selection in TSX_SELECTIONS and set(prepared.dtypes) != {"float64"})):
        raise SourceInputReject(f"{codec} native input requires float64; received {dtype}")
    timed_model_float32 = selection in timed_models.PROFILES and prepared.time_axis is not None and dtype == "float32"
    float_series = {"53"} | series.transforms.SPECTRUM_SELECTIONS | series.transforms.HAAR_SELECTIONS
    if selection in float_series and dtype not in FLOAT_DTYPES:
        raise SourceInputReject(f"{codec} native input requires float32 or float64; received {dtype}")
    if selection in (SERIES_SELECTIONS | MODEL_SELECTIONS) - float_series and set(prepared.dtypes) != {"float64"} and not timed_model_float32:
        raise SourceInputReject(f"{codec} native input requires float64; received {dtype}")
    if selection in NEATS_SELECTIONS and dtype != "int64":
        raise SourceInputReject(f"{codec} native input requires int64; received {dtype}")
    if selection in FPZIP_SELECTIONS and (dtype not in fpzip.TYPE_CODES or len(set(prepared.dtypes)) != 1 or not prepared.shape[0]):
        raise SourceInputReject("FPZIP requires nonempty homogeneous float32 or float64 columns")
    if selection in MGARDX_SELECTIONS:
        if dtype not in FLOAT_DTYPES or len(set(prepared.dtypes)) != 1:
            raise SourceInputReject(f"{codec} requires homogeneous float32 or float64 columns")
        if prepared.coordinate_axis is not None:
            raise SourceInputReject(f"{codec} native input does not accept a coordinate axis")
    if selection in SZ_SELECTIONS:
        if dtype not in sz.TYPE_CODES or len(set(prepared.dtypes)) != 1:
            raise SourceInputReject(f"{codec} requires homogeneous float32, float64 or integer columns")
        if prepared.coordinate_axis is not None:
            raise SourceInputReject(f"{codec} native input does not accept a coordinate axis")
    if selection in ZFP_SELECTIONS and (dtype not in zfp.TYPE_CODES or len(set(prepared.dtypes)) != 1):
        raise SourceInputReject("ZFP requires homogeneous int32, int64, float32 or float64 columns")
    if selection in PCODEC_SELECTIONS and dtype not in pcodec.TYPE_CODES:
        raise SourceInputReject(f"pcodec does not accept {dtype} input")
    if selection in ALP_SELECTIONS:
        if dtype not in FLOAT_DTYPES:
            raise SourceInputReject(f"{codec} native input requires float32 or float64; received {dtype}")
        if not prepared.shape[0]:
            raise SourceInputReject(f"{codec} native input requires at least one row")
    if selection in TABLE_SELECTIONS:
        expected = tba.BIT_PATTERN_DTYPES.get(selection, "float64")
        if set(prepared.dtypes) != {expected}:
            raise SourceInputReject(f"{codec} native input requires homogeneous {expected} columns")
    if selection in GORILLA_SELECTIONS | CAMEL_SELECTIONS and dtype != "float64":
        raise SourceInputReject(f"{codec} native input requires float64; received {dtype}")
    if selection in ELF_MODES.keys() | CHIMP_MODES.keys() and dtype not in FLOAT_DTYPES:
        raise SourceInputReject(f"{codec} native input requires float32 or float64; received {dtype}")
    if selection not in (PCODEC_SELECTIONS | ALP_SELECTIONS | ELF_MODES.keys() | CHIMP_MODES.keys() | BINARY64_WORD_SELECTIONS | CAMEL_SELECTIONS | FPZIP_SELECTIONS | tba.BIT_PATTERN_DTYPES.keys()) and any(prepared.missing.get("after", ())):
        native_fill = selection == "43" or selection == "42" and "fillm" in doc.get("params", {})
        if not native_fill or sum(math.isnan(x) for x, in struct.iter_unpack("<d", prepared.column(0))) != sum(prepared.missing["after"]):
            raise SourceInputReject(f"{codec} input contains missing values; an applicable imputation was not requested")
    if prepared.start_axis is not None and selection != "8":
        raise SourceInputReject("an independent start_time column requires Gorilla XOR2")
    if selection in GORILLA_SELECTIONS:
        if prepared.time_axis is not None and len(prepared.time_axis) != prepared.shape[0] * 8:
            raise SourceInputReject("Gorilla requires one int64 timestamp per input row")
        if prepared.shape[0] > 65535:
            raise ValueError("Gorilla native chunks support at most 65535 rows")
    elif prepared.time_axis is not None:
        if selection not in TSX_SELECTIONS | MIXSIM_SELECTIONS | models.PIECEWISE_MODES.keys() | models.PLR_SELECTIONS | timed_models.PROFILES.keys() | {"88"}:
            raise SourceInputReject(f"{codec} native input does not accept a time axis")
    if selection in TSX_SELECTIONS and prepared.time_axis is not None and len(prepared.time_axis) != prepared.shape[0] * 8:
        raise SourceInputReject("TSXor requires one int64 timestamp per input row")
    if selection in NATIVE_MULTICOLUMN or byte_table or acd_pair:
        values = prepared.values
    else:
        values = prepared.column(0)
    return selection, dtype, values, prepared.time_axis


def _byte_value_schema(dtype, columns):
    return {"layout": "row-major", "byte_order": "little" if WIDTH[dtype] > 1 else "not-applicable",
            "dtype": dtype, "columns": list(columns)}


def _input_assessment(selection, prepared, options, input_spec, raw_values):
    native, framework = [], []
    values = options.get("value_preparation")
    if values == "minimum_shift":
        native.append("integer_minimum_shift")
    if selection in GORILLA_SELECTIONS and prepared.time_axis is not None:
        native.append("native_sample_layout_encode")
    if selection in ALP_SELECTIONS and prepared.shape[0] % 1024:
        native.append("alp_pad_tail_vector")
    if selection in SERF_SELECTIONS:
        native.append("serf_context_create")
        if options.get("append_values") is not None or prepared.shape[0] > serf.MAX_BLOCK:
            native.append("serf_input_blocks")
    if selection in TSX_SELECTIONS and prepared.time_axis is not None:
        native.append("unix_ms_to_unix_s")
    if selection in MIXSIM_SELECTIONS:
        native.append(mixsim.EPSILON_PREPARE)
    if selection in SPRINTZ_SELECTIONS:
        native.append("sprintz_prepare_block_input")
    if selection == "31" and options.get("field_strides") is not None:
        shape = options["field_shape"] or ([prepared.shape[0]] if prepared.shape[1] == 1 else list(reversed(prepared.shape)))
        if zfp.needs_field_staging(shape, options["field_strides"]):
            native.append("prepare_zfp_strided_field")
    if selection in hire.CODECS:
        native.append("hire_normalize")
    if selection == "80":
        native.append("model_load")
        if prepared.shape[1] > 1:
            native.append("column_major_layout")
    if options.get("codec_input_rows", prepared.shape[0]) != prepared.shape[0]:
        native.append(series.cameo.LINE_PREFIX)
    if selection == "42" and "fillm" in options:
        native.append("fabba_fillna")
    if selection == "43":
        if series.abba.needs_fill(raw_values):
            native.append("qabba_fill")
        if options.get("model"):
            native.append("model_load")
    if selection == "88":
        if (policy := prepared.provenance.get("actsd_missing_preparation")) is not None:
            native.append(f"actsd_missing_{policy}")
        native.append("pair_lane_layout")
    if selection in series.transforms.HAAR_SELECTIONS and options["format"] == "TSF2":
        native.append("tsf2_prepare_haar_input")
    if selection == "79" and (layout := options.get("pair_layout")) is not None:
        native.append(f"acd_{layout}_pair")
    if selection == "85" and options.get("input_representation") == word.TITCHY_RAW:
        native.append("titchy_unpack_raw_samples")
    if selection in timed_models.PROFILES and prepared.time_axis is not None and prepared.dtypes[0] == "float64":
        native.append(f"{timed_models.PROFILES[selection][1]}_float32_input")
    if input_spec.get("coordinate_column") is not None:
        native.insert(0, "split_plr_columns" if selection in models.PLR_SELECTIONS else "split_piecewise_columns")
    elif options.get("explicit_axis") and selection in models.PLR_SELECTIONS | models.PIECEWISE_MODES.keys():
        native.append("prepare_float64_coordinates")
    if selection in models.PLR_SELECTIONS:
        native.append("gamma_prepare")
    if "value_column" in input_spec:
        framework.append("select_value_column")
    if "imputation" in prepared.provenance:
        framework.append("impute_missing_values")
    if (op := prepared.provenance.get("time_operation")) not in (None, "keep"):
        framework.append(f"time_axis_{op}")
    representation = options.get("input_representation", "native-typed")
    if representation in {"typed-table-row-major-little-endian", "typed-column-little-endian"}:
        framework.append("serialize_values_as_bytes")
    return {"status": "adapter-required" if native or framework else "direct",
            "native_steps": native, "framework_steps": framework}


def _inspect(doc, prepared, load_ns):
    selection, dtype, values, timestamps = _input_for(doc, prepared)
    params = doc.get("params", {})
    version = doc.get("version", "unique-v1")
    if version != "unique-v1":
        raise ValueError(f"selection {selection} does not provide version {version!r}")
    if selection in ELF_MODES:
        codec = "ELF"
        if "profile" in doc:
            raise ValueError("ELF configurations select the operation with params.operation")
        operation = params.get("operation", "block")
        rows = prepared.shape[0]
        if operation == "transport":
            if selection == "3" or dtype != "float64":
                raise SourceInputReject("ELF transport requires selection 1, 2 or 4 and float64")
            if not rows:
                raise SourceInputReject("ELF transport requires at least one value")
            limit, default = rows, rows
        elif operation in ("block", "lifecycle"):
            limit, default = elf_block_values_max(ELF_MODES[selection], dtype), 512
        else:
            raise ValueError("ELF operation must be block, lifecycle or transport")
        block = params.get("block_values", default)
        if type(block) is not int or not 1 <= block <= limit:
            raise ValueError(f"ELF block_values must be an integer in [1, {limit}]")
        validate_elf_values(values, dtype, selection, block)
        options = {"block_values": block, "operation": operation,
                   "first_output": "one-value slice" if operation == "transport" else "block end"}
    elif selection in CHIMP_MODES:
        codec = "Chimp" if selection == "5" else "ChimpN"
        window = params.get("window", 1 if selection == "5" else 128)
        if type(window) is not int or window < 1 or window > 4096 or window & (window - 1):
            raise ValueError("Chimp window must be a power of two in [1, 4096]")
        if selection == "5" and window != 1:
            raise ValueError("Chimp requires window=1")
        operation = params.get("operation", "batch")
        if operation not in ("batch", "lifecycle"):
            raise ValueError("Chimp operation must be batch or lifecycle")
        validate_chimp_values(values, dtype)
        block = params.get("block_values", 512)
        if type(block) is not int or block < 1:
            raise ValueError("Chimp block_values must be a positive integer")
        options = {"window": window, "operation": operation, "block_values": block, "first_output": "block end"}
    elif selection in FPZIP_SELECTIONS:
        codec = fpzip.CODECS[selection]
        options = fpzip.options(dtype, params)
        if (shape := configured_field_shape(params, *prepared.shape, codec, maximum=fpzip.MAX_AXIS)) is not None:
            options["field_shape"] = shape
    elif selection in CAMEL_SELECTIONS:
        codec = camel.CODECS[selection]
        options = camel.options(params, values)
    elif selection in GORILLA_SELECTIONS:
        codec = "Gorilla" if selection == "7" else "Gorilla XOR2"
        if timestamps is None:
            if params.get("operation", "batch") != "batch" or {"split_row", "seek_row", "seek_unix_ms"} & params.keys():
                raise SourceInputReject("Gorilla only-V supports batch; seek and continuation require a time axis")
            options = {"operation": "batch", "format": gorilla.VALUE_FORMATS[selection]}
        else:
            options = gorilla.options(params, timestamps, prepared.start_axis)
    elif selection in LZBENCH_SELECTIONS:
        codec = lzbench.CODECS[selection][1]
        operation = params.get("operation", "block")
        if selection == "35" and operation == "continuation":
            options = lz4_continuation.options(params, len(values))
        elif (lzbench_extended.requested(params)
              or (selection in {"34", "40"} and type(params.get("level")) is int and params["level"] <= 0)
              or (selection == "38" and "level" in params and params["level"] != 0)):
            if version != "unique-v1":
                raise ValueError("extended byte options require unique-v1")
            options = lzbench_extended.options(selection, params, len(values))
        elif operation != "block":
            raise ValueError(f"{codec} does not provide byte operation {operation!r}")
        else:
            level = lzbench.level_for(selection, params.get("level"))
            options = {"block_bytes": lzbench.MAX_BLOCK, "level": level,
                       "backend": "sse4.1" if selection in {"36", "37"} else "scalar"}
    elif selection in ENTROPY_SELECTIONS:
        codec = entropy.CODECS[selection][1]
        options = entropy.options(selection, params, values, dtype)
    elif selection in PCODEC_SELECTIONS:
        codec = pcodec.CODECS[selection]
        options = pcodec.options(params, dtype, prepared.shape[0])
    elif selection in SERF_SELECTIONS:
        codec = serf.CODECS[selection]
        options = serf.options(selection, dtype, params)
    elif selection in NEATS_SELECTIONS:
        codec = neats.CODECS[selection]
        options = neats.options(selection, params)
        options["queries"] = neats.query_options(selection, params, prepared.shape[0])
    elif selection in FPC_SELECTIONS:
        codec = fpc.CODECS[selection]
        if unknown := params.keys() - {"level"}:
            raise ValueError(f"unknown FPC parameters: {', '.join(sorted(unknown))}")
        level = params.get("level", 20)
        if type(level) is not int or not 0 <= level <= 24:
            raise ValueError("FPC level must be an integer in [0, 24]")
        options = {"format": "FPC1", "level": level}
    elif selection in TSX_SELECTIONS:
        codec = tsx.CODECS[selection]
        options = tsx.options(params, prepared.shape[1], timestamps, allow_only_v=True)
    elif selection in SPRINTZ_SELECTIONS:
        codec = sprintz.CODECS[selection]
        options = sprintz.options(dtype, prepared.shape[1], params, selection)
    elif selection in MGARDX_SELECTIONS:
        codec = mgardx.CODECS[selection]
        options = mgardx.options(selection, params, dtype, values, *prepared.shape)
    elif selection in SZ_SELECTIONS:
        codec = SZ_FAMILIES[selection].CODECS[selection]
        options = sz.options(codec, params, dtype, values)
        if (shape := configured_field_shape(params, *prepared.shape, codec)) is not None:
            options["field_shape"] = shape
    elif selection in ZFP_SELECTIONS:
        codec = zfp.CODECS[selection]
        options = zfp.options(dtype, prepared.shape[1], params, values, prepared.shape[0])
    elif selection in SERIES_SELECTIONS:
        codec = series.CODECS[selection]
        options = (timed_models.options(selection, values, prepared.shape[0], dtype, timestamps, params)
                   if selection in timed_models.PROFILES and timestamps is not None else
                   series.inspect(selection, values, prepared.shape[0], params, timestamps, dtype))
        if selection == "42":
            options["partitions"] = series.abba.fabba_partitions(options, prepared.shape[0])
    elif selection in MODEL_SELECTIONS:
        codec = models.CODECS[selection]
        options = models.options(selection, params, values, prepared.shape[0], timestamps, prepared.shape[1],
                                 coordinates=prepared.coordinate_axis)
    elif selection in WORD_SELECTIONS:
        codec = word.CODECS[selection]
        options = word.options(selection, params, dtype, values, *prepared.shape,
                               raw_bytes=prepared.provenance.get("format") == "bytes")
    elif selection in TABLE_SELECTIONS:
        family = TABLE_FAMILIES[selection]
        codec = family.CODECS[selection]
        rows, columns = prepared.shape
        if family is corad:
            options = family.options(params, values, rows, columns)
        elif family is hire:
            options = family.options(selection, params, values, rows, columns)
        else:
            options = family.options(selection, params, values, rows, columns, timestamps)
    else:
        codec = alp.CODECS[selection][1]
        backend = params.get("backend", "falp-auto")
        if backend == "auto":
            backend = "falp-auto"
        if backend not in alp.BACKENDS:
            raise ValueError(f"unknown ALP decode backend: {backend}")
        options = {"format": "ALN2", "mode": "auto" if selection == "9" else "rd", "backend": backend}
    if options.get("operation") == "symbols16":
        options["input_representation"] = "native-typed"
    elif selection in BYTE_SELECTIONS:
        options["input_representation"] = (
            "byte-stream" if prepared.provenance.get("format") == "bytes" else
            "typed-table-row-major-little-endian" if params.get("serialization") == "row-major" else
            "typed-column-little-endian")
        if options["input_representation"] != "byte-stream":
            options["byte_value_schema"] = _byte_value_schema(dtype, prepared.columns)
    execution = parallel.describe(doc, {"selection": selection, **options})
    coordinate_bytes = len(prepared.coordinate_axis or b"")
    if coordinate_bytes:
        options.update(coordinate_axis_bytes=coordinate_bytes, coordinate_column=prepared.provenance["coordinate_column"],
                       coordinate_axis_dtype="float64")
    options["time_mode"] = "tv" if timestamps is not None else "only-v"
    options["time_mode_requested"] = doc.get("delivery", {}).get("time_mode", "auto")
    options["time_delivery"] = "T+ST+V" if prepared.start_axis is not None else "T+V" if timestamps is not None else "V"
    options["time_mode_origin"] = "derived-value-stream" if options.get("format") in {*gorilla.VALUE_FORMATS.values(), "TSV1"} else "existing-codec-operation"
    return {"selection": selection, "version": version, "codec": codec, "dtype": dtype, "shape": prepared.shape,
            "execution": execution, "input_assessment": _input_assessment(selection, prepared, options, doc["input"], values),
            **options, "input_bytes": len(values) + len(timestamps or b"") + len(prepared.start_axis or b"") + coordinate_bytes,
            "value_bytes": len(values), "time_axis_bytes": len(timestamps or b""),
            "time_axis": timestamps is not None, "start_time_bytes": len(prepared.start_axis or b""), "load_ns": load_ns,
            "provenance": prepared.provenance}


def check(config_path: Path, project_root: Path | None = None):
    doc, prepared, load_ns = prepare(config_path, project_root=project_root)
    project_root = project_root or Path(__file__).resolve().parents[2]
    return check_window(project_root, doc, prepared, load_ns)


def check_window(root, doc, prepared, load_ns, *, verify_native=False, training=None):
    def inspect(root, document, window, load_ns):
        info = _check_prepared(root, document, window, load_ns, training=training)
        if verify_native:
            _check_native_codec(root, window, info)
            _measurement_limits(document)
        return info

    plan = table_delivery.plan(root, doc, prepared, inspect)
    if plan is not None:
        return plan.info(load_ns)
    return table_delivery.direct_info(doc, inspect(root, doc, prepared, load_ns))


def _check_native_codec(root, prepared, info):
    selection = info['selection']
    if selection in ELF_MODES:
        if info.get('operation') == 'transport':
            Transport(root, ELF_MODES[selection])
        else:
            elf_api(root)
    elif selection in CHIMP_MODES:
        chimp_api(root)
    elif selection in FPZIP_SELECTIONS:
        fpzip.Codec(root)
    elif selection in CAMEL_SELECTIONS:
        camel.Codec(root)
    elif selection in GORILLA_SELECTIONS:
        if prepared.time_axis is None:
            gorilla.ValueChunk(root, selection)
        else:
            gorilla.Gorilla(root, selection == '8')
    elif selection == '35' and info.get('operation') == 'continuation':
        lz4_continuation.Codec(root)
    elif selection in LZBENCH_SELECTIONS - {'36', '37'} and info.get('native_format') != 'LBE1':
        lzbench.Blocks(root, selection, info['level'])
    elif selection in ENTROPY_SELECTIONS and info.get('frame') != 'ETB1':
        entropy.Entropy(root)
    elif selection in PCODEC_SELECTIONS:
        pcodec.Pcodec(root)
    elif selection in NEATS_SELECTIONS:
        neats.Neats(root, selection)
    elif selection in SERIES_SELECTIONS - MIXSIM_SELECTIONS:
        if selection in timed_models.PROFILES and prepared.time_axis is not None:
            timed_models.Codec(root, selection)
        elif selection != '43' or not info.get('model'):
            series.open_codec(root, selection, info['dtype'])
    elif selection in MODEL_SELECTIONS - models.PIECEWISE_MODES.keys():
        models.Codec(root, selection)
    elif selection in WORD_SELECTIONS:
        word.Codec(root, selection)
    elif selection in tba.CODECS:
        tba.Codec(root, selection)
    elif selection in FPC_SELECTIONS:
        fpc.FPC(root)
    elif selection in TSX_SELECTIONS:
        tsx.Tsx(root)
    elif selection in MGARDX_SELECTIONS:
        mgardx.Codec(root, selection)
    elif selection in SZ_SELECTIONS:
        SZ_FAMILIES[selection].Codec(root)
    elif selection in ZFP_SELECTIONS and info['backend'] != 'cuda':
        (zfp.Array if info['operation'] == 'array' else zfp.Zfp)(root)


def _check_prepared(project_root, doc, prepared, load_ns, *, training=None):
    info = _inspect(doc, prepared, load_ns)
    if info["selection"] in NEATS_SELECTIONS:
        neats.input_offset(prepared.column(0), info)
    if info["selection"] in SERF_SELECTIONS:
        codec = serf.Codec(project_root or Path(__file__).resolve().parents[2], info["selection"])
        sample = serf.Measurement()
        with codec.context(serf.WIDTHS[info["dtype"]], info, sample):
            info["effective_epsilon"] = sample.effective_epsilon
    if info["selection"] in MIXSIM_SELECTIONS:
        codec = mixsim.Codec(project_root or Path(__file__).resolve().parents[2], info["selection"])
        info["effective_epsilon"], _ = codec.epsilon(prepared.column(0), prepared.shape[0], info)
    if info["selection"] == "43" and info.get("model"):
        codec = series.open_codec(project_root or Path(__file__).resolve().parents[2], "43")
        with codec.model(info["model"]):
            pass
    if info["selection"] == "80":
        codec = corad.Codec(project_root, "80")
        if training is None:
            codec.validate_model(*prepared.shape, info)
        else:
            train_doc, train_window, _ = prepare(training, project_root=project_root)
            if train_window.shape[1] != prepared.shape[1]:
                raise ValueError(f"CORAD training data has {train_window.shape[1]} columns; received {prepared.shape[1]}")
            tricklet = train_doc.get('training', {}).get('tricklet', 4)
            if prepared.shape[0] < tricklet:
                raise ValueError(f"CORAD requires at least one complete tricklet of {tricklet} rows")
    if info["selection"] in ALP_SELECTIONS:
        alp.Alp(project_root or Path(__file__).resolve().parents[2]).check_backend(info["backend"], int(info["dtype"][5:]))
    if info["selection"] in ZFP_SELECTIONS and info["backend"] == "cuda":
        zfp.Zfp(project_root or Path(__file__).resolve().parents[2]).check_backend("cuda")
    if info["selection"] in hire.CODECS:
        hire.Codec(project_root or Path(__file__).resolve().parents[2], info["selection"])
    if info["selection"] in SPRINTZ_SELECTIONS:
        sprintz.Sprintz(project_root or Path(__file__).resolve().parents[2])
    if info["selection"] in models.PIECEWISE_MODES:
        codec = models.Codec(project_root or Path(__file__).resolve().parents[2], info["selection"])
        info["estimated_work_bytes"] = codec.check_workspace(prepared.shape[0], info)
    if info["selection"] in {"36", "37"} and info.get("native_format") != "LBE1":
        with lzbench.Blocks(project_root or Path(__file__).resolve().parents[2], info["selection"], info["level"]).context():
            pass
    if info.get("native_format") == "LBE1":
        _, _, raw, _ = _input_for(doc, prepared)
        dictionary = lzbench_extended.dictionary_for(info, raw)
        lzbench_extended.Codec(project_root or Path(__file__).resolve().parents[2], info["selection"]).validate(info, dictionary)
    if info.get("frame") == "ETB1":
        codec = entropy.Entropy(project_root or Path(__file__).resolve().parents[2])
        _, _, raw, _ = _input_for(doc, prepared)
        with codec.table(info["selection"], read_artifact(info["model"], "native entropy table")) as (ctx, _):
            codec.validate_table_input(ctx, raw)
    return info


_native_encode_observer = ContextVar("native_encode_observer", default=None)


def _chimp_encode_observed(root, algorithm, dtype, window, values, count, block_values,
                           incremental, stages, observe):
    parts, sizes, wall, cpu = [], [], 0, 0
    width = WIDTH[dtype]
    for start in range(0, count, block_values):
        stop = min(count, start + block_values)
        part, _, elapsed, used_cpu = chimp_encode_column(
            root, algorithm, dtype, window, values[start * width:stop * width], stop - start,
            block_values, incremental=incremental)
        observe(1)
        parts.append(part)
        sizes.append(len(part))
        wall += elapsed
        cpu += used_cpu
    frame, joined = measure(b"".join, parts)
    stages.append(("chimp_join_encoded_blocks", joined, len(frame), len(frame), len(frame)))
    return frame, tuple(sizes), wall, cpu


def _serf_encode_observed(codec, values, dtype, rows, info, observe):
    name = "encode_block" if info.get("append_values") is None else "finish"
    encode = getattr(codec, name)

    def recording(*args):
        status = encode(*args)
        if not status:
            observe(1)
        return status

    setattr(codec, name, recording)
    try:
        return codec.encode(values, dtype, rows, info)
    finally:
        setattr(codec, name, encode)


_TIMING_OPTIONS = {"warmup", "cache_regime", "llc_bytes"}


def _default_llc_bytes():
    if not sys.platform.startswith("linux"):
        return 16 * 1024 * 1024
    caches = set()
    for path in Path("/sys/devices/system/cpu").glob("cpu*/cache/index3"):
        try:
            shared = (path / "shared_cpu_list").read_text(encoding="utf-8").strip()
            raw_size = (path / "size").read_text(encoding="utf-8").strip()
            match = re.fullmatch(r"(\d+)\s*([KMG])?", raw_size, re.IGNORECASE)
            if not match:
                continue
            size = int(match.group(1)) * {None: 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[match.group(2).upper() if match.group(2) else None]
            caches.add((shared, size))
        except (OSError, ValueError):
            continue
    total = sum(size for _, size in caches)
    return total if total > 0 else 16 * 1024 * 1024


def _timing_options(doc):
    execution = doc.get("execution", {})
    if not isinstance(execution, dict):
        raise ValueError("execution must be an object")
    warmup = execution.get("warmup", 1)
    cache_regime = execution.get("cache_regime", "hot_cache")
    llc_bytes = execution.get("llc_bytes", _default_llc_bytes())
    if type(warmup) is not int or warmup < 0:
        raise ValueError("execution.warmup must be a nonnegative integer")
    if cache_regime not in ("hot_cache", "cold_cache"):
        raise ValueError("execution.cache_regime must be hot_cache or cold_cache")
    if type(llc_bytes) is not int or llc_bytes <= 0:
        raise ValueError("execution.llc_bytes must be a positive integer")
    return {"warmup": warmup, "cache_regime": cache_regime, "llc_bytes": llc_bytes}


def _latency_distribution(direction, samples):
    ordered = sorted(samples)

    def percentile(q):
        position = (len(ordered) - 1) * q
        left, right = math.floor(position), math.ceil(position)
        return ordered[left] + (ordered[right] - ordered[left]) * (position - left)

    mean = statistics.mean(samples)
    return {f"{direction}_ns_{key}": value for key, value in {
        "p05": percentile(.05), "p50": _median(samples), "p95": percentile(.95),
        "p99": percentile(.99), "iqr": percentile(.75) - percentile(.25),
        "cv": statistics.pstdev(samples) / mean if len(samples) >= 2 and mean else None,
    }.items()}


def _flush_cache(scratch):
    # Read one byte per cache line across the entire buffer.
    sum(memoryview(scratch)[::64])


def _mallinfo_reader():
    class Mallinfo2(ctypes.Structure):
        _fields_ = [(name, ctypes.c_size_t) for name in (
            "arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks", "fsmblks",
            "uordblks", "fordblks", "keepcost")]

    try:
        mallinfo = ctypes.CDLL(None).mallinfo2
        mallinfo.argtypes = []
        mallinfo.restype = Mallinfo2
        return lambda: mallinfo().uordblks
    except (OSError, AttributeError):
        return None


def _process_memory(read_heap):
    sample = {}
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        sample["ru_maxrss_bytes"] = peak if sys.platform == "darwin" else peak * 1024
    except (ImportError, OSError):
        pass
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/status", encoding="ascii") as status:
                for line in status:
                    key, _, value = line.partition(":")
                    if key in ("VmHWM", "VmRSS"):
                        sample[key] = int(value.split()[0]) * 1024
                    if "VmHWM" in sample and "VmRSS" in sample:
                        break
        except OSError:
            pass
    if read_heap is not None:
        sample["c_heap_bytes"] = read_heap()
    return sample


def _memory_summary(samples):
    def delta(key):
        return max((after[key] - before[key] for before, after in samples
                    if key in before and key in after), default=None)

    return {"os_peak_rss_bytes": max((snapshot[key] for pair in samples for snapshot in pair
                                     for key in ("ru_maxrss_bytes", "VmHWM", "VmRSS") if key in snapshot),
                                    default=None),
            "os_rss_delta_bytes": delta("VmRSS"), "c_heap_delta_bytes": delta("c_heap_bytes")}


def _timing_summary(logical_bytes, encode, decode, forward, reverse, cold):
    result = {"logical_value_bytes": logical_bytes,
              "cold_start_encode_ns": cold[0], "cold_start_decode_ns": cold[1]}
    for direction, native, total in (("encode", encode, forward), ("decode", decode, reverse)):
        result.update(_latency_distribution(direction, native))
        for key, samples in (("logical", native), ("e2e", total)):
            duration = _median(samples)
            result[f"{key}_{direction}_bytes_per_second"] = logical_bytes * 1e9 / duration if duration else None
    return result


def _table_timing(record, doc, prepared):
    record["execution"].update(_timing_options(doc))
    groups = [stage.pop("window_metrics") for stage in record["performance"]["stages"]
              if "window_metrics" in stage]
    if not groups:
        return
    # Native table timings measure group work, which can overlap across workers.
    measured = list(zip(*(group["samples"] for group in groups)))
    encode, decode, forward, reverse = ([sum(sample[key] for sample in repetition) for repetition in measured]
                                       for key in ("encode_ns", "decode_ns", "encode_window_ns", "decode_frame_ns"))
    cold = tuple(sum(group[key] for group in groups) if groups[0][key] is not None else None
                 for key in ("cold_start_encode_ns", "cold_start_decode_ns"))
    logical_bytes = prepared.shape[0] * sum(WIDTH[dtype] for dtype in prepared.dtypes)
    record.update(_timing_summary(logical_bytes, encode, decode, forward, reverse, cold))
    record.update(encode_ns_median=_median(encode), decode_ns_median=_median(decode),
                  repetitions=len(measured))
    record["execution"]["timing_scope"] = "sum_of_group_times"
    record.update(_memory_summary([(phase["before"], phase["after"]) for group in groups
                                   for sample in group["samples"] for phase in sample["memory"].values()]))


def _median(values):
    ordered = sorted(values)
    count = len(ordered)
    return ordered[count // 2] if count % 2 else (ordered[count // 2 - 1] + ordered[count // 2]) // 2


def run(project_root: Path, config_path: Path, output: Path, *, model: Path | None = None,
        dataset: Path | None = None, manifest: Path | None = None):
    started = time.perf_counter_ns()
    if output.exists():
        raise FileExistsError(f"run directory already exists: {output}")
    window_started = time.perf_counter_ns()
    input_stages = []
    published = resolve_published(dataset, manifest=manifest) if dataset is not None else None
    doc, prepared, load_ns = prepare(config_path, model=model, project_root=project_root, input_stages=input_stages,
                                     dataset=published)
    plan = table_delivery.plan(project_root, doc, prepared, _check_prepared)
    if plan is not None:
        result = table_delivery.run(project_root, output, plan, load_ns, input_stages, started)
        _table_timing(result, doc, prepared)
    else:
        result = _run_prepared(project_root, doc, prepared, load_ns, input_stages, started, window_started, output)
    if published is not None and published.effective_bitwidth is not None:
        count = math.prod(prepared.shape)
        bits_per_value = 8 * result["payload_bytes"] / count
        result.update(effective_bitwidth=published.effective_bitwidth, bits_per_value=bits_per_value,
                      effective_CR=published.effective_bitwidth / bits_per_value)
    if plan is not None or published is not None and published.effective_bitwidth is not None:
        (output / "records.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _measurement_limits(doc):
    repetitions = doc.get('repetitions', 3)
    if type(repetitions) is not int or not 1 <= repetitions <= 1000:
        raise ValueError('repetitions must be an integer in [1, 1000]')
    limits = []
    for key in ('min_encode_ms', 'min_decode_ms'):
        duration = doc.get(key, 0)
        if type(duration) not in (int, float) or not 0 <= duration < float('inf'):
            raise ValueError(f'{key} must be a finite nonnegative number')
        limits.append(math.ceil(duration * 1_000_000))
    return repetitions, *limits


def _run_prepared(project_root, doc, prepared, load_ns=0, input_stages=(), started=None,
                  window_started=None, output=None, *, encode_only: bool = False):
    started = time.perf_counter_ns() if started is None else started
    window_started = started if window_started is None else window_started
    info = _inspect(doc, prepared, load_ns)
    selection, dtype, values, timestamps = _input_for(doc, prepared)
    elf_mode = ELF_MODES.get(selection)
    chimp_mode = CHIMP_MODES.get(selection)
    fpzip_codec = fpzip.Codec(project_root) if selection in FPZIP_SELECTIONS else None
    camel_codec = camel.Codec(project_root) if selection in CAMEL_SELECTIONS else None
    gorilla_mode = selection in GORILLA_SELECTIONS
    gorilla_forward_copies, gorilla_reverse_copies = [], []
    gorilla_values = gorilla_mode and timestamps is None
    gorilla_codec = (gorilla.ValueChunk(project_root, selection) if gorilla_values else
                     gorilla.Gorilla(project_root, selection == "8") if gorilla_mode else None)
    chimp_incremental = chimp_mode is not None and info["operation"] == "lifecycle"
    start_axis = prepared.start_axis
    restored_start_axis = None
    restored_coordinates = None
    seeks, online_rounds = [], []
    lzbench_mode = selection in LZBENCH_SELECTIONS
    continuation = selection == "35" and info.get("operation") == "continuation"
    extended_bytes = lzbench_mode and info.get("native_format") == "LBE1"
    byte_codec = (lz4_continuation.Codec(project_root) if continuation else
                  lzbench_extended.Codec(project_root, selection) if extended_bytes else
                  lzbench.Blocks(project_root, selection, info["level"]) if lzbench_mode else None)
    dictionary_prepare, dictionary_restore, byte_workers = [], [], []
    continuation_forward, continuation_reverse = [], []
    byte_blocks_forward, byte_blocks_reverse = [], []
    dictionary_frames_pack, dictionary_frames_unpack = [], []
    dictionary = b""
    if extended_bytes:
        dictionary, dictionary_read = measure(lzbench_extended.dictionary_for, info, values)
    entropy_mode = selection in ENTROPY_SELECTIONS
    entropy_forward, entropy_reverse = [], []
    entropy_codec = entropy.Entropy(project_root) if entropy_mode else None
    entropy_table = entropy_mode and info["operation"] == "table"
    if entropy_table:
        dictionary, dictionary_read = measure(read_artifact, info["model"], "native entropy table")
    pcodec_mode = selection in PCODEC_SELECTIONS
    pcodec_codec = pcodec.Pcodec(project_root) if pcodec_mode else None
    pcodec_stages = ([], [])
    lossy_serf_mode = selection in SERF_SELECTIONS
    serf_codec = serf.Codec(project_root, selection) if lossy_serf_mode else None
    serf_rounds = []
    neats_mode = selection in NEATS_SELECTIONS
    neats_execution = []
    neats_codec = neats.Neats(project_root, selection) if neats_mode else None
    forward_shift, inverse_shift = [], []
    timed_model = selection in timed_models.PROFILES and timestamps is not None
    series_codec = (timed_models.Codec(project_root, selection) if timed_model else series.open_codec(project_root, selection, dtype)) \
        if selection in SERIES_SELECTIONS else None
    mixsim_mode = selection in MIXSIM_SELECTIONS
    model_codec = models.Codec(project_root, selection) if selection in MODEL_SELECTIONS else None
    if selection in models.PIECEWISE_MODES:
        info["estimated_work_bytes"] = model_codec.check_workspace(prepared.shape[0], info)
    word_codec = word.Codec(project_root, selection) if selection in WORD_SELECTIONS else None
    layout_simd = doc.get('execution', {}).get('layout_simd', 'auto')
    table_codec = _table_codec(project_root, selection, layout_simd) if selection in TABLE_SELECTIONS else None
    adapter_samples = {}
    abba_fill_rounds = {}
    comparable_values = values
    fpc_mode = selection in FPC_SELECTIONS
    fpc_codec = fpc.FPC(project_root) if fpc_mode else None
    fpc_rounds = []
    tsx_mode = selection in TSX_SELECTIONS
    tsx_codec = tsx.Tsx(project_root) if tsx_mode else None
    tsx_stages = {}
    mgard_codec = mgardx.Codec(project_root, selection) if selection in MGARDX_SELECTIONS else None
    sz_codec = SZ_FAMILIES[selection].Codec(project_root) if selection in SZ_SELECTIONS else None
    zfp_mode = selection in ZFP_SELECTIONS
    zfp_array = zfp_mode and info["operation"] == "array"
    zfp_codec = (zfp.Array if zfp_array else zfp.Zfp)(project_root) if zfp_mode else None
    zfp_decode_backend = "cuda" if zfp_mode and info["backend"] == "cuda" else "serial"
    if zfp_decode_backend == "cuda":
        zfp_codec.check_backend("cuda")
    zfp_workers, alp_paths, array_samples, titchy_stream_samples, titchy_queries = [], [], [], [], []
    zfp_field_prepare = []
    sprintz_preparations, sprintz_decoded_rounds = [], []
    sprintz_mode = selection in SPRINTZ_SELECTIONS
    sprintz_codec = sprintz.Sprintz(project_root) if sprintz_mode else None
    alp_mode = selection in ALP_SELECTIONS
    alp_codec = alp.Alp(project_root) if alp_mode else None
    if alp_mode:
        alp_codec.check_backend(info["backend"], int(dtype[5:]))
    transport = Transport(project_root, elf_mode) if info.get("operation") == "transport" else None
    first_outputs = []
    block_values = info.get("block_values", 512)
    window = doc.get("params", {}).get("window", 1 if selection == "5" else 128)
    codec = info["codec"]
    minimum_repetitions, min_encode, min_decode = _measurement_limits(doc)
    chunk_count = (prepared.shape[0] + 511) // 512
    if chimp_mode is not None:
        chunk_count = max(1, (prepared.shape[0] + block_values - 1) // block_values)
    if lzbench_mode:
        block_bytes = info["block_bytes"]
        data_bytes = len(values) - info.get("prefix_bytes", 0)
        chunk_count = (data_bytes + block_bytes - 1) // block_bytes
    if entropy_mode:
        chunk_count = (len(values) + entropy.BLOCK - 1) // entropy.BLOCK
    calls_per_repetition = (1 if elf_mode is not None or gorilla_mode or pcodec_mode or lossy_serf_mode or neats_mode or fpc_mode or tsx_mode or zfp_mode or sz_codec or mgard_codec or series_codec or model_codec or word_codec or table_codec or alp_mode or camel_codec or fpzip_codec else chunk_count)
    if sprintz_mode:
        calls_per_repetition = ((prepared.shape[0] + info["block_rows"] - 1) // info["block_rows"])
    if selection == "79":
        calls_per_repetition = max(1, (prepared.shape[0] + info["block_values"] - 1) // info["block_values"])
    encode_wall, encode_cpu, decode_wall, decode_cpu = [], [], [], []
    native_payload_bytes = None
    layout_encode_wall, layout_encode_cpu, layout_encode_alloc = [], [], []
    layout_decode_wall, layout_decode_cpu, layout_decode_alloc = [], [], []
    frame, lengths, chunk_sizes, restored, restored_axis = None, None, None, None, None
    round_wall, query_rounds, forward_wall, reverse_wall = [], [], [], []
    hire_layers = ([{"request": request, "samples": []} for request in info["decode_requests"]]
                   if selection in hire.CODECS else [])
    total_encode = total_decode = 0
    timing_options = _timing_options(doc)
    info["execution"].update(timing_options)
    warmups_left = timing_options["warmup"]
    cold_start = (None, None)
    first_frame_ns = None
    scratch = bytearray(2 * timing_options["llc_bytes"]) if timing_options["cache_regime"] == "cold_cache" else None
    if scratch is not None:
        # Back the buffer with distinct physical pages before reading it.
        scratch[::4096] = b"\x01" * len(scratch[::4096])
    read_heap = _mallinfo_reader()
    memory_samples = []
    observer = _native_encode_observer.get()

    def begin_decode():
        nonlocal forward_finished, encode_after, decode_before
        forward_finished = time.perf_counter_ns()
        if encode_only:
            raise _EncodeOnlyDone(forward_finished - round_start)
        if observe is not None and chimp_mode is None and not lossy_serf_mode:
            blocks = math.ceil(prepared.shape[0] / block_values) if elf_mode is not None else 1
            observe(blocks)
        if measuring:
            encode_after = _process_memory(read_heap)
        if scratch is not None:
            _flush_cache(scratch)
        if measuring:
            decode_before = _process_memory(read_heap)
        return time.perf_counter_ns()

    def finish_decode():
        nonlocal decode_after
        finished = time.perf_counter_ns()
        if measuring:
            decode_after = _process_memory(read_heap)
        return finished

    max_timed_repetitions = max(minimum_repetitions, 1000)
    try:
        while (
            warmups_left
            or len(encode_wall) < minimum_repetitions
            or ((total_encode < min_encode or total_decode < min_decode) and len(encode_wall) < max_timed_repetitions)
        ):
            measuring = warmups_left == 0
            observe = observer if measuring and not encode_wall else None
            forward_finished = encode_after = decode_before = decode_after = None
            if scratch is not None:
                _flush_cache(scratch)
            if measuring:
                encode_before = _process_memory(read_heap)
            round_start = time.perf_counter_ns()
            forward_adapters, reverse_adapters = [], []
            if transport:
                frame, lengths, enc_wall, enc_cpu, first = transport.encode(values, prepared.shape[0], block_values, stages=forward_adapters)
                reverse_started = begin_decode()
                restored, dec_wall, dec_cpu = transport.decode(frame, prepared.shape[0], block_values, lengths,
                                                               stages=reverse_adapters)
                reverse_finished = finish_decode()
                first_outputs.append(first)
            elif elf_mode is not None:
                incremental = info["operation"] == "lifecycle"
                frame, lengths, enc_wall, enc_cpu = elf_encode(project_root, elf_mode, dtype, values,
                                                                prepared.shape[0], block_values, incremental=incremental,
                                                                stages=forward_adapters)
                reverse_started = begin_decode()
                restored, dec_wall, dec_cpu = elf_decode(project_root, elf_mode, dtype, frame,
                                                          prepared.shape[0], block_values, lengths, incremental=incremental,
                                                          stages=reverse_adapters)
                reverse_finished = finish_decode()
            elif chimp_mode is not None:
                if observe is None:
                    frame, chunk_sizes, enc_wall, enc_cpu = chimp_encode_column(
                        project_root, chimp_mode, dtype, window, values, prepared.shape[0], block_values,
                        incremental=chimp_incremental, stages=forward_adapters)
                else:
                    frame, chunk_sizes, enc_wall, enc_cpu = _chimp_encode_observed(
                        project_root, chimp_mode, dtype, window, values, prepared.shape[0], block_values,
                        chimp_incremental, forward_adapters, observe)
                reverse_started = begin_decode()
                restored, dec_wall, dec_cpu = chimp_decode_column(
                    project_root, chimp_mode, dtype, window, frame, prepared.shape[0], chunk_sizes, block_values,
                    incremental=chimp_incremental, stages=reverse_adapters)
                reverse_finished = finish_decode()
            elif gorilla_values:
                rows = prepared.shape[0]
                frame, encoded = gorilla_codec.encode(values, rows, gorilla_forward_copies)
                enc_wall, enc_cpu = encoded.wall_ns, encoded.cpu_ns
                reverse_started = begin_decode()
                restored, decoded = gorilla_codec.decode(frame, rows, gorilla_reverse_copies)
                dec_wall, dec_cpu = decoded.wall_ns, decoded.cpu_ns
                reverse_finished = finish_decode()
            elif fpzip_codec:
                rows, columns = prepared.shape
                encoded = fpzip_codec.encode(values, dtype, rows, columns, info["prec"], field_shape=info.get("field_shape"))
                frame = encoded.data
                forward_adapters.extend(encoded.options["adapter_stages"])
                enc_wall, enc_cpu = encoded.timing.wall_ns, encoded.timing.cpu_ns
                reverse_started = begin_decode()
                decoded = fpzip_codec.decode(frame, dtype, rows, columns, field_shape=info.get("field_shape"))
                reverse_finished = finish_decode()
                restored = decoded.data
                reverse_adapters.extend(decoded.options["adapter_stages"])
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
            elif camel_codec:
                encoded = camel_codec.encode(values, prepared.shape[0], block_values)
                frame = encoded.data
                native_payload_bytes = encoded.options["payload_bytes"]
                forward_adapters.extend(encoded.options["adapter_stages"])
                enc_wall, enc_cpu = encoded.timing.wall_ns, encoded.timing.cpu_ns
                reverse_started = begin_decode()
                decoded = camel_codec.decode(frame, prepared.shape[0])
                reverse_finished = finish_decode()
                restored = decoded.data
                reverse_adapters.extend(decoded.options["adapter_stages"])
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
            elif gorilla_mode:
                rows = prepared.shape[0]
                split = info.get("split_row", 0)
                (frame, enc_wall, enc_cpu, layout_enc_ns, layout_enc_cpu_ns,
                 layout_enc_bytes, prefix_size) = gorilla_codec.encode(
                     timestamps, values, rows, start_axis, split, copies=gorilla_forward_copies)
                reverse_started = begin_decode()
                (restored_axis, restored, restored_start_axis, dec_wall, dec_cpu, layout_dec_ns,
                 layout_dec_cpu_ns, layout_dec_bytes) = gorilla_codec.decode(
                     frame, rows, start_axis is not None, copies=gorilla_reverse_copies)
                reverse_finished = finish_decode()
                if split and measuring:
                    axis = tuple(t for t, in struct.iter_unpack("<q", timestamps))
                    targets = info.get("seek_unix_ms")
                    if targets is None:
                        targets = [axis[info["seek_row"]]]
                    cursor = 0
                    for target, (found, elapsed) in zip(targets, gorilla_codec.seek_many(frame, rows, targets), strict=True):
                        first = bisect_left(axis, target, lo=cursor)
                        cursor = min(first, rows - 1)
                        expected = None
                        if first < rows:
                            pos = first * 8
                            expected = timestamps[pos:pos+8] + values[pos:pos+8]
                            if selection == "8":
                                expected += start_axis[pos:pos+8] if start_axis is not None else bytes(8)
                        if found != expected:
                            raise RuntimeError("Gorilla seek result differs from the forward iterator position")
                        seeks.append({"wall_ns": elapsed.wall_ns, "cpu_ns": elapsed.cpu_ns,
                                      "prefix_bytes": prefix_size, "target_unix_ms": target,
                                      "observed_row": first if found is not None else None,
                                      "observed_unix_ms": axis[first] if found is not None else None})
                layout_encode_wall.append(layout_enc_ns)
                layout_encode_cpu.append(layout_enc_cpu_ns)
                layout_encode_alloc.append(layout_enc_bytes)
                layout_decode_wall.append(layout_dec_ns)
                layout_decode_cpu.append(layout_dec_cpu_ns)
                layout_decode_alloc.append(layout_dec_bytes)
            elif alp_mode:
                alp_encoded = alp_codec.encode_measured(values, int(dtype[5:]), alp.CODECS[selection][0], stages=forward_adapters)
                frame = alp_encoded.data
                reverse_started = begin_decode()
                alp_decoded = alp_codec.decode_measured(frame, prepared.shape[0], info["backend"], stages=reverse_adapters)
                reverse_finished = finish_decode()
                restored = alp_decoded.data
                alp_paths.append("+".join(alp_decoded.options["decode_paths"]))
                enc_wall, enc_cpu = alp_encoded.timing.wall_ns, alp_encoded.timing.cpu_ns
                dec_wall, dec_cpu = alp_decoded.timing.wall_ns, alp_decoded.timing.cpu_ns
                chunk_sizes = None
            elif lossy_serf_mode:
                if observe is None:
                    frame, encoded = serf_codec.encode(values, dtype, prepared.shape[0], info)
                else:
                    frame, encoded = _serf_encode_observed(serf_codec, values, dtype, prepared.shape[0], info, observe)
                reverse_started = begin_decode()
                restored, decoded = serf_codec.decode(frame, dtype, prepared.shape[0])
                reverse_finished = finish_decode()
                serf_rounds.append((encoded, decoded))
                native_payload_bytes = encoded.payload_bytes
                enc_wall, enc_cpu = encoded.native.wall_ns, encoded.native.cpu_ns
                dec_wall, dec_cpu = decoded.native.wall_ns, decoded.native.cpu_ns
                chunk_sizes = None
            elif tsx_mode:
                rows, cols = prepared.shape
                online = tsx.OnlineTimings() if info["operation"] == "online" else None
                if timestamps is None:
                    frame, encoded, forward = tsx_codec.encode_values(values, rows, cols)
                else:
                    frame, encoded, forward = tsx_codec.encode(values, timestamps, rows, cols, info["block_timestamp"], online)
                    if online is not None:
                        online_rounds.append({"append_ns": online.append_ns, "finish_ns": online.finish_ns,
                                              "buffering_delay_rows": rows - 1})
                reverse_started = begin_decode()
                decode = tsx_codec.decode_values if timestamps is None else tsx_codec.decode
                restored, restored_axis, decoded, reverse = decode(frame, rows, cols)
                reverse_finished = finish_decode()
                enc_wall, enc_cpu = encoded.wall_ns, encoded.cpu_ns
                dec_wall, dec_cpu = decoded.wall_ns, decoded.cpu_ns
                native_payload_bytes = len(frame) - tsx.HEADER.size
                for direction, conversions in (("forward", forward), ("reverse", reverse)):
                    for step in conversions:
                        tsx_stages.setdefault((direction, step.name), []).append(step)
                chunk_sizes = None
            elif sprintz_mode:
                rows, cols = prepared.shape
                frame, enc_wall, enc_cpu, native_payload_bytes = sprintz_codec.encode(
                    values, dtype, rows, cols, selection, info["path"], info["message_bytes"],
                    stages=forward_adapters, preparations=sprintz_preparations)
                reverse_started = begin_decode()
                decoded = sprintz_codec.decode(frame, dtype, rows, cols, selection, info["path"])
                reverse_finished = finish_decode()
                sprintz_decoded_rounds.append(decoded._replace(data=b""))
                restored = decoded.data
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
            elif mgard_codec:
                encoded = mgard_codec.encode(values, dtype, *prepared.shape, info)
                frame = encoded.data
                reverse_started = begin_decode()
                threads = info['native_threads'] if info['backend'] == 'openmp' else 0
                decoded = mgard_codec.decode(frame, dtype, *prepared.shape, threads=threads, field_shape=info.get("field_shape"))
                reverse_finished = finish_decode()
                restored = decoded.data
                forward_adapters.extend(encoded.options['adapter_stages'])
                reverse_adapters.extend(decoded.options['adapter_stages'])
                enc_wall, dec_wall = encoded.timing.wall_ns, decoded.timing.wall_ns
                enc_cpu = encoded.timing.cpu_ns if threads <= 1 else None
                dec_cpu = decoded.timing.cpu_ns if threads <= 1 else None
                native_payload_bytes = encoded.options['native_payload_bytes']
                chunk_sizes = None
            elif sz_codec:
                encoded = sz_codec.encode(values, dtype, *prepared.shape, info)
                frame = encoded.data
                reverse_started = begin_decode()
                decoded = sz_codec.decode(frame, dtype, *prepared.shape, field_shape=info.get("field_shape"))
                reverse_finished = finish_decode()
                restored = decoded.data
                forward_adapters.extend(encoded.options["adapter_stages"])
                reverse_adapters.extend(decoded.options["adapter_stages"])
                enc_wall, enc_cpu = encoded.timing.wall_ns, encoded.timing.cpu_ns
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
                native_payload_bytes = len(frame)
                chunk_sizes = None
            elif zfp_mode:
                if zfp_array:
                    zfp_encoded = zfp_codec.encode(values, dtype, *prepared.shape, info)
                    reverse_started = begin_decode()
                    zfp_decoded = zfp_codec.decode(zfp_encoded.data)
                    reverse_finished = finish_decode()
                else:
                    zfp_encoded = zfp_codec.encode(values, dtype, *prepared.shape, info["mode"], info["parameter"],
                                                   info["native_threads"], info["chunk_size"], backend=info["backend"],
                                                   field_shape=info["field_shape"], field_strides=info["field_strides"],
                                                   field_span_bytes=info["field_span_bytes"], field_origin=info["field_origin"])
                    if zfp_encoded.options["field_prepare"] is not None:
                        zfp_field_prepare.append(zfp_encoded.options["field_prepare"])
                    reverse_started = begin_decode()
                    zfp_decoded = zfp_codec.decode(zfp_encoded.data, backend=zfp_decode_backend)
                    reverse_finished = finish_decode()
                frame = zfp_encoded.data
                restored = zfp_decoded.data
                if zfp_array:
                    array_samples.append({k: v for k, v in (zfp_encoded.options | zfp_decoded.options).items()
                                          if k != "adapter_stages"})
                forward_adapters.extend(zfp_encoded.options["adapter_stages"])
                reverse_adapters.extend(zfp_decoded.options["adapter_stages"])
                enc_wall, dec_wall = zfp_encoded.timing.wall_ns, zfp_decoded.timing.wall_ns
                if info["backend"] != "cuda":
                    zfp_workers.append(zfp_encoded.options["workers"])
                enc_cpu = zfp_encoded.timing.cpu_ns if info["native_threads"] == 1 else None
                dec_cpu = zfp_decoded.timing.cpu_ns
                native_payload_bytes = zfp_encoded.options["native_payload_bytes"]
                chunk_sizes = None
            elif fpc_mode:
                rows = prepared.shape[0]
                encoded = fpc_codec.encode(values, rows, info["level"])
                reverse_started = begin_decode()
                decoded = fpc_codec.decode(encoded.data, rows)
                reverse_finished = finish_decode()
                frame, restored = encoded.data, decoded.data
                enc_wall, enc_cpu = encoded.timing.wall_ns, encoded.timing.cpu_ns
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
                native_payload_bytes = len(frame) - fpc.HEADER.size
                fpc_rounds.append((encoded.stages, decoded.stages))
                chunk_sizes = None
            elif series_codec:
                if mixsim_mode:
                    series_encoded = series_codec.encode(values, prepared.shape[0], info, timestamps)
                    frame = series_encoded.data
                    reverse_started = begin_decode()
                    series_decoded, restored_axis = series_codec.decode(frame, prepared.shape[0], info["regular_time_axis"])
                    reverse_finished = finish_decode()
                elif timed_model:
                    rows = prepared.shape[0]
                    series_encoded = series_codec.encode(values, rows, dtype, timestamps, info)
                    frame = series_encoded.data
                    reverse_started = begin_decode()
                    series_decoded, restored_axis = series_codec.decode(frame, rows, dtype)
                    reverse_finished = finish_decode()
                else:
                    rows = prepared.shape[0]
                    series_encoded = None
                    if selection == "43":
                        if series.abba.needs_fill(values):
                            comparable_values, fill = series_codec.fill(values, rows, info["fill_value"])
                            abba_fill_rounds.setdefault("qabba_fill", []).append(fill)
                        start, = struct.unpack_from("<d", values)
                        series_encoded = series_codec.encode(comparable_values, rows, info, start=start)
                    elif "fillm" in info:
                        comparable_values, fill = series_codec.fill(values, rows, info["fillm"])
                        abba_fill_rounds.setdefault("fabba_fillna", []).append(fill)
                    if series_encoded is None:
                        series_encoded = series_codec.encode(comparable_values, rows, info)
                    frame = series_encoded.data
                    reverse_started = begin_decode()
                    series_decoded = series_codec.decode(frame, info.get("codec_input_rows", prepared.shape[0]))
                    reverse_finished = finish_decode()
                restored = series_decoded.data
                enc_wall, enc_cpu = series_encoded.timing.wall_ns, series_encoded.timing.cpu_ns
                if (series_encoded.options or {}).get("encode_threads", 1) > 1:
                    enc_cpu = None
                dec_wall, dec_cpu = series_decoded.timing.wall_ns, series_decoded.timing.cpu_ns
                for direction, part in (("forward", series_encoded), ("reverse", series_decoded)):
                    for name, timing, source_bytes, result_bytes, capacity in (part.options or {}).get("adapter_stages", ()):
                        adapter_samples.setdefault((name, direction), []).append((timing, source_bytes, result_bytes, capacity))
                chunk_sizes = None
            elif model_codec or word_codec or table_codec:
                if table_codec:
                    native = table_codec.encode(values, *prepared.shape, info, timestamps)
                    frame = native.data
                    reverse_started = begin_decode()
                    decode_shape = (native.options["coded_rows"], prepared.shape[1]) if selection == "80" else prepared.shape
                    reconstructed, restored_axis = table_codec.decode(frame, *decode_shape, info)
                    reverse_finished = finish_decode()
                else:
                    adapter = model_codec or word_codec
                    native = (model_codec.encode(values, prepared.shape[0], info, timestamps,
                                                 coordinates=prepared.coordinate_axis) if model_codec
                              else adapter.encode(values, prepared.shape[0], info))
                    frame = native.data
                    reverse_started = begin_decode()
                    reconstructed = adapter.decode(frame, prepared.shape[0], {**info, "native_format": info["format"]})
                    restored_axis = (reconstructed.options or {}).get("restored_axis")
                    restored_coordinates = (reconstructed.options or {}).get("restored_coordinates")
                    reverse_finished = finish_decode()
                restored = reconstructed.data
                native_payload_bytes = (native.options or {}).get("native_payload_bytes", len(frame))
                if selection == "85" and info["operation"] in ("stream", "collect"):
                    titchy_stream_samples.append({k: v for k, v in native.options.items() if k != "adapter_stages"})
                if selection == "85" and info["queries"] and measuring:
                    titchy_queries.append(word_codec.query(frame, prepared.shape[0], info, values))
                for direction, part in (("forward", native), ("reverse", reconstructed)):
                    for name, timing, source_bytes, result_bytes, capacity in (part.options or {}).get("adapter_stages", ()):
                        adapter_samples.setdefault((name, direction), []).append((timing, source_bytes, result_bytes, capacity))
                enc_wall, enc_cpu = native.timing.wall_ns, native.timing.cpu_ns
                dec_wall, dec_cpu = reconstructed.timing.wall_ns, reconstructed.timing.cpu_ns
            elif neats_mode:
                encoded = neats_codec.encode(values, prepared.shape[0], info["bpc"])
                frame = encoded.data
                reverse_started = begin_decode()
                decoded = neats_codec.decode(frame, prepared.shape[0], info["backend"], encoded.offset)
                reverse_finished = finish_decode()
                restored = decoded.data
                enc_wall, enc_cpu = encoded.codec.wall_ns, encoded.codec.cpu_ns
                dec_wall, dec_cpu = decoded.codec.wall_ns, decoded.codec.cpu_ns
                forward_adapters.append(("neats_copy_encoded_frame", encoded.output_copy, len(frame), len(frame), len(frame)))
                size = len(restored)
                reverse_adapters.append((neats.MODEL_LOAD, decoded.model_load, len(frame), None, None))
                neats_execution.append((decoded.backend, decoded.lanes, decoded.native_calls))
                reverse_adapters.append(("neats_copy_output", decoded.output_copy, size, size, size))
                if encoded.offset is not None:
                    forward_shift.append(encoded.shift)
                    inverse_shift.append(decoded.shift)
                chunk_sizes = None
            elif pcodec_mode:
                encoded = pcodec_codec.encode(values, dtype, prepared.shape[0], info["route"],
                                              page_rows=info.get("page_rows", pcodec.DEFAULT_PAGE_ROWS),
                                              page_counts=info.get("page_counts"), uniform_type=info.get("uniform_type", False),
                                              conv1_order=info.get("conv1_order"), delta_order=info.get("delta_order"),
                                              mode=info["mode"], delta=info["delta"],
                                              int_base=info.get("int_base", 0), float_base=info.get("float_base", 1.0),
                                              quant_bits=info.get("quant_bits", 0), compression_level=info["compression_level"], enable_8_bit=info["enable_8_bit"])
                frame = encoded.data
                reverse_started = begin_decode()
                decoded = pcodec_codec.decode(frame, dtype, prepared.shape[0], info["route"])
                reverse_finished = finish_decode()
                restored = decoded.data
                enc_wall, enc_cpu = encoded.timing.wall_ns, encoded.timing.cpu_ns
                dec_wall, dec_cpu = decoded.timing.wall_ns, decoded.timing.cpu_ns
                native_payload_bytes = pcodec.native_payload_size(frame, info["route"])
                for samples, result in zip(pcodec_stages, (encoded, decoded)):
                    samples.append(result.stages)
                chunk_sizes = None
            elif entropy_mode:
                if entropy_table:
                    payload, enc, initialized = entropy_codec.apply_table(selection, dictionary, values, True, stages=entropy_forward)
                    frame, packing = measure(lambda: dictionary + payload)
                    size = len(frame)
                    dictionary_frames_pack.append((packing.wall_ns, packing.cpu_ns, size, size, size))
                    native_payload_bytes = entropy_forward[-1].payload
                    dictionary_prepare.append(initialized)
                    reverse_started = begin_decode()
                    (model, native_blocks), unpacking = measure(lambda: (frame[:len(dictionary)], frame[len(dictionary):]))
                    dictionary_frames_unpack.append((unpacking.wall_ns, unpacking.cpu_ns, size, size, size))
                    restored, dec, initialized = entropy_codec.apply_table(
                        selection, model, native_blocks, False, stages=entropy_reverse)
                    reverse_finished = finish_decode()
                    dictionary_restore.append(initialized)
                else:
                    frame, enc = entropy_codec.timed_encode(selection, values, info, stages=entropy_forward)
                    native_payload_bytes = entropy_forward[-1][0].payload_bytes
                    reverse_started = begin_decode()
                    restored, dec = entropy_codec.timed_decode(selection, frame, stages=entropy_reverse)
                    reverse_finished = finish_decode()
                enc_wall, enc_cpu = enc.wall_ns, enc.cpu_ns
                dec_wall, dec_cpu = dec.wall_ns, dec.cpu_ns
                chunk_sizes = None
            elif extended_bytes:
                forward, reverse = [], []
                payload, chunk_sizes, enc, initialized, workers = byte_codec.apply(
                    values, info, dictionary, True, stages=forward)
                if dictionary:
                    frame, packing = measure(lambda: dictionary + payload)
                    reverse_started = begin_decode()
                    (embedded_dictionary, embedded_payload), unpacking = measure(
                        lambda: (frame[:len(dictionary)], frame[len(dictionary):]))
                    size = len(frame)
                    dictionary_frames_pack.append((packing.wall_ns, packing.cpu_ns, size, size, size))
                    dictionary_frames_unpack.append((unpacking.wall_ns, unpacking.cpu_ns, size, size, size))
                else:
                    frame, embedded_payload, embedded_dictionary = payload, payload, b""
                    reverse_started = begin_decode()
                native_payload_bytes = len(payload)
                dictionary_prepare.append(initialized)
                restored, _, dec, initialized, decode_workers = byte_codec.apply(
                    embedded_payload, info, embedded_dictionary, False, chunk_sizes, len(values), stages=reverse)
                byte_blocks_forward.append(forward)
                byte_blocks_reverse.append(reverse)
                reverse_finished = finish_decode()
                dictionary_restore.append(initialized)
                byte_workers.append({"encode": workers, "decode": decode_workers})
                enc_wall, enc_cpu = enc.wall_ns, enc.cpu_ns
                dec_wall, dec_cpu = dec.wall_ns, dec.cpu_ns
            elif continuation:
                frame, enc, steps, native_payload_bytes = byte_codec.encode(values, info)
                continuation_forward.append(steps)
                reverse_started = begin_decode()
                restored, dec, steps, _ = byte_codec.decode(frame, len(values))
                reverse_finished = finish_decode()
                continuation_reverse.append(steps)
                enc_wall, enc_cpu = enc.wall_ns, enc.cpu_ns
                dec_wall, dec_cpu = dec.wall_ns, dec.cpu_ns
            else:
                forward, reverse = [], []
                frame, chunk_sizes, enc = byte_codec.encode(values, stages=forward)
                reverse_started = begin_decode()
                restored, dec = byte_codec.decode(frame, chunk_sizes, len(values), stages=reverse)
                byte_blocks_forward.append(forward)
                byte_blocks_reverse.append(reverse)
                reverse_finished = finish_decode()
                enc_wall, enc_cpu = enc.wall_ns, enc.cpu_ns
                dec_wall, dec_cpu = dec.wall_ns, dec.cpu_ns
            if first_frame_ns is None:
                first_frame_ns = forward_finished - window_started
            if not measuring:
                if warmups_left == timing_options["warmup"]:
                    cold_start = (enc_wall, dec_wall)
                warmups_left -= 1
                for samples in (first_outputs, gorilla_forward_copies, gorilla_reverse_copies,
                                layout_encode_wall, layout_encode_cpu, layout_encode_alloc,
                                layout_decode_wall, layout_decode_cpu, layout_decode_alloc, alp_paths,
                                serf_rounds, sprintz_preparations, sprintz_decoded_rounds, zfp_field_prepare, zfp_workers,
                                array_samples, fpc_rounds, titchy_stream_samples, neats_execution,
                                forward_shift, inverse_shift, *pcodec_stages, entropy_forward, entropy_reverse,
                                online_rounds, dictionary_prepare, dictionary_restore, byte_blocks_forward,
                                byte_blocks_reverse, dictionary_frames_pack, dictionary_frames_unpack,
                                byte_workers, continuation_forward, continuation_reverse,
                                tsx_stages, abba_fill_rounds, adapter_samples):
                    samples.clear()
                continue
            memory_samples.append(((encode_before, encode_after), (decode_before, decode_after)))
            forward_wall.append(forward_finished - round_start)
            for direction, conversions in (("forward", forward_adapters), ("reverse", reverse_adapters)):
                for name, timing, source, produced, capacity in conversions:
                    adapter_samples.setdefault((name, direction), []).append((timing, source, produced, capacity))
            reverse_wall.append(reverse_finished - reverse_started)
            total_encode += enc_wall
            total_decode += dec_wall
            encode_wall.append(enc_wall)
            encode_cpu.append(enc_cpu)
            decode_wall.append(dec_wall)
            decode_cpu.append(dec_cpu)
            round_wall.append(forward_wall[-1] + reverse_wall[-1])
            for index, layer in enumerate(hire_layers):
                layer_result = (reconstructed if index == 0 else
                                table_codec.decode(frame, *prepared.shape, info, request=layer["request"])[0])
                normalizing, copying = layer_result.options["adapter_stages"]
                _, timing, before, after, allocation = normalizing
                _, copy_time, copy_in, copy_out, copy_allocation = copying
                layer["samples"].append({"wall_ns": layer_result.timing.wall_ns,
                                         "cpu_ns": layer_result.timing.cpu_ns,
                                         "execution": layer_result.options["execution"],
                                         "inverse_normalization": {"wall_ns": timing.wall_ns, "cpu_ns": timing.cpu_ns,
                                                                   "input_bytes": before, "output_bytes": after,
                                                                   "allocated_bytes": allocation, "temporary_peak_bytes": allocation,
                                                                   "in_place": selection == "81"},
                                         "output_copy": {"wall_ns": copy_time.wall_ns, "cpu_ns": copy_time.cpu_ns,
                                                         "input_bytes": copy_in, "output_bytes": copy_out,
                                                         "copied_bytes": copy_out, "allocated_bytes": copy_allocation,
                                                         "temporary_peak_bytes": copy_allocation, "in_place": False},
                                         "quality": series.quality(values, layer_result.data)})
            if neats_mode and info["queries"]:
                query = neats_codec.query(frame, prepared.shape[0], info["backend"], encoded.offset,
                                          info["queries"], restored)
                for key in ("point_access", "range_access"):
                    if key in query:
                        access = query[key]
                        access.update(actual_decompressed_bytes=access["output_copy"]["output_bytes"],
                                      target_query_bytes=access["rows"] * WIDTH[dtype])
                query_rounds.append(query)
            if sprintz_mode and info["native_query"]:
                query_rounds.append(sprintz_codec.query(frame, dtype, rows, cols, selection, info["path"]))
    except _EncodeOnlyDone as done:
        return {"status": "passed", "encode_wall_ns": done.wall_ns}
    max_abs_error = None
    if tsx_mode or selection == "88":
        if restored != values or restored_axis != timestamps:
            raise RuntimeError(f"{codec} recovery differs from its native input")
    elif mgard_codec:
        mgard_quality = mgardx.quality(selection, values, restored, dtype, info)
        max_abs_error = mgard_quality['max_abs_error']
    elif sz_codec:
        sz_quality = sz.quality(values, restored, dtype, info)
        max_abs_error = sz_quality["max_abs_error"]
    elif zfp_mode and info["mode"] != "reversible":
        code = "<" + zfp.PACK_CODES[dtype]
        comparable = values
        if zfp_array and info["updates"]:
            comparable = bytearray(values)
            for index, value in info["updates"]:
                struct.pack_into(code, comparable, index * struct.calcsize(code), value)
        expected = struct.iter_unpack(code, comparable)
        actual = struct.iter_unpack(code, restored)
        max_abs_error = 0
        for (x,), (y,) in zip(expected, actual, strict=True):
            if isinstance(y, float) and not math.isfinite(y):
                raise RuntimeError(f"{codec} produced a nonfinite reconstruction")
            max_abs_error = max(max_abs_error, abs(x - y))
        if info["mode"] == "accuracy" and max_abs_error > info["parameter"]:
            raise RuntimeError("ZFP reconstruction exceeds the requested absolute error")
    elif selection == "80":
        coded_rows = native.options["coded_rows"]
        series_quality = series.quality(memoryview(values)[:len(restored)], restored, dtype)
        series_quality.update(input_rows=prepared.shape[0], recovered_rows=coded_rows,
                              discarded_input_rows=prepared.shape[0] - coded_rows)
        if selection == "89":
            series_quality["integrity_status"] = "ok" if series_quality["bitwise_exact"] else "silent_corruption"
        max_abs_error = series_quality["max_abs_error"]
    elif series_codec or (model_codec and not info.get("lossless")) or info.get("numerical_quality"):
        codec_rows = info.get("codec_input_rows", prepared.shape[0])
        discarded = prepared.shape[0] - codec_rows
        if discarded:
            comparable_values = memoryview(comparable_values)[:codec_rows * 8]
        variable_length = selection in {"41", "42", "43"} or (selection == "51" and info["operation"] == "swab") or info.get("reconstruction") == "patches"
        dense_mixsim = mixsim_mode and (info["regular_time_axis"] or {}).get("mode") == "dense-native-timestamp"
        quality_values = restored
        if dense_mixsim:
            origin = info["regular_time_axis"]["origin_unix_ms"]
            view = memoryview(restored)
            quality_values = b"".join(view[(tick - origin) * 8:(tick - origin + 1) * 8]
                                      for tick, in struct.iter_unpack("<q", timestamps))
        if variable_length and len(comparable_values) != len(restored):
            series_quality = {"bitwise_exact": False, "max_abs_error": None, "rmse": None, "compared_values": 0,
                              "comparison": "different_sample_count"}
        elif selection == "43" and math.isnan(struct.unpack_from("<d", values)[0]):
            series_quality = {"bitwise_exact": False, "max_abs_error": None, "rmse": None, "compared_values": 0,
                              "comparison": "missing_initial_value"}
        elif selection == "79":
            series_quality = word.acd_pair_quality(comparable_values, quality_values, dtype)
        else:
            series_quality = (hire_layers[0]["samples"][-1]["quality"] if hire_layers else
                              series.quality(comparable_values, quality_values, dtype))
        if dense_mixsim:
            series_quality.update(comparison="source_timestamps", interpolated_rows=len(restored)//8 - codec_rows)
        if variable_length or discarded or dense_mixsim:
            series_quality.update(input_rows=prepared.shape[0], recovered_rows=len(restored)//8)
        if discarded:
            series_quality.update(codec_input_rows=codec_rows, discarded_input_rows=discarded)
        if "fillm" in info or selection == "43" and comparable_values != values:
            series_quality.update(reference="native_filled_values", filled_values=sum(math.isnan(x) for x, in struct.iter_unpack("<d", values)))
        if selection == "89":
            series_quality["integrity_status"] = "ok" if series_quality["bitwise_exact"] else "silent_corruption"
        max_abs_error = series_quality["max_abs_error"]
        if ((mixsim_mode and not dense_mixsim) or info.get("explicit_axis")) and restored_axis != timestamps:
            raise RuntimeError(f"{codec} time axis restoration differs from its input")
        if restored_coordinates != prepared.coordinate_axis:
            raise RuntimeError(f"{codec} coordinate restoration differs from its input")
    elif neats_mode:
        errors = [abs(x - y) for (x,), (y,) in zip(struct.iter_unpack("<q", values),
                  struct.iter_unpack("<q", restored), strict=True)]
        max_abs_error = max(errors)
        exact = restored == values
        integer_quality = {"bitwise_exact": exact, "nonzero_error_count": sum(bool(v) for v in errors),
                           "max_abs_error": max_abs_error, "sum_abs_error": sum(errors),
                           "integrity_status": "ok" if exact else "silent_corruption"}
    elif lossy_serf_mode:
        serf_quality = serf.quality(values, restored, dtype, info["epsilon"], encoded.effective_epsilon)
        max_abs_error = serf_quality["max_abs_error"]
    elif (restored != values or ((gorilla_mode or tsx_mode) and restored_axis != timestamps)
          or restored_start_axis != start_axis):
        raise RuntimeError(f"{codec} lossless recovery differs from its native input")
    delivery_started = time.perf_counter_ns()
    if output is not None:
        output.mkdir(parents=True, exist_ok=False)
        (output / "frame.bin").write_bytes(frame)
    input_bytes = info["input_bytes"]
    meta = {"format": "tscb-frame-v1", "selection": selection, "version": info["version"], "codec": codec,
            "mode": elf_mode if elf_mode is not None else chimp_mode, "dtype": dtype,
            "rows": prepared.shape[0], "columns": list(prepared.columns),
            "block_values": block_values if elf_mode is not None else None,
            "window": info.get("window") if (chimp_mode is not None or tsx_mode) else None,
            "chunk_values": block_values if chimp_mode is not None else None,
            "chunk_sizes": list(chunk_sizes) if chunk_sizes is not None else None,
            "bit_lengths": list(lengths) if elf_mode is not None else None,
            "block_bytes": info["block_bytes"] if lzbench_mode else None,
            "entropy_framed": entropy_mode,
            "pcodec_framed": pcodec_mode,
            "serf_framed": selection == "12",
            "serf_qt_framed": selection == "13",
            "neats_framed": neats_mode,
            "fpc_framed": fpc_mode,
            "zfp_framed": zfp_mode,
            "zfp_mode": info["mode"] if zfp_mode else None,
            "zfp_parameter": info["parameter"] if zfp_mode else None,
            "level": info.get("level"),
            "time_axis_embedded": gorilla_mode and not gorilla_values, "payload_bytes": len(frame)}
    if lossy_serf_mode:
        meta.update(requested_epsilon=info["epsilon"], effective_epsilon=encoded.effective_epsilon)
    if (lzbench_mode or entropy_mode) and info.get("input_representation") != "native-typed":
        meta["input_representation"] = info["input_representation"]
        if "byte_value_schema" in info:
            meta["byte_serialization"] = "row-major"
    if entropy_table:
        meta.update(native_format="ETB1", dictionary_bytes=len(dictionary), native_payload_bytes=native_payload_bytes)
    if extended_bytes:
        meta.update(native_format=info["native_format"], dictionary_bytes=len(dictionary),
                    byte_options={k: info[k] for k in ("native_parameters", "native_mode", "level", "streaming", "block_bytes", "native_threads")},
                    native_payload_bytes=native_payload_bytes)
    if continuation:
        meta.update(native_format=info["native_format"], operation=info["operation"],
                    dictionary_bytes=info["prefix_bytes"], native_payload_bytes=native_payload_bytes)
    if gorilla_mode:
        meta.update(start_time_embedded=start_axis is not None)
        if gorilla_values:
            meta["native_format"] = info["format"]
    if chimp_mode is not None or gorilla_mode or tsx_mode:
        meta["operation"] = info["operation"]
    if camel_codec:
        meta.update(native_format=info["format"], operation=info["operation"],
                    block_values=block_values, native_payload_bytes=native_payload_bytes)
    if tsx_mode:
        meta.update(native_format=info["format"], time_axis_embedded=timestamps is not None,
                    native_time_unit=info["native_time_unit"])
    if pcodec_mode:
        meta["pcodec_route"] = info["route"]
    if elf_mode is not None and info["operation"] == "lifecycle":
        meta["operation"] = "lifecycle"
    if transport:
        meta.update(operation="transport", packet_lengths=list(lengths), bit_lengths=None)
    if mixsim_mode:
        meta.update(native_format=info["format"], regular_time_axis=info["regular_time_axis"])
        if dense_mixsim:
            meta["recovered_rows"] = len(restored) // 8
    elif series_codec:
        meta.update(native_format=frame[:4].decode("ascii"))
        if timed_model:
            meta["time_axis_embedded"] = True
        if "codec_input_rows" in info:
            meta["codec_input_rows"] = info["codec_input_rows"]
        if variable_length or "codec_input_rows" in info:
            meta["recovered_rows"] = len(restored)//8
    if fpc_mode or model_codec or word_codec or table_codec:
        meta["native_format"] = info["format"]
        if selection == "65":
            meta.update(window=info["window"], seed=info["seed"])
        if info.get("input_representation") == word.TITCHY_RAW:
            meta["input_representation"] = word.TITCHY_RAW
            if info["operation"] == "stream":
                meta["endian"] = info["endian"]
        if selection == "79":
            meta.update(block_values=info["block_values"], pair_layout=info["pair_layout"])
            if "pair_bits" in info:
                meta["pair_bits"] = info["pair_bits"]
        if selection == "80":
            meta.update(recovered_rows=coded_rows, mode=info["mode"])
        if selection in hire.CODECS:
            meta.update(decode_epsilon=info["decode_epsilon"], native_threads=info["native_threads"],
                        decode_threads=info["decode_threads"])
        if selection == "87":
            meta["mode"] = info["mode"]
            if info["target_epsilon"] is not None:
                meta["target_epsilon"] = info["target_epsilon"]
            else:
                meta["layers"] = info["layers"]
        if selection == "88" or "explicit_axis" in info:
            meta["time_axis_embedded"] = timestamps is not None
        if "explicit_axis" in info:
            meta["explicit_axis"] = info["explicit_axis"]
            if timestamps is not None:
                meta["axis_origin_seconds"] = info["axis_origin_seconds"]
        if prepared.coordinate_axis is not None:
            meta.update(coordinate_axis_dtype="float64", coordinate_column=info["coordinate_column"])
    if neats_mode:
        meta.update(native_format=info["format"], bpc=info["bpc"], backend=info["backend"],
                    inverse_offset=str(encoded.offset) if encoded.offset is not None else None)
    if fpzip_codec:
        meta["codec_options"] = {key: info[key] for key in ("prec", "format")}
    if mgard_codec:
        meta.update(native_format=info['format'], native_payload_bytes=native_payload_bytes,
                    codec_options={key: info[key] for key in mgardx.OPTION_KEYS if key in info})
    if sz_codec:
        meta.update(native_payload_bytes=native_payload_bytes,
                    codec_options={key: info[key] for key in sz.OPTION_KEYS if key in info})
    if (fpzip_codec or sz_codec or mgard_codec) and "field_shape" in info:
        meta["codec_options"]["field_shape"] = info["field_shape"]
    if sprintz_mode:
        meta.update(sprintz_path=info["path"], native_payload_bytes=native_payload_bytes)
    meta_bytes = (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if output is not None:
        (output / "frame.json").write_bytes(meta_bytes)
    delivered = time.perf_counter_ns()
    enc_ns, dec_ns = _median(encode_wall), _median(decode_wall)
    encode_cpu_median = _median([v for v in encode_cpu if v is not None]) if any(v is not None for v in encode_cpu) else None
    decode_cpu_median = _median([v for v in decode_cpu if v is not None]) if any(v is not None for v in decode_cpu) else None
    restored_bytes = len(restored) + len(restored_axis or b"") + len(restored_start_axis or b"") + len(restored_coordinates or b"")
    repetitions = len(encode_wall)
    codec_calls = repetitions * calls_per_repetition
    stages = input_preparation_stages(load_ns, input_bytes, input_stages)
    def adapt(name, direction, timings, source, result, allocated, **resources):
        stages.append(adapter_stage(name, direction,
                      ((t.wall_ns, t.cpu_ns, source, result, allocated) for t in timings), **resources))

    for name, samples in abba_fill_rounds.items():
        stages.extend(series.abba.fill_stages(name, samples))
    for (direction, name), samples in tsx_stages.items():
        last = samples[-1]
        stages.append(adapter_stage(name, direction,
                      ((s.timing.wall_ns, s.timing.cpu_ns, s.source, s.produced, s.allocated) for s in samples),
                      copied_bytes=last.copied, in_place=False))
        stages[-1]["scope"] = last.scope
    if sprintz_mode:
        stages.extend(sprintz.preparation_stages(sprintz_preparations, "forward"))
        stages.extend(_sprintz_reverse_stages(sprintz_decoded_rounds, len(frame), len(restored)))
    if zfp_field_prepare:
        span = info["field_span_bytes"]
        adapt("prepare_zfp_strided_field", "forward", zfp_field_prepare, len(values), span, span,
              copied_bytes=len(values), in_place=False)
    if entropy_forward and not entropy_table:
        stages.extend(entropy.frame_stages("forward", entropy_forward))
        stages.extend(entropy.frame_stages("reverse", entropy_reverse))
    if entropy_table:
        stages.extend(entropy.table_stages("forward", entropy_forward))
        stages.extend(entropy.table_stages("reverse", entropy_reverse))
        for name, direction, samples in (
            ("dictionary_frame_pack", "forward", dictionary_frames_pack),
            ("dictionary_frame_unpack", "reverse", dictionary_frames_unpack),
        ):
            stages.append({**adapter_stage(name, direction, samples, copied_bytes=samples[-1][3], in_place=False),
                           "scope": "framing"})
        adapt("entropy_model_load", "forward", [dictionary_read], len(dictionary), len(dictionary), len(dictionary))
        adapt("entropy_table_initialize", "forward", dictionary_prepare, len(dictionary), None, None)
        adapt("entropy_table_initialize", "reverse", dictionary_restore, len(dictionary), None, None)
    if extended_bytes:
        if dictionary:
            adapt("dictionary_load" if info["model"] else "dictionary_extract", "forward", [dictionary_read],
                  len(dictionary), len(dictionary), len(dictionary), copied_bytes=len(dictionary), in_place=False)
            for name, direction, samples in (
                ("dictionary_frame_pack", "forward", dictionary_frames_pack),
                ("dictionary_frame_unpack", "reverse", dictionary_frames_unpack),
            ):
                stages.append(adapter_stage(name, direction, samples, copied_bytes=samples[-1][3], in_place=False))
        for direction, initialized in (("forward", dictionary_prepare), ("reverse", dictionary_restore)):
            copied = initialized[-1].dictionary_copied_bytes
            stages.append(adapter_stage("native_context_initialize", direction,
                ((t.wall_ns, t.cpu_ns, len(dictionary), None, t.dictionary_allocated_bytes, t.dictionary_peak_bytes)
                 for t in initialized),
                copied_bytes=copied, in_place=False if copied is not None else None))
    if continuation:
        stages.extend(lz4_continuation.stages(continuation_forward, "forward"))
        stages.extend(lz4_continuation.stages(continuation_reverse, "reverse"))
    if gorilla_mode and not gorilla_values:
        sample_layout_bytes = prepared.shape[0] * (24 if selection == "8" else 16)
        stages.append(adapter_stage("native_sample_layout_encode", "forward",
                      ((wall, cpu, input_bytes, sample_layout_bytes, allocated) for wall, cpu, allocated in
                       zip(layout_encode_wall, layout_encode_cpu, layout_encode_alloc, strict=True)),
                      copied_bytes=input_bytes, in_place=False))
    if gorilla_mode:
        stages.append(gorilla.output_copy_stage("forward", gorilla_forward_copies))
    if forward_shift:
        adapt("integer_minimum_shift", "forward", forward_shift, len(values), len(values), len(values),
              copied_bytes=0, in_place=False)
    for (name, direction), samples in adapter_samples.items():
        hire_stage = name in {"hire_normalize", "hire_denormalize"}
        spline_stage = name.startswith("splineop_")
        titchy_raw_stage = name in {"titchy_unpack_raw_samples", "titchy_pack_raw_samples"}
        acd_pair_stage = name.startswith("acd_")
        copied = None
        if spline_stage and ("_copy_" in name or name.endswith("_generate_candidates")):
            copied = samples[-1][1]
        elif hire_stage or name in {"corad_denormalize", series.abba.NORMALIZE, series.abba.DENORMALIZE}:
            copied = 0
        elif name == "corad_normalize":
            copied = 0
        elif name in {"copy_float64_coordinates", "extract_float64_coordinates", "restore_int64_coordinates",
                       "zfp_array_export", "zfp_array_import"}:
            copied = samples[-1][2]
        elif name == series.cameo.LINE_PREFIX:
            copied = samples[-1][2]
        elif name in {"zfp_stage_field_input", "alp_pad_tail_vector"}:
            copied = samples[-1][1]
        elif name in {timed_models.AXIS_PACK, timed_models.AXIS_UNPACK, timed_models.FRAME_PACK,
                      timed_models.FRAME_UNPACK, timed_models.FRAME_COPY, timed_models.OUTPUT_COPY}:
            copied = timed_models.copied_bytes(name, samples[-1][1], samples[-1][2])
        elif name == "qabba_symbol_ids":
            copied = 0
        elif name == "qabba_symbol_id_restore":
            copied = series_decoded.options["symbol_model_bytes"]
        elif name == "dct_frame_unpack":
            copied = samples[-1][1] - series.cameo.DCT_HEADER
        elif name in {"tsf2_unpack_coefficients", "tsf2_unpack_model"}:
            copied = series_decoded.options["retained_coefficient_bytes"]
        elif name == "tsf2_prepare_haar_input":
            copied = samples[-1][1]
        elif name == camel.FRAME_PACK:
            copied = samples[-1][1]
        elif name in ENCODE_FRAME_EXPORT:
            copied = 0 if name.startswith("elf_export_") or name in {"cameo_frame_pack", "dct_frame_pack", "tsf2_pack_coefficients", "tsf2_pack_model"} else samples[-1][2]
        elif name in DECODE_COPY_STAGES | ENCODE_LAYOUT_COPY_STAGES | {camel.ENCODE_COPY, "fpzip_copy_encoded"} or name in DECODE_FRAME_PREPARATION - {neats.MODEL_LOAD, "alp_inspect_header", "zfp_frame_unpack", "cameo_frame_unpack"}:
            copied = samples[-1][2]
        elif name in {mixsim.AXIS_RESTORE, mixsim.EPSILON_PREPARE, "prepare_float64_coordinates", "apca_initialize_weights", "alp_inspect_header", "zfp_frame_unpack", "cameo_frame_unpack"}:
            copied = 0
        elif name == "piecewise_model_storage":
            copied = samples[-1][2] + (len(values) if info["explicit_axis"] else 0)
        elif titchy_raw_stage or acd_pair_stage:
            copied = samples[-1][2] if direction == "reverse" else 0
        stage = adapter_stage(name, direction,
                      ((t.wall_ns, t.cpu_ns, source, result, capacity) for t, source, result, capacity in samples),
                      copied_bytes=copied,
                      in_place=(name == "hire_denormalize" and selection == "81")
                      if hire_stage or spline_stage or titchy_raw_stage or acd_pair_stage or selection in models.PIECEWISE_MODES
                      or name in {"apca_initialize_weights", "copy_float64_coordinates", "restore_int64_coordinates"}
                      else None)
        if isinstance(samples[-1][0], LayoutTiming):
            Layout.annotate(stage, [timing.vector_bytes for timing, *_ in samples])
        if name == "corad_normalize":
            stage["in_place"] = prepared.shape[1] > 1
        elif name in {"corad_denormalize", series.abba.NORMALIZE, series.abba.DENORMALIZE}:
            stage["in_place"] = samples[-1][3] == 0
        if name == "alp_pad_tail_vector":
            for record in (stage, *stage["samples"]):
                record.update(temporary_peak_bytes=record["output_bytes"],
                              padding_bytes=record["output_bytes"] - record["input_bytes"])
            stage["in_place"] = False
        if name in DECODE_FRAME_PREPARATION | ENCODE_FRAME_EXPORT or name in {"pbepla_frame_prefix", "qabba_symbol_frame_unpack",
                timed_models.AXIS_PACK, timed_models.AXIS_UNPACK, timed_models.FRAME_PACK,
                timed_models.FRAME_UNPACK, timed_models.FRAME_COPY}:
            stage.update(scope="framing", in_place=name == "dct_frame_pack")
        elif name in DECODE_COPY_STAGES | ENCODE_LAYOUT_COPY_STAGES | {camel.ENCODE_COPY, "fpzip_copy_encoded", series.cameo.LINE_PREFIX, "zfp_array_export", "zfp_array_import", "zfp_stage_field_input", "qabba_symbol_id_restore", "qabba_symbol_ids", "tsf2_prepare_haar_input", timed_models.OUTPUT_COPY, mixsim.AXIS_RESTORE, mixsim.EPSILON_PREPARE}:
            stage["in_place"] = False
        if name in {"sprintz_copy_native_encoded_blocks", "sprintz_copy_encoded_blocks"}:
            sprintz.block_observations(stage, [d.blocks for d in sprintz_decoded_rounds])
        stages.append(stage)
    if lossy_serf_mode:
        for index, direction in enumerate(("forward", "reverse")):
            stages.extend(serf.stage_records(direction, [pair[index] for pair in serf_rounds]))
    if pcodec_mode:
        for direction, samples in zip(("forward", "reverse"), pcodec_stages):
            stages.extend(pcodec.stage_records(direction, samples))
    if fpc_mode:
        for index, direction in enumerate(("forward", "reverse")):
            stages.extend(fpc.stage_records(direction, [pair[index] for pair in fpc_rounds]))
    if byte_blocks_forward:
        stages.extend(lzbench.buffer_stages("forward", byte_blocks_forward))
        stages.extend(lzbench.buffer_stages("reverse", byte_blocks_reverse))
    prefix_bytes = info["prefix_bytes"] if continuation else 0
    codec_input_bytes, codec_restored_bytes = input_bytes - prefix_bytes, restored_bytes - prefix_bytes
    if gorilla_mode and not gorilla_values:
        codec_input_bytes = codec_restored_bytes = sample_layout_bytes
    if mixsim_mode:
        codec_restored_bytes = len(restored)
    if "codec_input_rows" in info:
        codec_input_bytes = info["codec_input_rows"] * 8
    if timed_model:
        codec_input_bytes = prepared.shape[0] * (12 if selection == "62" else 4)
        codec_restored_bytes = prepared.shape[0] * 4
    if selection in models.PIECEWISE_MODES:
        codec_input_bytes, codec_restored_bytes = 2 * len(values), len(restored)
    if hire_layers:
        codec_input_bytes = adapter_samples[("hire_normalize", "forward")][-1][2]
        codec_restored_bytes = adapter_samples[("hire_denormalize", "reverse")][-1][1]
    if info.get("input_representation") == word.TITCHY_RAW:
        codec_input_bytes = codec_restored_bytes = info["native_samples"] * 8
    if selection == "80":
        codec_input_bytes = codec_restored_bytes = len(restored)
    if selection == "79" and info["pair_layout"]:
        codec_input_bytes = codec_restored_bytes = prepared.shape[0] * 8
    if alp_mode:
        native_payload_bytes = len(frame) - alp.container_header_bytes(prepared.shape[0])
    codec_payload_bytes = len(frame) - 8 if neats_mode else (len(frame) if native_payload_bytes is None else native_payload_bytes)
    codec_encoded_bytes = codec_payload_bytes
    if selection == "87":
        codec_encoded_bytes = native.options.get("full_frame_bytes", codec_payload_bytes)
    elif selection == "85" and info["operation"] == "collect":
        codec_encoded_bytes = native.options["packet_payload_bytes"]
    stages.append({"name": "codec_encode", "scope": "native_codec", "direction": "forward",
                   "calls": codec_calls, "wall_ns": enc_ns, "cpu_ns": encode_cpu_median,
                   "input_bytes": codec_input_bytes,
                   "output_bytes": codec_encoded_bytes,
                   "allocated_bytes": None, "temporary_peak_bytes": None, "measurement": "median_per_repetition"})
    stages.append({"name": "codec_decode", "scope": "native_codec", "direction": "reverse",
                   "calls": codec_calls, "wall_ns": dec_ns, "cpu_ns": decode_cpu_median,
                   "input_bytes": codec_payload_bytes, "output_bytes": codec_restored_bytes,
                   "allocated_bytes": None, "temporary_peak_bytes": None, "measurement": "median_per_repetition"})
    if chimp_mode is not None:
        for stage in stages[-2:]:
            stage["blocks"] = len(chunk_sizes)
        stages[-1]["allocated_bytes"] = codec_restored_bytes
    if camel_codec:
        for stage in stages[-2:]:
            stage["blocks"] = decoded.options["blocks"]
        stages[-1]["allocated_bytes"] = decoded.buffer_bytes
    if elf_mode is not None:
        for stage in stages[-2:]:
            stage["blocks"] = max(1, (prepared.shape[0] + block_values - 1) // block_values)
            if transport:
                stage["packets"] = len(lengths)
        stages[-1]["allocated_bytes"] = codec_restored_bytes
    if lossy_serf_mode:
        for stage in stages[-2:]:
            stage["blocks"] = encoded.blocks
    if alp_mode:
        stages[-2].update(allocated_bytes=alp_encoded.buffer_bytes, rowgroups=alp_encoded.options)
        stages[-1].update(allocated_bytes=alp_decoded.buffer_bytes, decode_paths=alp_decoded.options["decode_paths"])
    if series_codec:
        stages[-2]["allocated_bytes"] = series_encoded.buffer_bytes
        stages[-1]["allocated_bytes"] = series_decoded.buffer_bytes
        stages[-2]["native_threads"] = (series_encoded.options or {}).get("encode_threads", info["native_threads"])
        if series_encoded.options and "workspace_peak_bytes" in series_encoded.options:
            stages[-2]["temporary_peak_bytes"] = series_encoded.options["workspace_peak_bytes"]
        stages[-1]["native_threads"] = 1
        if timed_model:
            stages[-2]["output_bytes"] = series_encoded.options["codec_output_bytes"]
            stages[-1]["input_bytes"] = series_decoded.options["codec_input_bytes"]
        if info.get("format") == "CAM1":
            stages[-2]["output_bytes"] = series_encoded.buffer_bytes
            unpacked_bytes = adapter_samples[("cameo_frame_unpack", "reverse")][-1][2]
            stages[-1].update(input_bytes=unpacked_bytes if dec_ns else 0,
                              output_bytes=series_decoded.buffer_bytes,
                              calls=codec_calls if dec_ns else 0)
        if selection == "53":
            stages[-2]["output_bytes"] = len(values)
            stages[-1].update(input_bytes=len(restored) if dec_ns else 0,
                              output_bytes=len(restored) if dec_ns else 0,
                              calls=codec_calls if dec_ns else 0)
        for frame_step in ("tsf2_unpack_coefficients", "tsf2_unpack_model"):
            if (frame_step, "reverse") in adapter_samples:
                stages[-2]["output_bytes"] = series_encoded.options["codec_output_bytes"]
                stages[-1]["input_bytes"] = adapter_samples[(frame_step, "reverse")][-1][2]
                break
    if model_codec or word_codec or table_codec:
        for stage, result in zip(stages[-2:], (native, reconstructed), strict=True):
            stage["native_threads"] = (info["decode_threads"] if hire_layers and stage["direction"] == "reverse"
                                       else info["native_threads"])
            stage["allocated_bytes"] = result.buffer_bytes
            if result.options and "execution" in result.options:
                stage["execution"] = result.options["execution"]
    if sprintz_mode:
        for stage in stages[-2:]:
            stage["measurement"] = "median_per_repetition"
            stage["native_threads"] = 1
            stage["backend"] = info["backend"]
    encode_counts = decode_counts = [codec_calls // repetitions] * repetitions
    if lossy_serf_mode:
        encode_counts = [pair[0].native_calls for pair in serf_rounds]
        decode_counts = [pair[1].native_calls for pair in serf_rounds]
    elif neats_mode:
        decode_counts = [calls for _, _, calls in neats_execution]
    elif entropy_mode:
        if dictionary:
            encode_counts = [step.blocks for step in entropy_forward]
            decode_counts = [step.blocks for step in entropy_reverse]
        else:
            encode_counts = [step[0].blocks for step in entropy_forward]
            decode_counts = [step[0].blocks for step in entropy_reverse]
    elif series_codec and (selection == "53" or info.get("format") == "CAM1"):
        decode_counts = [int(bool(elapsed)) for elapsed in decode_wall]
    codec_observations(stages[-2], encode_wall, encode_cpu, encode_counts)
    codec_observations(stages[-1], decode_wall, decode_cpu, decode_counts)
    if neats_mode:
        stage = stages[-1]
        stage.update(backend=decoded.backend, backend_lanes=decoded.lanes, native_threads=1)
        for sample, (backend, lanes, _) in zip(stage["samples"], neats_execution, strict=True):
            sample.update(backend=backend, backend_lanes=lanes)
    if mgard_codec:
        for stage in stages[-2:]:
            stage.update(backend=info['backend'], native_threads=info['native_threads'])
    if sz_codec:
        for stage in stages[-2:]:
            stage.update(backend="serial", native_threads=1)
    if zfp_mode:
        encoding, decoding = stages[-2:]
        encoding.update(backend=info["backend"], native_threads=max(zfp_workers, default=None))
        decoding.update(backend=zfp_decode_backend,
                        native_threads=1 if zfp_decode_backend == "serial" else None)
        if zfp_workers:
            for sample, workers in zip(encoding["samples"], zfp_workers, strict=True):
                sample["native_threads"] = workers
    if alp_mode:
        stage = stages[-1]
        stage.update(backend=alp_paths[-1], native_threads=1)
        for sample, path in zip(stage["samples"], alp_paths, strict=True):
            sample["backend"] = path
    if inverse_shift:
        adapt("integer_inverse_shift", "reverse", inverse_shift, len(restored), len(restored), 0,
              copied_bytes=0, in_place=True)
    if gorilla_mode and not gorilla_values:
        stages.append(adapter_stage("native_sample_layout_decode", "reverse",
                      ((wall, cpu, sample_layout_bytes, restored_bytes, allocated) for wall, cpu, allocated in
                       zip(layout_decode_wall, layout_decode_cpu, layout_decode_alloc, strict=True)),
                      copied_bytes=restored_bytes, in_place=False))
    if gorilla_mode:
        stages.append(gorilla.output_copy_stage("reverse", gorilla_reverse_copies))
    rec = {"status": "passed", "selection": selection, "codec": codec, "dtype": dtype,
           "shape": list(prepared.shape), "input_bytes": input_bytes, "value_bytes": len(values),
           "input_assessment": info["input_assessment"],
           "time_axis_bytes": len(timestamps or b""), "start_time_bytes": len(start_axis or b""), "payload_bytes": len(frame),
           "frame_metadata_bytes": len(meta_bytes), "complete_delivery_bytes": len(frame) + len(meta_bytes),
           "compression_ratio_payload": input_bytes / len(frame),
           "compression_ratio_complete_delivery": input_bytes / (len(frame) + len(meta_bytes)),
           "repetitions": repetitions, "encode_ns_median": enc_ns,
           "encode_cpu_ns_median": encode_cpu_median, "decode_ns_median": dec_ns,
           "decode_cpu_ns_median": decode_cpu_median,
           "encode_bytes_per_second": codec_input_bytes * 1_000_000_000 / enc_ns if enc_ns else None,
           "decode_bytes_per_second": codec_restored_bytes * 1_000_000_000 / dec_ns if dec_ns else None,
           "load_ns": load_ns, "input_representation": info.get("input_representation", "native-typed"), "recovery_exact": not lossy_serf_mode and not (zfp_mode and info["mode"] != "reversible"),
           "max_abs_error": max_abs_error,
           "output_directory": str(output.resolve()) if output is not None else None, "execution": info["execution"],
           "performance": {"stages": stages, "end_to_end_ns": time.perf_counter_ns() - started,
                           "window_to_first_frame_ns": first_frame_ns,
                           "frame_delivery_ns": delivered - delivery_started,
                           "window_to_validated_delivery_ns": delivered - window_started,
                           "encode_window_ns_median": _median(forward_wall),
                           "decode_frame_ns_median": _median(reverse_wall),
                           "input_preparation": "adapted" if any(x["scope"] == "adapter" and x["direction"] == "forward" for x in stages) else "direct",
                           "repetitions": [{"repetition": index, "wall_ns": elapsed,
                                            "encode_ns": enc, "decode_ns": dec,
                                            "encode_window_ns": forward, "decode_frame_ns": reverse}
                                           for index, (elapsed, enc, dec, forward, reverse) in enumerate(
                                               zip(round_wall, encode_wall, decode_wall, forward_wall, reverse_wall, strict=True), 1)]},
           "provenance": prepared.provenance}
    logical_bytes = sum(prepared.shape[0] * WIDTH[dtype] for dtype in prepared.dtypes)
    rec.update(_timing_summary(logical_bytes, encode_wall, decode_wall, forward_wall, reverse_wall, cold_start))
    rec.update(_memory_summary([pair for sample in memory_samples for pair in sample]))
    for index, sample in enumerate(rec["performance"]["repetitions"]):
        sample["memory"] = {direction: {"before": before, "after": after}
                            for direction, (before, after) in zip(("encode", "decode"), memory_samples[index])}
    if output is None:
        for stage in stages:
            if stage["name"] == "codec_encode":
                stage["window_metrics"] = {
                    "cold_start_encode_ns": cold_start[0], "cold_start_decode_ns": cold_start[1],
                    "samples": rec["performance"]["repetitions"],
                }
                break
    if 'min_encode_ms' in doc or 'min_decode_ms' in doc:
        rec['performance'].update(encode_ns_total=total_encode, decode_ns_total=total_decode)
    rec.update({key: info[key] for key in ("time_mode", "time_mode_requested", "time_delivery", "time_mode_origin")})
    if "byte_value_schema" in info:
        rec["byte_value_schema"] = info["byte_value_schema"]
    if lossy_serf_mode:
        rec.update(native_payload_bytes=native_payload_bytes, serf_quality=serf_quality,
                   frame_header_bytes=5 + serf.HEADERS[selection][1].size,
                   frame_block_directory_bytes=4 * encoded.blocks,
                   recovery_exact=serf_quality["bitwise_exact"],
                   codec_options={key: info[key] for key in ("format", "window", "adjustment", "block_values", "append_values")
                                  if key in info})
    rec["version"] = info["version"]
    if prepared.coordinate_axis is not None:
        rec.update(coordinate_axis_bytes=info["coordinate_axis_bytes"], coordinate_column=info["coordinate_column"],
                   coordinate_axis_dtype="float64")
    if entropy_mode:
        rec["codec_options"] = {k: info[k] for k in ("operation", "table_log", "max_symbol", "huffman_streams") if k in info}
        rec["native_payload_bytes"] = native_payload_bytes
        if entropy_table:
            rec.update(dictionary_bytes=len(dictionary),
                       frame_block_directory_bytes=entropy_forward[-1].blocks * entropy.ENTRY.size)
    if extended_bytes:
        rec.update(native_payload_bytes=native_payload_bytes, dictionary_bytes=len(dictionary),
                   codec_options={key: info[key] for key in ("operation", "variant", "level", "block_bytes", "native_parameters", "fragment_bytes") if key in info})
        rec["execution"].update(worker_samples=byte_workers)
    if continuation:
        rec.update(native_input_bytes=codec_input_bytes, native_payload_bytes=codec_payload_bytes,
                   dictionary_bytes=prefix_bytes, codec_options={k: info[k] for k in
                   ("operation", "variant", "level", "acceleration", "prefix_bytes", "block_bytes")})
    if transport:
        rec.update(codec_options={"operation": "transport", "block_values": block_values,
                                  "packets": len(lengths), "first_output_ns_median": _median(first_outputs)},
                   native_payload_bytes=len(frame))
    if elf_mode is not None and info["operation"] == "lifecycle":
        rec.update(native_payload_bytes=len(frame), codec_options={
            "operation": "lifecycle", "block_values": block_values, "blocks": len(lengths),
            "first_output": "block end", "first_output_rows": min(prepared.shape[0], block_values),
            "buffers_values_until_finish": elf_mode == ELF_MODES["3"]})
    if series_codec:
        excluded = {"selection", "codec", "dtype", "shape", "execution", "input_bytes", "value_bytes", "time_axis_bytes",
                    "time_axis", "load_ns", "provenance", "model", "format"}
        rec.update(recovery_exact=series_quality["bitwise_exact"] and not dense_mixsim, quality=series_quality,
                   native_payload_bytes=len(frame),
                   codec_options={**{k: v for k, v in info.items() if k not in excluded},
                                  **{k: v for k, v in (series_encoded.options or {}).items() if k not in {"adapter_stages", "codec_output_bytes"}},
                                  "format": meta["native_format"]})
        if timed_model or "codec_input_rows" in info:
            rec["native_input_bytes"] = codec_input_bytes
    if fpzip_codec:
        rec["codec_options"] = meta["codec_options"]
        if info["prec"]:
            rec.update(recovery_exact=series_quality["bitwise_exact"], quality=series_quality)
    if camel_codec:
        rec.update(recovery_exact=series_quality["bitwise_exact"], quality=series_quality,
                   native_payload_bytes=native_payload_bytes, frame_header_bytes=camel.HEADER.size,
                   codec_options={key: info[key] for key in ("operation", "block_values", "format")})
    if model_codec or word_codec or table_codec:
        excluded = {"selection", "codec", "dtype", "shape", "execution", "input_bytes", "value_bytes", "time_axis_bytes",
                    "time_axis", "load_ns", "provenance"}
        settings = {k: v for k, v in info.items() if k not in excluded | {"model"}}
        settings.update({k: v for k, v in (native.options or {}).items() if k in {"effective_gamma", "segments", "segment_emission_rows", "epsilons", "pbepla_layers", "full_frame_bytes", "replay", "actsd_stats"}})
        if selection == "87" and info["target_epsilon"] is not None:
            settings.update({k: reconstructed.options[k] for k in ("layers_used", "bound_met")})
        rec.update(native_payload_bytes=native_payload_bytes, codec_options=settings)
        if selection == "79":
            rec["native_input_bytes"] = codec_input_bytes
            rec["acd_blocks"] = native.options["acd_blocks"]
            rec["frame_block_directory_bytes"] = len(frame) - native_payload_bytes
        if selection == "80":
            rec["native_input_bytes"] = codec_input_bytes
        if info.get("input_representation") == word.TITCHY_RAW:
            rec["native_input_bytes"] = codec_input_bytes
        if (model_codec and not info.get("lossless")) or info.get("numerical_quality"):
            rec.update(recovery_exact=series_quality["bitwise_exact"], quality=series_quality)
    if hire_layers:
        for layer in hire_layers:
            layer["decode_ns_median"] = _median([sample["wall_ns"] for sample in layer["samples"]])
        rec["performance"]["hire_layers"] = hire_layers
    if neats_mode:
        quality = integer_quality if dtype == "int64" else {"bitwise_exact": True}
        rec.update(recovery_exact=quality["bitwise_exact"], quality=quality,
                   codec_options={key: info[key] for key in ("format", "bpc", "backend", "coefficient_types", "value_preparation")},
                   native_payload_bytes=len(frame) - 8)
        rec["codec_options"]["lanes"] = decoded.lanes
        rec["execution"]["backend"] = decoded.backend
        if query_rounds:
            rec["performance"]["native_queries"] = {"input": info["queries"], "samples": query_rounds}
    if fpc_mode:
        rec.update(native_payload_bytes=native_payload_bytes,
                   codec_options={key: info[key] for key in ("format", "level")})
    if tsx_mode:
        rec.update(native_payload_bytes=native_payload_bytes,
                   codec_options={key: info[key] for key in ("format", "window", "native_time_unit", "operation",
                                                            "first_output", "block_timestamp")})
        if online_rounds:
            rec["performance"]["online"] = online_rounds
    if chimp_mode is not None:
        rec["codec_options"] = {key: info[key] for key in ("window", "operation", "block_values", "first_output")}
    if gorilla_mode:
        rec["native_input_bytes"] = codec_input_bytes
        rec["codec_options"] = {key: info[key] for key in
                                ("format", "timestamp_unit", "start_timestamp", "operation", "split_row", "seek_row", "seek_unix_ms") if key in info}
        if seeks:
            rec["performance"]["seek"] = seeks
    if pcodec_mode:
        rec.update(native_payload_bytes=native_payload_bytes,
                   codec_options={key: info[key] for key in ("route", "native_type", "mode_policy", "mode", "delta", "conv1_order",
                                                             "delta_order", "int_base", "float_base", "quant_bits",
                                                             "page_rows", "page_counts", "page_count", "uniform_type", "compression_level", "enable_8_bit")
                                  if key in info})
    if alp_mode:
        rec.update(native_payload_bytes=native_payload_bytes, codec_options={"mode": info["mode"],
                   "encode_counts": alp_encoded.options, **alp_decoded.options})
        rec["execution"]["backend"] = alp_paths[-1]
    if mgard_codec:
        rec.update(native_payload_bytes=native_payload_bytes, codec_options=meta['codec_options'],
                   mgard_quality=mgard_quality, recovery_exact=mgard_quality['bitwise_exact'])
        if 'bound_met' in mgard_quality:
            rec['bound_met'] = mgard_quality['bound_met']
    if sz_codec:
        rec.update(native_payload_bytes=native_payload_bytes, codec_options=meta["codec_options"],
                   sz_quality=sz_quality, recovery_exact=sz_quality["bitwise_exact"])
        if 'bound_met' in sz_quality:
            rec['bound_met'] = sz_quality['bound_met']
    if zfp_mode:
        rec.update(native_payload_bytes=native_payload_bytes,
                   codec_options={key: info[key] for key in
                                  ("operation", "mode", "parameter", "input_layout", "chunk_size", "field_shape", "field_strides", "field_span_bytes")
                                  if key in info and info[key] is not None})
        rec["execution"].update(encode_workers=zfp_workers or None,
                                decode_workers=1 if zfp_decode_backend == "serial" else None,
                                encode_backend=info["backend"], decode_backend=zfp_decode_backend)
        if zfp_array:
            rec["performance"]["array"] = {"updates": info["updates"], "samples": array_samples}
        if info["mode"] == "accuracy":
            rec["error_bound"] = info["parameter"]
    if titchy_stream_samples:
        rec["performance"]["stream"] = {"samples": titchy_stream_samples}
    if titchy_queries:
        rec["performance"]["native_queries"] = {"input": info["queries"], "samples": titchy_queries}
    if sprintz_mode:
        rec.update(native_payload_bytes=native_payload_bytes,
                   codec_options={key: info[key] for key in ("format", "path", "packing", "block_rows", "message_bytes", "backend", "native_threads", "input_layout")})
        if query_rounds:
            rec["performance"]["native_queries"] = {"samples": query_rounds}
    if output is None:
        return rec, meta, frame
    table_delivery.direct_info(doc, rec)
    (output / "records.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return rec


def _sprintz_reverse_stages(decoded_rounds, frame_bytes, size):
    framing = adapter_stage("sprintz_frame_unpack", "reverse",
        ((d.framing.wall_ns, d.framing.cpu_ns, frame_bytes, d.payload_bytes, 0)
         for d in decoded_rounds), copied_bytes=0, in_place=False)
    framing["scope"] = "framing"
    copy = adapter_stage("sprintz_copy_blocks", "reverse",
        ((d.copy.wall_ns, d.copy.cpu_ns, size, size, size, size) for d in decoded_rounds),
        copied_bytes=size, in_place=False)
    native_copy = adapter_stage("sprintz_copy_native_decoded_blocks", "reverse",
        ((d.native_copy.wall_ns, d.native_copy.cpu_ns, size, size, 0) for d in decoded_rounds),
        copied_bytes=size, in_place=False)
    for stage in (native_copy, copy):
        sprintz.block_observations(stage, [d.blocks for d in decoded_rounds])
    stages = [framing, *sprintz.preparation_stages([d.preparation for d in decoded_rounds], "reverse"),
              native_copy, copy]
    if decoded_rounds[-1].join is not None:
        stages.append(adapter_stage("sprintz_join_blocks", "reverse",
            ((d.join.wall_ns, d.join.cpu_ns, size, size, size) for d in decoded_rounds),
            copied_bytes=size, in_place=False))
    return stages


def read_saved_frame(run_dir: Path):
    meta = json.loads((run_dir / "frame.json").read_text(encoding="utf-8"))
    wire = (run_dir / "frame.bin").read_bytes()
    if meta.get("format") not in ("tscb-frame-v1", table_delivery.FORMAT) or len(wire) != meta["payload_bytes"]:
        raise ValueError("invalid frame or payload size")
    return meta, wire


def append_saved(project_root: Path, run_dir: Path, config_path: Path, output: Path):
    meta, prior = read_saved_frame(run_dir)
    if meta["format"] == table_delivery.FORMAT:
        raise ValueError("append requires a native Gorilla chunk")
    saved_selection = str(meta["selection"])
    if saved_selection not in GORILLA_SELECTIONS:
        raise ValueError("append requires a saved Gorilla XORChunk or XOR2Chunk")
    if meta.get("native_format") in gorilla.VALUE_FORMATS.values():
        raise ValueError("append requires a Gorilla T+V frame")
    xor2 = saved_selection == "8"
    if len(prior) < (3 if xor2 else 2) or int.from_bytes(prior[:2], "big") != meta["rows"]:
        raise ValueError("saved Gorilla chunk row count differs from the frame metadata")
    doc, prepared, _ = prepare(config_path, project_root=project_root)
    selection, _, values, timestamps = _input_for(doc, prepared)
    if selection != saved_selection or doc.get("version", meta["version"]) != meta["version"]:
        raise ValueError("append configuration must select the saved Gorilla algorithm and version")
    if timestamps is None:
        raise ValueError("append requires a time axis")
    appended = prepared.shape[0]
    rows = meta["rows"] + appended
    if rows > 65535:
        raise ValueError("Gorilla native chunks support at most 65535 rows after append")
    codec = gorilla.Gorilla(project_root, xor2=xor2)
    wire, wall, cpu, layout_wall, layout_cpu, layout_bytes, copied = codec.append_saved(
        prior, timestamps, values, appended, prepared.start_axis)
    meta.update(rows=rows, payload_bytes=len(wire), operation="append-saved",
                start_time_embedded=meta.get("start_time_embedded", False) or
                (appended > 0 and prepared.start_axis is not None))
    input_bytes = appended * (24 if prepared.start_axis is not None else 16)
    layout = adapter_stage("native_sample_layout_encode", "forward",
                           [(layout_wall, layout_cpu, input_bytes, layout_bytes, layout_bytes)],
                           copied_bytes=input_bytes, in_place=False)
    result = {"selection": selection, "rows": rows, "appended_rows": appended,
              "prefix_bytes": len(prior), "frame_bytes": len(wire),
              "performance": {"native_resume_append": {"wall_ns": wall, "cpu_ns": cpu},
                              "stages": [layout, gorilla.output_copy_stage("forward", [(copied, len(wire))])]}}
    output.mkdir(parents=True, exist_ok=False)
    (output / "frame.bin").write_bytes(wire)
    (output / "frame.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    (output / "append.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def seek_saved(project_root: Path, run_dir: Path, targets: list[int]):
    meta, wire = read_saved_frame(run_dir)
    if meta["format"] == table_delivery.FORMAT:
        raise ValueError("seek requires a native Gorilla chunk")
    selection = str(meta["selection"])
    if selection not in GORILLA_SELECTIONS:
        raise ValueError("seek requires a Gorilla XORChunk or XOR2Chunk run")
    if meta.get("native_format") in gorilla.VALUE_FORMATS.values():
        raise ValueError("seek requires a Gorilla T+V frame")
    if not targets:
        raise ValueError("seek requires at least one timestamp")
    for target in targets:
        int_option({"at_unix_ms": target}, "at_unix_ms", None, -(1 << 63), (1 << 63) - 1)
    xor2 = selection == "8"
    codec = gorilla.Gorilla(project_root, xor2)
    queries = []
    for target, (found, timing) in zip(targets, codec.seek_many(wire, meta["rows"], targets), strict=True):
        sample = None
        if found is not None:
            timestamp, bits = struct.unpack_from("<qQ", found)
            sample = {"timestamp_unix_ms": timestamp, "value_bits": f"0x{bits:016x}"}
            if xor2:
                sample["start_unix_ms"] = struct.unpack_from("<q", found, 16)[0]
        queries.append({"target_unix_ms": target, "sample": sample,
                        "wall_ns": timing.wall_ns, "cpu_ns": timing.cpu_ns})
    return {"selection": selection, "queries": queries}


def recover(project_root: Path, run_dir: Path, output: Path, *, layers=None, target_epsilon=None,
            layout_simd=None, external_workers=None, cpu_budget=None):
    started = time.perf_counter_ns()
    meta, wire = read_saved_frame(run_dir)
    if meta["format"] == table_delivery.FORMAT:
        return table_delivery.recover(project_root, output, meta, wire, started, layers=layers,
                                      target_epsilon=target_epsilon, layout_simd=layout_simd,
                                      external_workers=external_workers, cpu_budget=cpu_budget)
    if any(v is not None for v in (external_workers, cpu_budget)):
        raise ValueError("framework recovery options require an entire-table frame")
    result, time_axis, start_time, coordinate_axis, recovered = _decode_frame(
        project_root, meta, wire, layers=layers, target_epsilon=target_epsilon, layout_simd=layout_simd)
    return _write_recovery(output, result, time_axis, start_time, coordinate_axis, recovered, started)


def _decode_frame(project_root, meta, wire, *, layers=None, target_epsilon=None, layout_simd=None):
    if layout_simd is None:
        layout_simd = 'auto'
    if layout_simd != 'auto':
        Layout(project_root, layout_simd)
    time_axis = start_time = coordinate_axis = None
    recovery_options = {}
    stages = []
    selection = str(meta["selection"])
    if selection == '94' and layers is None:
        if target_epsilon is not None:
            target_epsilon = float_option({'target_epsilon': target_epsilon}, 'target_epsilon', None, positive=True)
    elif layers is not None or target_epsilon is not None:
        if selection != "87":
            raise ValueError("recovery layers require PBEPLA-RR; target_epsilon requires PBEPLA-RR or MDR-X")
        if layers is not None and target_epsilon is not None:
            raise ValueError("choose either layers or target_epsilon for PBEPLA-RR recovery")
        if layers is not None:
            meta.pop("target_epsilon", None)
            meta["layers"] = int_option({"layers": layers}, "layers", None, 1, 16)
        else:
            meta.pop("layers", None)
            meta["target_epsilon"] = float_option({"target_epsilon": target_epsilon}, "target_epsilon", None, positive=True)

    def stage(name, timing, source_bytes, output_bytes, allocated=None, *, copied=None,
              in_place=None, scope="adapter"):
        peak = None if scope == "native_codec" else allocated
        item = adapter_stage(name, "reverse",
                             [(timing.wall_ns, timing.cpu_ns, source_bytes, output_bytes, allocated, peak)],
                             copied_bytes=copied, in_place=in_place)
        item.update(scope=scope, measurement="once_per_recovery")
        if scope == "native_codec":
            item.pop("backend")
        if isinstance(timing, LayoutTiming):
            Layout.annotate(item, [timing.vector_bytes])
        stages.append(item)
        return item

    def codec_stage(timing, payload_bytes, decoded_bytes, allocated=None):
        return stage("codec_decode", timing, payload_bytes, decoded_bytes, allocated, scope="native_codec")

    def embedded_model():
        size = meta["dictionary_bytes"]
        if not size:
            return b"", wire
        (model, payload), timing = measure(lambda: (wire[:size], wire[size:]))
        stage("dictionary_frame_unpack", timing, len(wire), len(wire), len(wire),
              copied=len(wire), in_place=False, scope="framing")
        return model, payload

    def adapter_stages(conversions, *, framing=False):
        for name, timing, source, produced, allocated in conversions:
            if (name in DECODE_FRAME_PREPARATION) == framing:
                stage(name, timing, source, produced, allocated,
                      copied=0 if name in {"alp_inspect_header", "corad_denormalize", mixsim.AXIS_RESTORE} else produced,
                      in_place=name == "corad_denormalize",
                      scope="framing" if framing else "adapter")

    if meta["codec"] == "ELF":
        conversions = []
        rows, block = meta["rows"], meta["block_values"]
        transport = meta.get("operation") == "transport"
        if transport:
            result, wall, cpu = Transport(project_root, meta["mode"]).decode(
                wire, rows, block, meta["packet_lengths"], stages=conversions)
        else:
            result, wall, cpu = elf_decode(project_root, meta["mode"], meta["dtype"], wire, rows, block,
                                           tuple(meta["bit_lengths"]), incremental=meta.get("operation") == "lifecycle",
                                           stages=conversions)
        adapter_stages(conversions, framing=True)
        native = codec_stage(Timing(wall, cpu), len(wire), len(result), len(result))
        native["blocks"] = (rows + block - 1) // block
        if transport:
            native["packets"] = len(meta["packet_lengths"])
        adapter_stages(conversions)
    elif meta["codec"] in {"Chimp", "ChimpN"}:
        conversions = []
        result, wall, cpu = chimp_decode_column(
            project_root, meta["mode"], meta["dtype"], meta["window"], wire, meta["rows"],
            tuple(meta["chunk_sizes"]), meta["chunk_values"], incremental=meta.get("operation") == "lifecycle",
            stages=conversions)
        codec_stage(Timing(wall, cpu), len(wire), len(result), len(result)).update(blocks=len(meta["chunk_sizes"]))
        adapter_stages(conversions)
    elif selection in FPZIP_SELECTIONS:
        decoded = fpzip.Codec(project_root).decode(
            wire, meta["dtype"], meta["rows"], len(meta["columns"]),
            field_shape=meta.get("codec_options", {}).get("field_shape"))
        result = decoded.data
        codec_stage(decoded.timing, len(wire), len(result), decoded.buffer_bytes)
        adapter_stages(decoded.options["adapter_stages"])
    elif selection in CAMEL_SELECTIONS:
        if meta["dtype"] != "float64" or len(meta["columns"]) != 1:
            raise ValueError("Camel recovery requires one float64 value column")
        decoded = camel.Codec(project_root).decode(wire, meta["rows"])
        result = decoded.data
        conversions = decoded.options["adapter_stages"]
        adapter_stages(conversions, framing=True)
        codec_stage(decoded.timing, decoded.options["payload_bytes"], len(result), decoded.buffer_bytes).update(
            blocks=decoded.options["blocks"])
        adapter_stages(conversions)
    elif selection in GORILLA_SELECTIONS and meta.get("native_format") == gorilla.VALUE_FORMATS[selection]:
        copies = []
        result, timing = gorilla.ValueChunk(project_root, selection).decode(wire, meta["rows"], copies)
        codec_stage(timing, len(wire), len(result))
        stages.append({**gorilla.output_copy_stage("reverse", copies), "measurement": "once_per_recovery"})
    elif meta["codec"] in {"Gorilla", "Gorilla XOR2"}:
        codec = gorilla.Gorilla(project_root, meta["codec"] == "Gorilla XOR2")
        copies = []
        (time_axis, result, start_time, wall, cpu, layout_wall, layout_cpu,
         layout_bytes) = codec.decode(wire, meta["rows"], meta.get("start_time_embedded", False), copies=copies)
        native_bytes = meta["rows"] * (24 if selection == "8" else 16)
        restored_bytes = len(time_axis) + len(result) + len(start_time or b"")
        codec_stage(Timing(wall, cpu), len(wire), native_bytes)
        stage("native_sample_layout_decode", Timing(layout_wall, layout_cpu), native_bytes, restored_bytes,
              layout_bytes, copied=restored_bytes, in_place=False)
        stages.append({**gorilla.output_copy_stage("reverse", copies), "measurement": "once_per_recovery"})
    elif selection in ALP_SELECTIONS:
        conversions = []
        decoded = alp.Alp(project_root).decode_measured(wire, meta["rows"], stages=conversions)
        result = decoded.data
        adapter_stages(conversions, framing=True)
        paths = decoded.options["decode_paths"]
        codec_stage(decoded.timing, len(wire) - alp.container_header_bytes(decoded.options["rows"]),
                    len(result), decoded.buffer_bytes).update(
            decode_policy=decoded.options["decode_policy"], decode_paths=paths, backend="+".join(paths), native_threads=1)
        adapter_stages(conversions)
    elif selection in PCODEC_SELECTIONS:
        decoded = pcodec.Pcodec(project_root).decode(wire, meta["dtype"], meta["rows"], meta["pcodec_route"])
        result = decoded.data
        codec_stage(decoded.timing, pcodec.native_payload_size(wire, meta["pcodec_route"]), len(result))
        stages.extend(pcodec.stage_records("reverse", (decoded.stages,), recovery=True))
    elif selection in SERF_SELECTIONS:
        result, measured = serf.Codec(project_root, selection).decode(wire, meta["dtype"], meta["rows"])
        stages.extend(serf.stage_records("reverse", [measured], recovery=True))
        codec_stage(measured.native, measured.payload_bytes, len(result)).update(
            calls=measured.native_calls, blocks=measured.blocks)
        recovery_options["effective_epsilon"] = measured.effective_epsilon
    elif selection in TSX_SELECTIONS:
        codec = tsx.Tsx(project_root)
        decode = codec.decode_values if meta.get("native_format") == "TSV1" else codec.decode
        result, time_axis, timing, conversions = decode(wire, meta["rows"], len(meta["columns"]))
        codec_stage(timing, len(wire) - tsx.HEADER.size, len(result) + len(time_axis or b""))
        for step in conversions:
            stage(step.name, step.timing, step.source, step.produced, step.allocated,
                  copied=step.copied, in_place=False, scope=step.scope)
    elif selection in SPRINTZ_SELECTIONS:
        dtype, columns = meta["dtype"], len(meta["columns"])
        decoded = sprintz.Sprintz(project_root).decode(
            wire, dtype, meta["rows"], columns, selection, meta["sprintz_path"])
        result = decoded.data
        framing, workspace, input_prepare, *conversions = _sprintz_reverse_stages([decoded], len(wire), len(result))
        for item in (framing, workspace, input_prepare, *conversions):
            item["measurement"] = "once_per_recovery"
        stages.extend((framing, workspace, input_prepare))
        codec_stage(decoded.timing, decoded.payload_bytes, len(result), len(result)).update(
            blocks=decoded.blocks, output_buffer_peak_bytes=decoded.max_block_bytes, backend="avx2")
        stages.extend(conversions)
    elif selection in MGARDX_SELECTIONS:
        if meta['version'] != 'unique-v1':
            raise ValueError(f"unsupported {meta['codec']} payload version: {meta['version']}")
        decoded = mgardx.Codec(project_root, selection).decode(
            wire, meta['dtype'], meta['rows'], len(meta['columns']), target=target_epsilon or 0,
            field_shape=meta.get('codec_options', {}).get('field_shape'))
        result = decoded.data
        codec_stage(decoded.timing, decoded.options['native_payload_bytes'], len(result), decoded.buffer_bytes).update(
            backend='serial', native_threads=1)
        adapter_stages(decoded.options['adapter_stages'])
        if target_epsilon is not None:
            recovery_options['target_epsilon'] = target_epsilon
    elif selection in SZ_SELECTIONS:
        if meta["version"] != "unique-v1":
            raise ValueError(f"unsupported {meta['codec']} payload version: {meta['version']}")
        decoded = SZ_FAMILIES[selection].Codec(project_root).decode(
            wire, meta["dtype"], meta["rows"], len(meta["columns"]),
            field_shape=meta.get("codec_options", {}).get("field_shape"))
        result = decoded.data
        codec_stage(decoded.timing, len(wire), len(result), decoded.buffer_bytes).update(
            backend="serial", native_threads=1)
        adapter_stages(decoded.options["adapter_stages"])
    elif selection in ZFP_SELECTIONS:
        array = wire.startswith((b"ZPA1", b"ZPA2"))
        decoded = (zfp.Array(project_root) if array else zfp.Zfp(project_root)).decode(wire)
        result = decoded.data
        framing, *conversions = decoded.options["adapter_stages"]
        stage(framing[0], *framing[1:], copied=0, in_place=False, scope="framing")
        for name, timing, source, produced, allocated in conversions[:-1]:
            stage(name, timing, source, produced, allocated, copied=source, in_place=False)
        codec_stage(decoded.timing, decoded.options["native_payload_bytes"], len(result), decoded.buffer_bytes).update(
            backend="serial", native_threads=1)
        name, timing, source, produced, allocated = conversions[-1]
        stage(name, timing, source, produced, allocated, copied=produced, in_place=False)
    elif selection in FPC_SELECTIONS:
        codec = fpc.FPC(project_root)
        decoded = codec.decode(wire, meta["rows"])
        result = decoded.data
        codec_stage(decoded.timing, len(wire) - fpc.HEADER.size, len(result))
        stages.extend(fpc.stage_records("reverse", [decoded.stages], recovery=True))
    elif selection in MIXSIM_SELECTIONS:
        decoded, time_axis = mixsim.Codec(project_root, selection).decode(
            wire, meta["rows"], meta["regular_time_axis"])
        result = decoded.data
        codec_stage(decoded.timing, len(wire), len(result), decoded.buffer_bytes)
        adapter_stages(decoded.options["adapter_stages"])
    elif selection in timed_models.PROFILES and wire[:4] in {b"PMT1", b"SWT1"}:
        decoded, time_axis = timed_models.Codec(project_root, selection).decode(wire, meta["rows"], meta["dtype"])
        result = decoded.data
        codec_stage(decoded.timing, decoded.options["codec_input_bytes"], decoded.buffer_bytes, decoded.buffer_bytes)
        for name, timing, source, produced, allocated in decoded.options["adapter_stages"]:
            framing = name in {timed_models.AXIS_UNPACK, timed_models.FRAME_UNPACK}
            stage(name, timing, source, produced, allocated, copied=timed_models.copied_bytes(name, source, produced),
                  in_place=False, scope="framing" if framing else "adapter")
    elif selection in SERIES_SELECTIONS:
        decoded = series.open_codec(project_root, selection, meta["dtype"]).decode(wire, meta.get("codec_input_rows", meta["rows"]))
        result = decoded.data
        options = decoded.options or {}
        conversions = options.get("adapter_stages", ())
        framing_names = {"qabba_symbol_frame_unpack", "cameo_frame_unpack", "dct_frame_unpack", "tsf2_unpack_coefficients", "tsf2_unpack_model"}
        framing = next((c for c in conversions if c[0] in framing_names), None)
        if framing is not None:
            name, timing, source, produced, allocated = framing
            copied = (produced if name == "qabba_symbol_frame_unpack"
                      else source - series.cameo.DCT_HEADER if name == "dct_frame_unpack"
                      else options.get("retained_coefficient_bytes", 0))
            stage(name, timing, source, produced, allocated, copied=copied, in_place=False, scope="framing")
        native = codec_stage(decoded.timing, len(wire) if framing is None else framing[3], len(result), decoded.buffer_bytes)
        if framing and framing[0] in {"cameo_frame_unpack", "dct_frame_unpack"} and not decoded.timing.wall_ns:
            native.update(input_bytes=0, output_bytes=0, calls=0)
        if "decode_components" in options:
            native["components"] = options["decode_components"]
        for name, timing, source, produced, allocated in conversions:
            if name not in framing_names:
                copied = (options["symbol_model_bytes"] if name == "qabba_symbol_id_restore"
                          else produced if name == "copy_decoded_values"
                          else 0 if name == series.abba.DENORMALIZE else None)
                stage(name, timing, source, produced, allocated, copied=copied,
                      in_place=name == series.abba.DENORMALIZE)
    elif selection in TABLE_SELECTIONS:
        selection = str(meta["selection"])
        adapter = _table_codec(project_root, selection, layout_simd)
        rows = meta.get("recovered_rows", meta["rows"]) if selection == "80" else meta["rows"]
        decoded, time_axis = adapter.decode(wire, rows, len(meta["columns"]), meta)
        result = decoded.data
        if selection in hire.CODECS:
            execution = decoded.options["execution"]
            normalized_bytes = decoded.options["adapter_stages"][0][2]
            codec_stage(decoded.timing, len(wire), normalized_bytes, decoded.buffer_bytes).update(
                native_threads=execution["configured_threads"], execution=execution)
            for name, timing, source, produced, allocated in decoded.options["adapter_stages"]:
                is_copy = name == "copy_decoded_values"
                stage(name, timing, source, produced, allocated, copied=produced if is_copy else 0,
                      in_place=not is_copy and selection == "81")
        else:
            codec_stage(decoded.timing, len(wire), len(result) + len(time_axis or b""), decoded.buffer_bytes)
            adapter_stages(decoded.options["adapter_stages"])
        if selection == "87" and "target_epsilon" in meta:
            recovery_options = {k: decoded.options[k] for k in ("layers_used", "bound_met")}
        elif selection == "87" and layers is not None:
            recovery_options["layers_used"] = layers
    elif selection in MODEL_SELECTIONS | WORD_SELECTIONS:
        selection = str(meta["selection"])
        if selection in models.PIECEWISE_MODES and meta["version"] != "unique-v1":
            raise ValueError(f"unsupported Piecewise payload version: {meta['version']}")
        adapter = (models.Codec(project_root, selection) if selection in MODEL_SELECTIONS
                   else word.Codec(project_root, selection))
        decoded = adapter.decode(wire, meta["rows"], {**meta, "value_columns": len(meta["columns"])})
        result = decoded.data
        time_axis = (decoded.options or {}).get("restored_axis")
        coordinate_axis = (decoded.options or {}).get("restored_coordinates")
        conversions = (decoded.options or {}).get("adapter_stages", ())
        if selection in MODEL_SELECTIONS:
            native_output = len(result) + (len(coordinate_axis or time_axis or b"") if selection in models.PLR_SELECTIONS else 0)
            codec_stage(decoded.timing, len(wire), native_output, decoded.buffer_bytes)
        elif selection in WORD_SELECTIONS:
            payload_bytes = len(wire)
            if selection == "79":
                rows, block = meta["rows"], meta["block_values"]
                payload_bytes -= ((rows + block - 1) // block) * word.LENGTH.size
            elif wire.startswith(word.TSTR_MAGIC):
                packets = word.TSTR_HEADER.unpack_from(wire)[-1]
                payload_bytes -= word.TSTR_HEADER.size + packets * word.TSTR_PACKET.size
            codec_stage(decoded.timing, payload_bytes, conversions[0][2] if conversions else len(result),
                        decoded.buffer_bytes)
        for name, timing, source, restored_size, allocated in conversions:
            stage(name, timing, source, restored_size, allocated, copied=restored_size, in_place=False)
    elif selection in NEATS_SELECTIONS:
        offset = meta["inverse_offset"]
        decoded = neats.Neats(project_root, selection).decode(
            wire, meta["rows"], meta["backend"], int(offset) if offset is not None else None)
        result = decoded.data
        size = len(result)
        stage(neats.MODEL_LOAD, decoded.model_load, len(wire), None, scope="framing", in_place=False)
        native = codec_stage(decoded.codec, len(wire) - 8, size)
        native.update(requested_backend=meta["backend"], backend=decoded.backend, backend_lanes=decoded.lanes,
                      native_threads=1, calls=decoded.native_calls)
        native["samples"][0]["calls"] = decoded.native_calls
        if decoded.shift is not None:
            stage("integer_inverse_shift", decoded.shift, size, size, 0, copied=0, in_place=True)
        stage("neats_copy_output", decoded.output_copy, size, size, size, copied=size, in_place=False)
    elif selection in ENTROPY_SELECTIONS:
        codec = entropy.Entropy(project_root)
        if meta.get("native_format") == "ETB1":
            model, payload = embedded_model()
            steps = []
            result, timing, initialized = codec.apply_table(selection, model, payload, False, stages=steps)
            stage("entropy_table_initialize", initialized, len(model), None)
            for step in entropy.table_stages("reverse", steps):
                step["measurement"] = "once_per_recovery"
                stages.append(step)
            native = codec_stage(timing, steps[0].payload, len(result))
            native.update(calls=steps[0].blocks, blocks=steps[0].blocks)
            native["samples"][0]["calls"] = steps[0].blocks
        else:
            steps = []
            result, timing = codec.timed_decode(selection, wire, stages=steps)
            for step in entropy.frame_stages("reverse", steps):
                step["measurement"] = "once_per_recovery"
                stages.append(step)
            sample = steps[0][0]
            native = codec_stage(timing, sample.payload_bytes, len(result))
            native.update(calls=sample.blocks, blocks=sample.blocks)
            native["samples"][0]["calls"] = sample.blocks
    elif selection in LZBENCH_SELECTIONS:
        if meta["version"] != "unique-v1":
            raise ValueError(f"unsupported {meta['codec']} payload version: {meta['version']}")
        expected = meta["rows"] * len(meta["columns"]) * WIDTH[meta["dtype"]]
        if meta.get("native_format") == "L4C1" and selection == "35":
            result, timing, steps, blocks = lz4_continuation.Codec(project_root).decode(wire, expected)
            for step in lz4_continuation.stages([steps], "reverse"):
                step["measurement"] = "once_per_recovery"
                stages.append(step)
            codec_stage(timing, meta["native_payload_bytes"], len(result) - meta["dictionary_bytes"]).update(
                calls=blocks, blocks=blocks)
        elif meta.get("native_format") == "LBE1":
            model, payload = embedded_model()
            reverse = []
            result, _, timing, initialized, workers = lzbench_extended.Codec(project_root, selection).apply(
                payload, meta["byte_options"], model, False, tuple(meta["chunk_sizes"]), expected, stages=reverse)
            for step in lzbench.buffer_stages("reverse", [reverse]):
                step["measurement"] = "once_per_recovery"
                stages.append(step)
            context = adapter_stage("native_context_initialize", "reverse",
                                    [(initialized.wall_ns, initialized.cpu_ns, len(model), None,
                                      initialized.dictionary_allocated_bytes, initialized.dictionary_peak_bytes)],
                                    copied_bytes=initialized.dictionary_copied_bytes,
                                    in_place=False if initialized.dictionary_copied_bytes is not None else None)
            context["measurement"] = "once_per_recovery"
            stages.append(context)
            codec_stage(timing, len(payload), len(result)).update(worker_sample=workers)
        else:
            blocks = lzbench.Blocks(project_root, selection, meta["level"])
            reverse = []
            result, timing = blocks.decode(wire, tuple(meta["chunk_sizes"]), expected, stages=reverse)
            for step in lzbench.buffer_stages("reverse", [reverse]):
                step["measurement"] = "once_per_recovery"
                stages.append(step)
            count = (expected + lzbench.MAX_BLOCK - 1) // lzbench.MAX_BLOCK
            stage = codec_stage(timing, len(wire), len(result))
            stage.update(calls=count, blocks=count)
            stage["samples"][0]["calls"] = count
    else:
        raise ValueError(f"unsupported codec in frame: {meta['codec']}")
    recovered_rows = meta.get("recovered_rows", meta["rows"])
    recovered_row_bytes = 8 * len(meta["columns"]) if selection == "80" else 8
    if "recovered_rows" in meta and len(result) != recovered_rows * recovered_row_bytes:
        raise ValueError("recovery length differs from the saved metadata")
    recovered = {"bytes": len(result), "rows": recovered_rows, "dtype": meta["dtype"], **recovery_options}
    if selection in BYTE_SELECTIONS:
        if "input_representation" in meta:
            recovered["input_representation"] = meta["input_representation"]
        if meta.get("byte_serialization") == "row-major":
            recovered["byte_value_schema"] = _byte_value_schema(meta["dtype"], meta["columns"])
    recovered["performance"] = {"stages": stages} if stages else {}
    return result, time_axis, start_time, coordinate_axis, recovered


def _write_recovery(output, result, time_axis, start_time, coordinate_axis, recovered, started):
    restored = time.perf_counter_ns()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(result)
    recovered["output"] = str(output.resolve())
    if time_axis is not None:
        axis_path = output.with_name(output.name + ".time.bin")
        axis_path.write_bytes(time_axis)
        recovered["time_axis_output"] = str(axis_path.resolve())
        recovered["time_axis_bytes"] = len(time_axis)
    if coordinate_axis is not None:
        axis_path = output.with_name(output.name + ".x.bin")
        axis_path.write_bytes(coordinate_axis)
        recovered.update(coordinate_axis_output=str(axis_path.resolve()), coordinate_axis_bytes=len(coordinate_axis),
                         coordinate_axis_dtype="float64")
    if start_time is not None:
        axis_path = output.with_name(output.name + ".start-time.bin")
        axis_path.write_bytes(start_time)
        recovered["start_time_output"] = str(axis_path.resolve())
        recovered["start_time_bytes"] = len(start_time)
    recovered["performance"].update(input_to_restored_ns=restored - started,
                                    input_to_written_ns=time.perf_counter_ns() - started)
    return recovered
