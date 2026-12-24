"""Stage 4 acceptance tests against one merged, four-root canonical publication."""

from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import shutil
import struct
import sys

import numpy as np
import pandas as pd
import pytest

from analysis import pipeline
from analysis.etl import binary_sources
from analysis.etl.build_canonical_pool import COUNT_FIELDS, build
from analysis.etl.merge_raw import merge_raw_versions
from analysis.etl.pool import ROOTS
from analysis.experiments import run_corpus
from analysis.modeling import train_cr_predictor
from tscb.inputs import typed_input
from tscb.inputs.published_dataset import published_datasets, resolve_published
from tscb.runner import zfp
from tests.analysis.test_etl_and_manifest import _TSF
from tests.analysis.test_published_features import cli_tables
from tests.cli.test_published_run import command, run_dataset
from tests.inputs.published_pool import published_pool


def _write(root, relative, data):
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data.encode() if isinstance(data, str) else data)
    return target


def _snapshot(*roots):
    return {path: path.read_bytes() for root in roots for path in root.rglob('*') if path.is_file()}


@pytest.fixture(scope="module")
def stage4_pool(published_pool, tmp_path_factory):
    root = tmp_path_factory.mktemp("stage4")
    template_raw = published_pool["v"][0].publish_root.parent.parent / "raw"
    old, new, merged, reports, out = (root / name for name in ("old", "new", "merged", "reports", "out"))
    shutil.copytree(template_raw, old)
    shutil.copytree(template_raw / "SDR-CESM-ATM", new / "SDR-CESM-ATM")
    shutil.copytree(template_raw / "LW-precipitation", new / "LW-precipitation")
    _write(old, "LW-precipitation/weather.csv", "snow_depth,sunshine\n" + "".join(
        f"{'?' if i in (0, 15, 42) else str(1.25 + i % 19)},{0.125 + i % 7}\n" for i in range(2600)))
    _write(old, "TFB-Monash/m4_monthly.tsf", _TSF)
    _write(new, "City-temp/city.txt", "Chicago,2024-01-01,15.2\nChicago,2024-01-02,-99\nChicago,2024-01-03,17.3\n")
    _write(new, "City-temp/clean.txt", "Boston,2024-01-01,1.2\nBoston,2024-01-02,2.3\nBoston,2024-01-03,3.4\n")
    _write(new, "Dodgers-loop/loop.csv", "timestamp,count\n2024-01-01T00:00:00,-99\n"
           "2024-01-01T00:05:00,-1\n2024-01-01T00:10:00,8\n")
    _write(new, "PhysioNet-BIDMC/bidmc01.hea", "bidmc01 1 125 4\nbidmc01.dat 16 2(0)/mV 16 0 0 0 ECG\n")
    _write(new, "PhysioNet-BIDMC/bidmc01.dat", struct.pack("<4h", -32767, -32768, -32768, 0))
    _write(new, "SDR-HACC/long.f32", (np.arange(1_000_000, dtype="<f4") / 16).tobytes())
    _write(new, "PAMAP2/subject101.dat", "\n".join(
        " ".join([str(i / 100), "1", str(65 + i) if i in (1, 3) else "NaN", *([str(i + 1)] * 51)])
        for i in range(5)))
    for source in ("Air-sensor", "Appliances-energy", "UCI-gas", "Metro-Traffic", "ATimeSeries-Alibaba"):
        _write(new, f"{source}/clean.csv", "timestamp,x,y\n" + "".join(
            f"{1700000000 + 60*i},{i + 1.25},{i % 6 + 0.125}\n" for i in range(12)))
    inputs = _snapshot(old, new)
    versions = [("old", old), ("new", new)]
    with pytest.raises(ValueError, match="1 unresolved raw merge"):
        merge_raw_versions(versions, merged, reports)
    assert not merged.exists() and not out.exists()
    merge_raw_versions(versions, merged, reports, resolutions={"LW-precipitation/weather.csv": "old"})
    with pytest.MonkeyPatch.context() as patch:
        for source, shape, dtype in (("SDR-CESM-ATM", (3, 5), "<f4"), ("SDR-Miranda", (3, 2, 5), "<f8"),
                                     ("SDR-QMCPack", (2, 3, 4, 5), "<f4")):
            patch.setitem(binary_sources._SDR, source, (shape, dtype))
        build(merged, out, workers=1, only=sorted(path.name for path in merged.iterdir()), raw_merge_dir=reports)
    assert _snapshot(old, new) == inputs
    return out, {key: tuple(published_datasets(out / name / "canonical_manifest.json")) for key, name in ROOTS.items()}


