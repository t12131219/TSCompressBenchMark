"""Sampling and provenance metadata for the repository datasets."""

from functools import lru_cache
import json
from pathlib import Path
import re

from tscb.inputs.published_dataset import UnpublishedDataset, resolve_published

from .catalog import PASSTHROUGH_COLUMNS


_FORECAST = {
    "electricity.csv": (3600, "electricity_consumption", "energy"),
    **{f"ETT{interval}{site}.csv": (seconds, "transformer_load", "energy")
       for interval, seconds in (("h", 3600), ("m", 900)) for site in (1, 2)},
    "exchange_rate.csv": (86400, "exchange_rate", "finance"),
    **{f"LD{year}.txt": (900, "electricity_consumption", "energy") for year in range(2011, 2015)},
    "national_illness.csv": (604800, "influenza_surveillance", "health"),
    "traffic.csv": (3600, "road_occupancy", "transportation"),
    "weather.csv": (600, "meteorological_measurement", "environment_earth"),
}
_WEATHER = {
    **dict.fromkeys(("T", "Tpot", "Tdew", "Tlog"), "temperature"),
    **dict.fromkeys(("p", "VPmax", "VPact", "VPdef"), "pressure"),
    **dict.fromkeys(("rh", "sh"), "humidity"),
    "wv": "wind_speed", "max. wv": "wind_speed", "wd": "wind_direction",
    "rain": "precipitation", "raining": "precipitation_duration",
    "SWDR": "solar_irradiance", "PAR": "photon_flux", "max. PAR": "photon_flux",
    "H2OC": "water_vapor_concentration", "rho": "air_density", "CO2": "co2_concentration",
}
_FIXTURES = {"codec-input-fixtures-v2", "codec-input-fixtures-v2-with-timestamp"}
_FIXTURE_NAME = re.compile(r"(float|u?int)(\d+)-\d+var-(clean|missing)-\d+mb(?:-part\d+)?\.(csv|txt|npy)")


@lru_cache(maxsize=16)
def _fixture_manifest(path):
    if not path.is_file():
        return {}, {}
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("schema", "").removeprefix("tscb-") not in _FIXTURES:
        return {}, {}
    return {item["file"]: item for item in manifest["files"]}, manifest.get("timestamp_policy", {})


def _fixture_info(path):
    files, policy = _fixture_manifest(path.with_name("manifest.json"))
    return files.get(path.name, {}), policy


def publication_metadata(dataset):
    entry = dataset.entry
    return {
        **{key: entry.get(key) for key in (
            "shape", "domain", "subdomain", "downstream_task", "temporal_nature", "source_dir", "entity_id", "temporal_class", "size_tier", "spatial_view",
            "slice_axis", "slice_index", "sensor_index", "flatten_order", "time_semantics", "time_unit",
            "sampling_rate_hz", "has_time_axis", "source_has_timestamp", "gap_count", "method", "missing_kind",
            "input_slots", "input_missing_count", "input_missing_rate", "missing_count", "missing_rate",
            "zero_run_regime", "coupling_regime", *PASSTHROUGH_COLUMNS,
        )},
        **{key: getattr(dataset, key) for key in (
            "dataset_id", "parent_dataset_id", "observation_id", "split_group", "relpath", "representation",
            "view", "variant", "format", "layout", "dtype", "source_dtype", "numeric_origin", "columns",
            "field_shape", "axis_order", "effective_bitwidth", "bits_per_value", "missing_rule",
        )},
        "publish_root": dataset.publish_root.name,
        "mask_path": str(dataset.mask_path) if dataset.mask_path is not None else None,
        "manifest_beta_mean": entry.get("beta_mean"),
        "manifest_pc1_var_ratio": entry.get("pc1_var_ratio"),
    }


def _canonical_info(path):
    try:
        return resolve_published(path).entry
    except UnpublishedDataset:
        return {}


def series_metadata(entry):
    result = {key: entry.get(key) for key in ("domain", "subdomain", "downstream_task", "temporal_nature", "dtype", "numeric_origin",
              "zero_run_regime", "coupling_regime", "size_tier", *PASSTHROUGH_COLUMNS)}
    result.update(physical_type=entry.get("physical_type", entry.get("physical_quantity")),
                  sampling_rate=entry.get("sampling_rate_hz"),
                  is_uniform_time=entry.get("is_uniform_time", entry.get("time_semantics") in
                                            {"regular_exact", "implicit_uniform_index"}),
                  has_missing=entry.get("has_missing"),
                  value_source="real")
    return result


def get_dataset_metadata(dataset_name: str, column: str = "", *, skip_rows=0) -> dict:
    """Return known metadata for a dataset basename or path; nominal rates are in Hz.

    For fixtures without timestamps the sample index is uniform, with no
    physical sampling rate. Unknown datasets return an empty dictionary.
    """
    path = Path(dataset_name)
    entry = _canonical_info(path)
    if entry:
        return series_metadata(entry)
    if path.name in _FORECAST:
        seconds, physical_type, domain = _FORECAST[path.name]
        if path.name.startswith("ETT") and column == "OT":
            physical_type = "oil_temperature"
        elif path.name == "weather.csv":
            physical_type = _WEATHER.get(column.split(" (")[0], physical_type)
        elif path.name == "national_illness.csv" and column:
            physical_type = "influenza_like_illness_rate" if column.startswith("%") else "count"
        return {"sampling_rate": 1 / seconds, "physical_type": physical_type,
                "value_source": "real", "domain": domain, "is_uniform_time": path.name != "weather.csv"}

    entry, policy = _fixture_info(path)
    match = _FIXTURE_NAME.fullmatch(path.name)
    if not entry and not match:
        return {}
    dtype = entry["value_dtype"] if entry else match[1] + match[2]
    missing = entry["has_missing"] if entry else match[3] == "missing"
    if column and column in entry.get("missing_cells_by_column", {}):
        missing = entry["missing_cells_by_column"][column] > 0
    step_ms = policy.get("step_ms")
    if step_ms is None and "codec-input-fixtures-v2-with-timestamp" in path.parts:
        step_ms = 1000
    return {"value_source": "synthetic", "dtype": dtype, "has_missing": missing,
            "is_uniform_time": True, "sampling_rate": 1000 / step_ms if step_ms else None}
