"""Resolve physical files in the four canonical publication roots."""

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path

from .typed_input import WIDTH


PUBLISH_ROOTS = {
    "datasets_final", "datasets_final_with_timestamp", "datasets_final_scientific", "datasets_final_missing",
}


class UnpublishedDataset(ValueError):
    pass


@dataclass(frozen=True)
class PublishedDataset:
    publish_root: Path
    manifest_path: Path
    dataset_path: Path
    relpath: str
    dataset_id: str
    parent_dataset_id: str | None
    observation_id: str
    split_group: str
    representation: str
    view: str
    variant: str | None
    layout: str
    dtype: str
    source_dtype: str
    numeric_origin: str
    columns: tuple[str, ...]
    time: dict | None
    missing_rule: dict
    mask_path: Path | None
    field_shape: tuple[int, ...] | None
    axis_order: tuple[str, ...] | None
    effective_bitwidth: int | None
    bits_per_value: int | None
    format: str
    entry: dict

    def source(self):
        spec = dict(path=str(self.dataset_path), format=self.format, dtype=self.dtype,
                    columns=list(self.columns), missing=self.missing_rule)
        if self.time is not None:
            spec["time"] = self.time
        if self.format == "csv":
            spec.update(header=True, delimiter=",", decimal=".")
        return spec


@lru_cache(maxsize=8)
def _index(manifest, modified, size):
    entries = json.loads(manifest.read_text(encoding="utf-8"))["datasets"]
    return {entry[key]: (entry, key == "csv_path") for entry in entries
            for key in ("path", "csv_path") if entry.get(key)}


def _manifest_index(manifest):
    stat = manifest.stat()
    return _index(manifest, stat.st_mtime_ns, stat.st_size)


def resolve_published(path, *, manifest=None):
    """Match an exact manifest path or CSV mirror path; metadata comes from that entry."""
    path = Path(path).resolve()
    if manifest is None:
        manifest = next((root / "canonical_manifest.json" for root in path.parents
                         if root.name in PUBLISH_ROOTS and (root / "canonical_manifest.json").is_file()), None)
        if manifest is None:
            raise UnpublishedDataset(f"no canonical publish root for {path}")
    manifest = Path(manifest).resolve()
    root = manifest.parent
    if not path.is_relative_to(root):
        raise UnpublishedDataset(f"dataset {path} is outside publish root {root}")
    relpath = path.relative_to(root).as_posix()
    match = _manifest_index(manifest).get(relpath)
    if match is None:
        raise UnpublishedDataset(f"dataset {relpath} is not listed in {manifest}")
    entry, mirror = match
    layout = entry["layout"]
    time = (entry.get("time") or {"column": "timestamp", "unit": entry["time_unit"]}
            if layout == "structured_tv" else None)
    mask = entry.get("mask_path")
    dtype = entry["dtype"]
    raw_shape = entry.get("field_shape") or (entry.get("shape") if layout == "3d_temporal_tensor" else None)
    return PublishedDataset(
        publish_root=root, manifest_path=manifest, dataset_path=path, relpath=relpath,
        dataset_id=entry["dataset_id"], parent_dataset_id=entry.get("parent_dataset_id"),
        observation_id=entry["observation_id"], split_group=entry["split_group"],
        representation=entry["representation"], view=entry["view"], variant=entry.get("variant"),
        layout=layout, dtype=dtype, source_dtype=entry["source_dtype"], numeric_origin=entry["numeric_origin"],
        columns=tuple(entry["columns"]), time=time, missing_rule=entry["missing_rule"],
        mask_path=(root.parent / "datasets_final_missing" / mask).resolve() if mask else None,
        field_shape=tuple(raw_shape) if raw_shape else None,
        axis_order=tuple(entry["axis_order"]) if entry.get("axis_order") else None,
        effective_bitwidth=entry.get("effective_bitwidth"),
        bits_per_value=entry.get("bits_per_value", 8 * WIDTH[dtype] if dtype in WIDTH else None),
        format="csv" if mirror else entry["format"], entry=entry,
    )


def published_datasets(manifest, *, view=None, size_tier=None):
    """Yield physical canonical data entries, excluding mirrors and reference-only rows."""
    manifest = Path(manifest).resolve()
    for relpath, (entry, mirror) in _manifest_index(manifest).items():
        if not mirror and (view is None or view == entry["view"]) and (
                size_tier is None or size_tier == entry["size_tier"]):
            yield resolve_published(manifest.parent / relpath, manifest=manifest)