def _csv(path):
    with path.open(newline="", encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def _prepared(dataset, **options):
    return typed_input.load(dict(input_mode="typed", source=dataset.source(), retain_missing_mask=True, **options), need_masks=True)


def _batch(output, inputs, selections=("35",), *options):
    return run_corpus.main([*map(str, inputs), "--output-dir", str(output), "--selections", *selections,
                            "--repetitions", "1", *options])


def test_merge_publication_trace_and_reconciliation(stage4_pool):
    out, pool = stage4_pool
    assert all(pool.values())
    long, = [d for d in pool["v"] if d.entry["source_dir"] == "SDR-HACC" and d.view == "natural_continuous"]
    assert long.entry["size_tier"] == "S4_ultralong"
    assert long.entry["slice_offset"] == 0 and np.load(long.dataset_path).shape == (1_000_000,)
    assert any(d.columns == ("sunshine",) and d.view == "natural_continuous" for d in pool["v"])
    assert any(d.columns == ("snow_depth", "sunshine") and d.variant == "raw_missing" and d.view == "real"
               for d in pool["missing_suite"])
    audit = out / "publication_records"
    merge = {row["merged_rel_path"]: row for row in _csv(audit / "raw_merge.csv")}
    assert merge["LW-precipitation/weather.csv"]["chosen_version"] == "old"
    assert merge["SDR-CESM-ATM/field.bin"]["status"] == "identical_content"
    trace = {(r["output_root"], r["output_relpath"]): r for r in map(json.loads, (audit / "transformation_trace.jsonl").read_text().splitlines())}
    for dataset in (d for entries in pool.values() for d in entries):
        for relative in filter(None, (dataset.relpath, dataset.entry.get("csv_path") if dataset.representation == "v" else None)):
            record = trace[dataset.publish_root.name, relative]
            assert record["dataset_id"] == dataset.dataset_id and record["steps"]
            assert record["sha256"] == sha256((dataset.publish_root / relative).read_bytes()).hexdigest()
            assert all(merge[path]["chosen_version"] for path in record["raw_merged_paths"])
    files = [row for row in _csv(audit / "reconciliation_report.csv") if row["source_file"]]
    assert {row["source_file"] for row in files} == set(merge)
    for row in files:
        if row["raw_records_read"]:
            assert int(row["raw_records_read"]) == sum(int(row[field] or 0) for field in COUNT_FIELDS)


def test_direct_reads_v_tv_and_complete_csv_round_trips(stage4_pool, tmp_path):
    _, pool = stage4_pool
    monash = [d for d in pool["v"] if d.entry["source_dir"] == "TFB-Monash" and d.view == "natural_continuous"]
    assert len({d.dataset_path for d in monash}) == len(monash) >= 2
    for index, dataset in enumerate(monash):
        folder = tmp_path / f"monash-{index}"
        folder.mkdir()
        resolved = resolve_published(dataset.dataset_path)
        assert resolved.dataset_id == dataset.dataset_id
        _, run = run_dataset(folder, resolved, 35)
        target = folder / "restored.bin"
        command("recover", "--run", run, "--output", target)
        assert target.read_bytes() == np.load(dataset.dataset_path).tobytes()
    by_id = {d.dataset_id: d for d in pool["v"]}
    paired = next(d for d in pool["tv"] if d.columns == ("P", "Q"))
    missing_tv = next(d for d in pool["missing_suite"] if d.representation == "tv" and d.variant == "raw_missing")
    missing_v = next(d for d in pool["missing_suite"] if d.dataset_id == missing_tv.dataset_id and d.representation == "v")
    for v, tv in ((by_id[paired.dataset_id], paired), (missing_v, missing_tv)):
        assert v.relpath == tv.relpath or (v.view in {"real", "synthetic"} and v.dataset_id == tv.dataset_id)
        first, second = _prepared(v), _prepared(tv)
        assert first.values == second.values and first.columns == second.columns
        assert first.missing["mask"] == second.missing["mask"]
        if tv is paired:
            for d in (v, tv):
                folder = tmp_path / d.representation
                folder.mkdir()
                _, run = run_dataset(folder, d, 8)
                target = folder / "restored.bin"
                result = command("recover", "--run", run, "--output", target)
                assert target.read_bytes() == first.values
                if d is tv:
                    assert Path(result["time_axis_output"]).read_bytes() == second.time_axis
    heart, = [d for d in pool["v"] if d.entry["source_dir"] == "PAMAP2" and d.columns == ("heart_rate",)
              and d.view == "natural_continuous"]
    assert _prepared(heart).values == np.array([66., 68.], dtype="<f8").tobytes()
    mirrors = [d for d in pool["v"] if d.entry.get("csv_path")]
    assert 16 <= len(mirrors) <= 24 and any(d.dtype == "uint64" for d in mirrors)
    for dataset in mirrors:
        mirror = resolve_published(dataset.publish_root / dataset.entry["csv_path"])
        assert mirror.dataset_id == dataset.dataset_id and mirror.format == "csv"
        binary, text = _prepared(dataset), _prepared(mirror)
        assert (text.values, text.dtypes, text.columns, text.shape, text.missing["mask"]) == (
            binary.values, binary.dtypes, binary.columns, binary.shape, binary.missing["mask"])


def test_spatial_routing_and_native_zfp_axis_order(stage4_pool, tmp_path):
    _, pool = stage4_pool
    fields = pool["spatial"]
    tables = cli_tables(tmp_path / "features", "--manifest", fields[0].manifest_path)
    assert {row["dataset_id"] for row in tables["spatial"]} == {d.dataset_id for d in fields}
    assert all(not tables[name] for name in ("univariate", "multivariate", "temporal_tensor"))
    planar = [d for d in fields if len(d.field_shape) == 2]
    assert any(d.relpath.startswith("Spatial_Field/fields_2d/") for d in planar)
    plane = next(d for d in planar if d.entry.get("spatial_view") == "2d_slice")
    volume = next(d for d in fields if d.dataset_id == plane.parent_dataset_id)
    expected = np.load(volume.dataset_path).reshape(volume.field_shape)[plane.entry["slice_index"]]
    np.testing.assert_array_equal(np.load(plane.dataset_path), expected)
    batch = _batch(tmp_path / "batch", ["--manifest", fields[0].manifest_path], ("31",),
                   "--suite", "Standard-Full", "--error-bounds")
    assert set(batch.status) == {"ok"}, batch.get("error")
    assert set(batch.dataset_id) == {d.dataset_id for d in fields}
    assert all(batch.spatial_mean.notna()) and "acf1" not in batch
    for rank in (3, 4):
        d = next(d for d in fields if len(d.field_shape) == rank)
        field = np.load(d.dataset_path)
        assert field.ndim == 1 and field.size == np.prod(d.field_shape)
        assert d.relpath.startswith(f"Spatial_Field/volumes_{rank}d/")
        folder = tmp_path / str(rank)
        folder.mkdir()
        record, run = run_dataset(folder, d, 31)
        assert record["codec_options"]["field_shape"] == list(reversed(d.field_shape))
        decoded = zfp.Zfp(pipeline.ROOT).decode((run / "frame.bin").read_bytes())
        assert tuple(decoded.options["field_shape"]) == d.field_shape[::-1]
        command("recover", "--run", run, "--output", folder / "restored.bin")
        assert (folder / "restored.bin").read_bytes() == field.tobytes()
        unsupported = folder / "unsupported"
        unsupported.mkdir()
        _, incompatible = run_dataset(unsupported, d, 1, code=3)
        assert not incompatible.exists()


def test_missing_imputation_retention_and_hidden_truth(stage4_pool, tmp_path):
    out, pool = stage4_pool
    missing = pool["missing_suite"]
    real_raw = next(d for d in missing if d.view == "real" and d.variant == "raw_missing"
                    and d.columns == ("snow_depth", "sunshine"))
    assert {d.entry["source_dir"] for d in missing if d.view == "real" and d.variant == "raw_missing"} >= {
        "Dodgers-loop", "City-temp", "PhysioNet-BIDMC"}
    for source, sentinel in (("Dodgers-loop", -1), ("PhysioNet-BIDMC", 0)):
        assert any(str(sentinel) in {str(d.missing_rule.get(key)) for key in ("value", "value_decimal")}
                   for d in missing if d.entry["source_dir"] == source and d.view == "real" and d.variant == "raw_missing")
    city = next(d for d in missing if d.entry["source_dir"] == "City-temp" and d.view == "real"
                and d.variant == "raw_missing" and d.representation == "v")
    np.testing.assert_allclose(np.load(city.dataset_path).reshape(-1), [15.2, np.nan, 17.3])
    np.testing.assert_array_equal(np.load(city.mask_path).reshape(-1), [False, True, False])
    synthetic = [d for d in missing if d.view == "synthetic" and d.dtype == "float64" and d.representation == "v"
                 and d.variant == "raw_missing" and d.entry["seed"] == 0 and d.entry["target_missing_rate"] in (.1, .2)]
    assert {(d.entry["target_missing_rate"], d.entry["missing_pattern"]) for d in synthetic} == {
        (rate, pattern) for rate in (.1, .2) for pattern in ("random_point", "contiguous_block", "multi_burst")}
    control_entries = json.loads((out / ROOTS["missing_suite"] / "canonical_manifest.json").read_text())["datasets"]
    assert any(e.get("method") == "control" and e["target_missing_rate"] == 0 and not e["path"] for e in control_entries)
    assert any(e.get("status") == "not_applicable" and e.get("method") in {"linear", "forward_fill"}
               and e.get("parent_dataset_id") == real_raw.parent_dataset_id for e in control_entries)
    assert any(e.get("status") == "not_applicable" and e.get("method") == "zero" and "sentinel" in e["reason"]
               for e in control_entries)
    methods = set()
    for raw in [real_raw, *synthetic[:4]]:
        for d in missing:
            if d.mask_path != raw.mask_path or d.representation != raw.representation or "impute" not in d.entry:
                continue
            online = _prepared(raw, missing_policy="impute", impute=d.entry["impute"])
            assert online.values == _prepared(d).values
            methods.add(d.entry["method"])
    assert methods == {"linear", "forward_fill", "backward_fill", "zero", "median", "constant"}
    syn = next(d for d in synthetic if len(d.columns) == 2 and d.entry["channel_sync"] == "single_channel")
    variants = [d for d in missing if d.mask_path in {syn.mask_path, real_raw.mask_path}
                and d.variant in {"raw_missing", "impute_zero", "impute_median", "constant_diagnostic", "drop_missing"}]
    rows = _batch(tmp_path, ["--dataset", *(d.dataset_path for d in variants)], ("11",),
                  "--suite", "Missing-Suite", "--delivery-columns", "separate", "--workers", "2")
    assert set(rows.status) == {"ok"}, rows.get("error")
    lookup = {str(d.dataset_path): d for d in variants}
    truth_dataset = next(d for d in pool["v"] if d.dataset_id == syn.entry["truth_dataset_id"])
    for row in rows.itertuples():
        d = lookup[row.dataset_path]
        fed = _prepared(d)
        decoded = (Path(row.run_dir) / "recovered.bin").read_bytes()
        assert decoded == fed.values
        mask = np.load(d.mask_path)
        observed = ~mask
        kept = observed.all(axis=1) if d.variant == "drop_missing" else np.ones(len(mask), dtype=bool)
        assert row.RMSE_codec_input == row.RMSE_observed == 0
        assert row.observed_retention == pytest.approx(observed[kept].sum() / observed.sum())
        assert row.bits_per_original_slot == pytest.approx(8 * row.complete_delivery_bytes / mask.size)
        assert row.bits_per_observed_value == pytest.approx(8 * row.complete_delivery_bytes / observed.sum())
        assert fed.shape[0] == kept.sum()
        if d == next(v for v in variants if v.view == "real" and v.variant == "drop_missing"):
            assert row.recovered_rows > 2048
        if d.variant in {"drop_missing", "raw_missing"} or d.view == "real":
            assert pd.isna(row.RMSE_impute_hidden) and pd.isna(row.RMSE_recovered_hidden)
        else:
            values = np.frombuffer(fed.values, dtype=d.dtype).reshape(fed.shape)
            truth = np.load(truth_dataset.dataset_path).reshape(mask.shape)
            expected = np.sqrt(np.mean((values[mask] - truth[mask])**2))
            assert row.RMSE_impute_hidden == row.RMSE_recovered_hidden == pytest.approx(expected)
        if d.variant not in {"raw_missing", "drop_missing"}:
            assert row.missing_ratio == 0
    imputed = next(d for d in variants if d.view == "synthetic" and d.variant == "constant_diagnostic"
                   and d.representation == "v")
    lossy = _batch(tmp_path / "lossy", ["--dataset", imputed.dataset_path], ("31",),
                   "--error-bounds", "0.3", "--delivery-columns", "separate").iloc[0]
    assert lossy.status == "ok", lossy.get("error")
    codec = np.load(imputed.dataset_path)
    recovered = np.fromfile(Path(lossy.run_dir) / "recovered.bin", dtype=imputed.dtype).reshape(codec.shape)
    mask = np.load(imputed.mask_path)
    truth = np.load(truth_dataset.dataset_path).reshape(mask.shape)
    assert lossy.RMSE_codec_input == pytest.approx(np.sqrt(np.mean((codec - recovered)**2)))
    assert lossy.RMSE_observed == pytest.approx(np.sqrt(np.mean((truth[~mask] - recovered[~mask])**2)))
    assert lossy.RMSE_recovered_hidden == pytest.approx(np.sqrt(np.mean((truth[mask] - recovered[mask])**2)))


def test_batch_caches_exit_codes_precision_and_modeling(stage4_pool, tmp_path, monkeypatch):
    _, pool = stage4_pool
    short = next(d for d in pool["v"] if d.entry["source_dir"] == "TFB-Monash" and d.entry["row_count"] == 2
                 and d.view == "natural_continuous" and d.dtype != "uint64")
    widened = next(d for d in pool["v"] if d.variant == "int_widened")
    casts = [next(d for d in pool["v"] if d.variant == mode) for mode in ("float32", "float16")]
    bad = next(d for d in pool["v"] if d.view == "natural_continuous" and d.dtype == "uint64")
    copied_root = tmp_path / short.publish_root.name
    corrupt = copied_root / short.relpath
    _write(copied_root, short.relpath, short.dataset_path.read_bytes()[:-1])
    shutil.copy(short.manifest_path, copied_root)
    digest_calls, feature_calls = Counter(), Counter()
    digest = typed_input.file_digest
    extract = pipeline.extract_univariate_features

    def count_digest(path):
        digest_calls[path] += 1
        return digest(path)

    def count_features(values, **kwargs):
        feature_calls[values.tobytes()] += 1
        return extract(values, **kwargs)

    monkeypatch.setattr(typed_input, "file_digest", count_digest)
    monkeypatch.setattr(pipeline, "extract_univariate_features", count_features)
    # Count physical hashing inside the actual CLI subprocess as well as in prepare().
    log = tmp_path / "child-hashes.txt"
    real_run = pipeline.subprocess.run
    wrapper = """
import runpy, sys
from pathlib import Path
from tscb.inputs import typed_input
log = Path(sys.argv.pop(1))
original = typed_input.file_digest
def counted(path):
    with log.open('a') as stream:
        stream.write(str(path) + '\\n')
    return original(path)
typed_input.file_digest = counted
runpy.run_module('tscb', run_name='__main__', alter_sys=True)
"""

    def instrumented_run(argv, *args, **kwargs):
        if argv[0] == str(pipeline.ROOT / "bin/tscb"):
            argv = [sys.executable, "-c", wrapper, str(log), *argv[1:]]
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(pipeline.subprocess, "run", instrumented_run)
    selected = next(d for d in pool["v"] if d.entry["source_dir"] == "AMPds2" and d.columns == ("P",)
                    and d.view == "natural_continuous")
    # Use the manifest selector for the successful multi-codec window.
    rows = _batch(tmp_path / "clean", ["--manifest", selected.manifest_path], ("31", "35"),
                  "--view", "natural_continuous", "--size-tier", "S0_tiny", "--suite", "Modeling-Suite",
                  "--error-bounds", "0.01", "0.1", "--workers", "2")
    window = rows.loc[rows.dataset_id == selected.dataset_id]
    assert len(window) == 3 and set(window.status) == {"ok"}, window.get("error")
    assert window.feature_snapshot_hash.nunique() == 1
    assert feature_calls[np.load(selected.dataset_path).tobytes()] == 1
    assert digest_calls[selected.dataset_path] == 1 and not log.exists()
    other = _batch(tmp_path / "classify", ["--dataset", bad.dataset_path, corrupt, short.dataset_path], ("1", "35"))
    rejected = other[(other.dataset_path == str(bad.dataset_path)) & (other.selection == "1")].iloc[0]
    assert rejected.status == "skipped" and rejected.exit_code == 3
    broken = other[other.dataset_path == str(corrupt)]
    assert set(broken.status) == {"failed"} and set(broken.exit_code) == {1}
    tiny = other[(other.dataset_path == str(short.dataset_path)) & (other.selection == "35")].iloc[0]
    assert tiny.status == "ok" and pd.isna(tiny.acf_2)
    controls = _batch(tmp_path / "precision", ["--dataset", widened.dataset_path, *(d.dataset_path for d in casts)], ("35",),
                      "--suite", "Precision-Suite")
    assert set(controls.status) == {"ok"}, controls.get("error")
    for d in [widened, *casts]:
        row = controls.loc[controls.dataset_id == d.dataset_id].iloc[0]
        assert row.source_dtype == d.source_dtype and row.effective_bitwidth == d.effective_bitwidth
        assert row.cast_max_abs_err == d.entry["cast_max_abs_err"] and row.cast_max_rel_err == d.entry["cast_max_rel_err"]
        assert row.bits_per_value == pytest.approx(8 * row.payload_bytes / np.load(d.dataset_path).size)
        assert row.effective_CR == pytest.approx(d.effective_bitwidth / row.bits_per_value)
    assert widened.effective_bitwidth < widened.bits_per_value
    wrong_hash, = run_corpus.build_v_case_matrix([35], [short.dataset_path])
    wrong_hash["input"]["source"]["sha256"] = "0" * 64
    assert run_corpus.run_corpus([wrong_hash], tmp_path / "wrong-hash").iloc[0].status == "failed"
    derivatives = [d for family in (pool["tv"], pool["missing_suite"], pool["v"]) for d in family
                   if bad.dataset_id in {d.dataset_id, d.parent_dataset_id}]
    assert {d.representation for d in derivatives} == {"v", "tv"}
    assert {d.view for d in derivatives} >= {"natural_continuous", "synthetic"}
    assert {d.split_group for d in derivatives} == {bad.split_group}
    present = rows.loc[rows.status == "ok"].copy()
    groups = list(present.split_group.unique())
    assert len(groups) >= 4
    present["split"] = present.split_group.map({groups[-1]: "test", groups[-2]: "validation"}).fillna("train")
    present.loc[present.split != "train", "domain"] = "held-out-only"
    model = train_cr_predictor(present, ["mean"], n_estimators=3, cv_folds=100)
    encoder = model.model.named_steps["preprocess"].named_transformers_["categorical"]
    assert model.metrics["cv_folds"] == len(groups) - 2
    assert set(model.categorical_cols) == {"domain", "dtype", "numeric_origin", "selection", "family"}
    assert "held-out-only" not in encoder.categories_[0]
    train_only = train_cr_predictor(present[present.split == "train"], ["mean"], n_estimators=3, cv_folds=100)
    x = present[present.split == "train"][model.feature_cols + model.categorical_cols]
    np.testing.assert_allclose(model.model.predict(x), train_only.model.predict(x), rtol=1e-14)
    leak = present.iloc[[0]].assign(split="test" if present.iloc[0].split != "test" else "train")
    with pytest.raises(ValueError, match="split_group overlap"):
        train_cr_predictor(pd.concat([present, leak]), ["mean"])
    with pytest.raises(ValueError, match="at least two training split_group"):
        train_cr_predictor(present[(present.split != "train") | (present.split_group == groups[0])], ["mean"])
