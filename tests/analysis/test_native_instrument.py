import ctypes as C
import json
import os
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from analysis.experiments.run_corpus import build_v_case_matrix, run_corpus
from analysis.instrumentation.native_probe import _LIBRARIES, probe_native


ROOT = Path(__file__).resolve().parents[2]
OFF, ON = ROOT / "build", ROOT / "build-instrument"
VALUES = np.resize([1.25, 1.25, 1.5, 1.5], 2049)


@pytest.mark.parametrize("codec,selection,expected", [
    ("elf", "1", {"total_values": 2049, "xor_zero_count": 1024}),
    ("chimp", "6", {"total_values": 2049, "xor_zero_count": 1024}),
    ("alp", "9", {"total_values": 2049, "alp_vectors": 3, "alprd_vectors": 0,
                  "raw_fallback_vectors": 0, "exception_count": 0}),
    ("lz4", "35", {"total_calls": 1, "input_bytes": VALUES.nbytes, "raw_fallback_count": 0}),
    ("serf-xor", "12", {"total_values": 2049, "block_count": 3, "xor_zero_count": 1024}),
    ("zfp", "31", {"total_values": 2049, "blocks_encoded": 513, "mode": 0}),
])
def test_native_counters_and_identical_frames(codec, selection, expected, tmp_path, monkeypatch):
    project, library = _LIBRARIES[codec]
    for build, enabled in ((OFF, False), (ON, True)):
        lib = C.CDLL(str(build / "native" / "codecs" / project / f"libtscb_{library}.so"))
        assert hasattr(lib, "tscb_get_last_instrument") is enabled

    monkeypatch.setenv("BUILD_DIR", str(ON))
    counters = probe_native(codec, VALUES)
    assert {name: counters[name] for name in expected} == expected
    if codec in ("elf", "chimp"):
        assert counters["leading_zeros_sum"] > 0 and counters["trailing_zeros_sum"] > 0
    if codec == "elf":
        erased = probe_native(codec, np.full(10003, 1.23), build_dir=ON)
        assert erased["total_values"] == erased["erased_values"] == 10003
        assert erased["erased_bits_sum"] > erased["erased_values"]
    elif codec == "lz4":
        assert 0 < counters["output_bytes"] < VALUES.nbytes
        raw = bytes(65537)
        assert probe_native(codec, raw)["input_bytes"] == len(raw)
        assert probe_native(codec, raw)["total_calls"] == 2

    source = tmp_path / "values.npy"
    np.save(source, VALUES)
    case, = build_v_case_matrix([selection], [source], max_rows=VALUES.size, error_bounds=())
    config = tmp_path / "config.json"
    config.write_text(json.dumps(case), encoding="utf-8")
    for build in (OFF, ON):
        result = subprocess.run([ROOT / "bin/tscb", "run", "--config", config,
                                 "--output", tmp_path / build.name], cwd=ROOT,
                                env={**os.environ, "BUILD_DIR": str(build)}, capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
    assert (tmp_path / "build/frame.bin").read_bytes() == (tmp_path / "build-instrument/frame.bin").read_bytes()


def test_all_columns_parallel_cli_and_resume(tmp_path):
    path = ROOT / "datasets/Forecast_TS/ETTh1.csv"
    command = [sys.executable, "-m", "analysis.experiments.run_corpus", "--datasets", path,
               "--selections", "35", "--max-rows", "64", "--all-columns", "--workers", "2",
               "--output-dir", tmp_path]
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    rows = json.loads((tmp_path / "corpus_wide.json").read_text())
    assert [row["column"] for row in rows] == ["HUFL", "HULL", "MUFL", "MULL", "LUFL", "LULL", "OT"]
    assert {row["status"] for row in rows} == {"ok"}
    cases = build_v_case_matrix([35], [path], max_rows=64, all_columns=True)
    resumed = run_corpus([*reversed(cases), cases[-1]], tmp_path, workers=2)
    assert resumed.run_dir.tolist() == [row["run_dir"] for row in reversed(rows)] + [rows[-1]["run_dir"]]
    assert len(list((tmp_path / "corpus_runs").glob("case-*/row.json"))) == 7


def test_all_columns_forecast_and_fixtures(tmp_path):
    paths = sorted((ROOT / "datasets/Forecast_TS").glob("*"))
    cases = build_v_case_matrix([35], paths, max_rows=16, all_columns=True)
    last_by_file = {case["input"]["source"]["path"]: case for case in cases}
    assert len(last_by_file) == 13
    assert len(cases) > 2000
    forecast = run_corpus(last_by_file.values(), tmp_path / "forecast", workers=2)
    assert set(forecast.status) == {"ok"}, forecast.get("error")
    fixtures = ROOT / "datasets/codec-input-fixtures-v2"
    paths = [fixtures / f"float64-4var-clean-05mb.{fmt}" for fmt in ("csv", "txt", "npy")]
    cases = build_v_case_matrix([35], paths, max_rows=32, all_columns=True, max_cols_per_file=3)
    rows = run_corpus(cases + [cases[0]], tmp_path, workers=2)
    assert set(rows.status) == {"ok"}
    assert list(rows.column) == ["value_1", "value_2", "value_3"] * 3 + ["value_1"]
    assert rows.run_dir.iloc[0] == rows.run_dir.iloc[-1]
    assert len(set(rows.run_dir)) == 9
