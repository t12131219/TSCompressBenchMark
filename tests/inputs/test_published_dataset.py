import shutil

import numpy as np
import pytest

from tscb.inputs.published_dataset import UnpublishedDataset, resolve_published
from tscb.inputs.typed_input import load
from tests.inputs.published_pool import published_pool


def test_four_roots_and_exact_paths(published_pool):
    for kind, datasets in published_pool.items():
        assert datasets, kind
        for dataset in datasets:
            assert resolve_published(dataset.dataset_path) == dataset
            assert resolve_published(dataset.dataset_path, manifest=dataset.manifest_path) == dataset
            assert dataset.columns == tuple(dataset.entry["columns"])
    value = next(d for d in published_pool["v"] if d.entry.get("csv_path") and d.dtype == "uint64")
    timestamped = next(d for d in published_pool["tv"] if d.dataset_id == value.dataset_id)
    assert timestamped.relpath == value.relpath and timestamped.columns == value.columns
    assert timestamped.time == {"column": "timestamp", "unit": "unix_ms"}
    assert value.time is None and timestamped.representation == "tv"
    mirror = resolve_published(value.publish_root / value.entry["csv_path"])
    assert mirror.format == "csv" and mirror.dataset_id == value.dataset_id and mirror.relpath == value.entry["csv_path"]
    sources = [load(dict(input_mode="typed", source=d.source()), need_masks=True, apply_operations=False) for d in (value, timestamped, mirror)]
    assert sources[0].values == sources[1].values == sources[2].values
    assert sources[0].missing["mask"] == sources[1].missing["mask"] == sources[2].missing["mask"]
    wrong = value.publish_root / value.dataset_path.name
    shutil.copyfile(value.dataset_path, wrong)
    try:
        with pytest.raises(UnpublishedDataset, match="not listed"):
            resolve_published(wrong)
        with pytest.raises(UnpublishedDataset, match="outside publish root"):
            resolve_published(value.dataset_path, manifest=timestamped.manifest_path)
    finally:
        wrong.unlink()


def test_field_tensor_missing_and_precision_metadata(published_pool):
    spatial = published_pool["spatial"]
    assert {len(d.field_shape) for d in spatial} == {2, 3, 4}
    assert all(d.layout == "scientific_field" and d.time is None for d in spatial)
    tensor = next(d for d in published_pool["v"] if d.layout == "3d_temporal_tensor")
    assert tensor.axis_order == ("time", "sensor", "feature")
    assert np.load(tensor.dataset_path).shape == (4, 3, 2)
    for d in published_pool["v"]:
        if d.parent_dataset_id == tensor.dataset_id:
            assert d.split_group == tensor.split_group
    imputed = next(d for d in published_pool["missing_suite"] if d.variant == "impute_zero" and len(d.columns) == 2
                   and d.view == "real")
    assert imputed.missing_rule == {"kind": "none"}
    assert imputed.mask_path == imputed.publish_root / imputed.entry["mask_path"]
    assert np.load(imputed.mask_path).mean() == imputed.entry["input_missing_rate"]
    derived = next(d for d in published_pool["v"] if d.view == "precision_control")
    assert derived.parent_dataset_id and derived.effective_bitwidth == derived.entry["effective_bitwidth"]
    assert derived.bits_per_value == np.dtype(derived.dtype).itemsize * 8
