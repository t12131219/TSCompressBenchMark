import json
import os
from pathlib import Path
from random import Random

import pytest

from analysis.instrumentation.native_counters import (
    is_instrumented_build,
    query_native_instrument,
    run_instrumented_case,
)
from tscb.runner.execute import load_config


ROOT = Path(__file__).resolve().parents[2]
OFF = ROOT / "build"
ON = ROOT / "build-instrument"


@pytest.fixture(scope="module")
def builds():
    assert (OFF / "CMakeCache.txt").is_file(), "Build with JOBS=4 ./scripts/build.sh"
    assert not is_instrumented_build(OFF)
    assert is_instrumented_build(ON), (
        'Build with BUILD_DIR="$PWD/build-instrument" JOBS=4 ./scripts/build.sh -DTSCB_INSTRUMENT=ON'
    )
    return OFF, ON


@pytest.mark.parametrize(("example", "activity", "fields"), [
    ("elf-f32", "leading_zeros_sum", "total_values trailing_zeros_sum xor_zero_count erased_bits_sum"),
    ("serf-xor-f32", "block_count", "total_values xor_zero_count"),
    ("chimp-f32", "leading_zeros_sum", "total_values trailing_zeros_sum xor_zero_count"),
    ("sprintz-delta-u16", "block_count", "total_values zero_residual_count"),
    ("sprintz-fire-u16", "block_count", "total_values zero_residual_count"),
    ("alp-f64", "coded_vectors", "alp_groups rd_groups exceptions_sum raw_fallback_vectors"),
    ("zfp-reversible-f64", "encoded_bytes", "total_values mode_code"),
    ("dft-f64", "retained_coefficients", "total_values discarded_coefficients"),
    ("lz4-f64", "block_count", "input_bytes output_bytes"),
    ("fse-f64", "block_count", "input_bytes output_bytes uncompressed_blocks"),
    ("abba-f64", "symbol_count", "total_values alphabet_size"),
    ("cameo-f64", "retained_points", "total_values raw_fallback_count"),
    ("selection-63", "segment_count", "total_values"),
    ("mix-piece-f64", "segment_count", "total_values"),
])
def test_native_counters_and_frame(builds, tmp_path, example, activity, fields):
    off, on = builds
    config, _ = load_config(ROOT / "examples" / f"{example}.json")
    paths = tmp_path / "off", tmp_path / "on"
    assert run_instrumented_case(config, paths[0], build_dir=off)["counters"] is None
    result = run_instrumented_case(config, paths[1], build_dir=on)
    counters = result["counters"]
    assert counters is not None
    assert {activity, *fields.split()} <= counters.keys()
    assert all(type(value) is int and value >= 0 for value in counters.values())
    assert counters[activity] > 0
    assert result["records"] == json.loads((paths[1] / "records.json").read_text())
    assert (paths[0] / "frame.bin").read_bytes() == (paths[1] / "frame.bin").read_bytes()


def test_getter_is_absent_in_default_build(builds):
    off, on = builds
    lib = Path("native/codecs/xor/elf-selfstar-native/libtscb_elf.so")
    assert query_native_instrument(off / lib) is None
    assert query_native_instrument(on / lib) is not None


def test_native_byte_block_counts(builds, tmp_path, monkeypatch):
    _, on = builds
    source = tmp_path / "input.bin"
    raw = Random(42).randbytes(65537)
    source.write_bytes(raw)
    monkeypatch.setenv("BUILD_DIR", str(OFF))
    for selection in (28, 35):
        config = {"selection": selection, "repetitions": 2,
                  "input": {"source": {"format": "bytes", "path": str(source)}}}
        result = run_instrumented_case(config, tmp_path / str(selection), build_dir=on)
        counters = result["counters"]
        assert counters["input_bytes"] == len(raw)
        assert counters["output_bytes"] == result["records"]["payload_bytes"]
        if selection == 28:
            assert counters["block_count"] == counters["uncompressed_blocks"] == 3
        else:
            assert counters["block_count"] == 2
    assert os.environ["BUILD_DIR"] == str(OFF)
