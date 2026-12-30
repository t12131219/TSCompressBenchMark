import csv, gzip, json, subprocess, sys
from pathlib import Path
import numpy as np

def test_native_probe_cli_instrumented_and_off(tmp_path):
    data = tmp_path / "tiny.npy"; np.save(data, np.arange(128, dtype="float64"))
    out = tmp_path / "out"
    cmd=[sys.executable,"-m","analysis.instrumentation.native_probe","--input",str(data),"--selections","1","9","31","35","--build-dir","build-instrument","--output-dir",str(out)]
    result=subprocess.run(cmd, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    summary=json.loads((out/"whitebox_summary.json").read_text()); assert summary["build_variant"] == "instrumented" and summary["timing_valid"] is False
    with gzip.open(out/"whitebox_counters.jsonl.gz","rt") as f: rows=[json.loads(x) for x in f if x.strip()]
    assert {r["selection"] for r in rows} == {"1","9","31","35"}; assert all(r["build_variant"] == "instrumented" and r["timing_valid"] is False and r["counters_json"] and r["status"] == "passed" for r in rows)
    with gzip.open(out/"whitebox_counters.csv.gz","rt", newline="") as f:
        csv_rows = list(csv.DictReader(f))
    assert len(csv_rows) == 4 and all(r["build_variant"] == "instrumented" and r["timing_valid"] == "False" for r in csv_rows)
    off=subprocess.run([*cmd[:cmd.index("--build-dir")],"--build-dir","build","--output-dir",str(tmp_path/"off")], text=True, capture_output=True)
    assert off.returncode != 0


def test_native_probe_resumes_by_window_and_params(tmp_path, monkeypatch):
    from analysis.instrumentation import native_probe
    from tscb.bench import planner

    data = tmp_path / "source.npy"
    np.save(data, np.arange(128, dtype="float64"))
    output = tmp_path / "out"
    monkeypatch.setattr(planner, "load_limits", lambda: {"rules": {"1": {"max_rows": 64}}})
    compatible = planner.check_compatibility
    block_values = 16

    def compatibility(item, *args, **kwargs):
        ok, reason, params = compatible(item, *args, **kwargs)
        return ok, reason, {**params, "block_values": block_values}

    calls = []

    def run(config, *args, **kwargs):
        calls.append((config["input"]["max_rows"], config["params"]["block_values"]))
        return {"records": {"status": "passed", "payload_bytes": 16}, "counters": {"blocks": 1}}

    monkeypatch.setattr(planner, "check_compatibility", compatibility)
    monkeypatch.setattr(native_probe.native_counters, "run_instrumented_case", run)
    monkeypatch.setattr(native_probe, "is_instrumented_build", lambda build: True)

    def probe(window):
        return native_probe.run_manifest_probe([data], output, selections=["1"], max_rows=window)

    assert probe(80)["skipped"] == 1
    assert probe(64)["passed"] == 1
    assert probe(64)["attempted"] == 0
    assert probe(32)["passed"] == 1
    block_values = 8
    assert probe(32)["passed"] == 1
    assert calls == [(64, 16), (32, 16), (32, 8)]
    with gzip.open(output / "whitebox_counters.jsonl.gz", "rt") as f:
        rows = [json.loads(line) for line in f]
    assert [r["rows"] for r in rows] == [32, 32, 64]
    assert all(r["source_rows"] == 128 and r["input_bytes"] == r["rows"] * 8 for r in rows)
    assert len({(r["rows"], r["params_signature"]) for r in rows}) == 3
