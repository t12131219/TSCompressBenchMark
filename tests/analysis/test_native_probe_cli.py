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
