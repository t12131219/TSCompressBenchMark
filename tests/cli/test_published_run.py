import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from tscb.runner import zfp
from tests.inputs.published_pool import published_pool

ROOT = Path(__file__).resolve().parents[2]


def command(*args, code=0):
    process = subprocess.run([sys.executable, "-m", "tscb", *map(str, args)], cwd=ROOT,
                             capture_output=True, text=True, timeout=30)
    assert process.returncode == code, process.stderr
    return json.loads(process.stdout) if code == 0 else process.stderr


def run_dataset(tmp_path, dataset, selection, *, code=0, explicit_manifest=False, **options):
    config = tmp_path / "config.json"
    config.write_text(json.dumps(dict(selection=selection, repetitions=1, **options)))
    output = tmp_path / "run"
    args = ["--manifest", dataset.manifest_path] if explicit_manifest else []
    return command("run", "--config", config, "--dataset", dataset.dataset_path, "--output", output, *args, code=code), output


def test_cli_value_and_timestamped_pair(published_pool, tmp_path):
    v = next(d for d in published_pool["v"] if d.columns == ("P", "Q") and d.view == "natural_continuous")
    tv = next(d for d in published_pool["tv"] if d.dataset_id == v.dataset_id)
    restored = []
    for dataset in (v, tv):
        directory = tmp_path / dataset.representation
        directory.mkdir()
        record, output = run_dataset(directory, dataset, 8, explicit_manifest=dataset is tv)
        target = directory / "out.bin"
        recovered = command("recover", "--run", output, "--output", target)
        restored.append(target.read_bytes())
        assert record["time_axis_bytes"] == (8 * len(np.load(tv.dataset_path)) if dataset is tv else 0)
        if dataset is tv:
            assert Path(recovered["time_axis_output"]).read_bytes() == np.load(tv.dataset_path)["timestamp"].tobytes()
    assert restored[0] == restored[1] == np.load(v.dataset_path).tobytes()


@pytest.mark.parametrize("rank", [2, 3, 4])
def test_zfp_published_field_dimensions(published_pool, tmp_path, rank):
    dataset = next(d for d in published_pool["spatial"] if len(d.field_shape) == rank)
    result, output = run_dataset(tmp_path, dataset, 31)
    expected = list(reversed(dataset.field_shape))
    if rank > 2:
        assert result["codec_options"]["field_shape"] == expected
    decoded = zfp.Zfp(ROOT).decode((output / "frame.bin").read_bytes())
    if rank > 2:
        assert list(decoded.options["field_shape"]) == expected
    else:
        assert [decoded.options["columns"], decoded.options["rows"]] == expected
    target = tmp_path / "restored.bin"
    command("recover", "--run", output, "--output", target)
    assert target.read_bytes() == np.load(dataset.dataset_path).tobytes()


def test_cli_conflicts_and_source_rejections(published_pool, tmp_path):
    value = next(d for d in published_pool["v"] if d.dtype == "uint64")
    volume = next(d for d in published_pool["spatial"] if len(d.field_shape) == 3)
    tensor = next(d for d in published_pool["v"] if d.layout == "3d_temporal_tensor")
    missing = next(d for d in published_pool["missing_suite"] if d.variant == "raw_missing" and d.entry["has_missing"])
    for dataset, selection, options, code, message in (
        (value, 1, {"input": {"source": {"path": "other.npy"}}}, 1, "conflicts with input.source"),
        (value, 1, {"input": {"fixture": {}}}, 1, "conflicts with input.fixture"),
        (value, 1, {}, 3, "float"),
        (volume, 1, {}, 3, "3D scientific fields"),
        (volume, 31, {"input": {"max_rows": 4}}, 3, "require the complete input"),
        (missing, 31, {"input": {"missing_policy": "reject"}}, 3, "rejects missing data"),
        (missing, 31, {}, 3, "input contains missing values"),
    ):
        error, output = run_dataset(tmp_path, dataset, selection, code=code, **options)
        assert message in error
        assert not output.exists()
    tensor_dir = tmp_path / "tensor-supported"
    tensor_dir.mkdir()
    result, _ = run_dataset(tensor_dir, tensor, 31, code=0)
    assert result["codec_options"]["field_shape"] == [2, 3, 4]


def test_cli_widened_integer_metrics(published_pool, tmp_path):
    dataset = next(d for d in published_pool["v"] if d.variant == "int_widened")
    result, output = run_dataset(tmp_path, dataset, 11)
    assert result["effective_bitwidth"] == dataset.effective_bitwidth < dataset.bits_per_value
    assert result["bits_per_value"] == 8 * result["payload_bytes"] / np.load(dataset.dataset_path).size
    assert result["effective_CR"] == pytest.approx(dataset.effective_bitwidth / result["bits_per_value"])
    assert json.loads((output / "records.json").read_text()) == result



def test_corrupt_published_file_is_read_error(published_pool, tmp_path):
    value = next(d for d in published_pool["v"] if d.layout == "1d_values")
    root = tmp_path / value.publish_root.name
    broken = root / value.relpath
    broken.parent.mkdir(parents=True)
    broken.write_bytes(value.dataset_path.read_bytes()[:-1])
    (root / value.manifest_path.name).write_bytes(value.manifest_path.read_bytes())
    config = tmp_path / "config.json"
    config.write_text('{"selection": 11}')
    error = command("run", "--config", config, "--dataset", broken, "--output", tmp_path / "run", code=1)
    assert "read-error: truncated or trailing NPY payload" in error
