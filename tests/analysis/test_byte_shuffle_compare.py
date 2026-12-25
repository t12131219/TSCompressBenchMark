import json

import numpy as np
import pandas as pd

from analysis.experiments.byte_shuffle_compare import byte_shuffle, byte_unshuffle, main


def test_byte_shuffle_round_trip():
    for dtype in (np.float64, np.float32, np.int16):
        array = np.arange(32, dtype=dtype)
        assert byte_unshuffle(byte_shuffle(array.tobytes(), array.dtype.itemsize), array.dtype.itemsize) == array.tobytes()


def test_byte_shuffle_compare(tmp_path):
    for dtype in (np.float64, np.float32):
        np.save(tmp_path / f"smooth-{np.dtype(dtype).name}.npy", np.linspace(100.0, 101.0, 4096, dtype=dtype))
    output = tmp_path / "out"
    assert main(["--datasets", str(tmp_path), "--selections", "35", "40", "--repetitions", "2", "--warmup", "0", "--output-dir", str(output)]) == 0
    csv = output / "byte_shuffle_compare.csv"
    summary = output / "byte_shuffle_summary.json"
    assert csv.is_file() and summary.is_file()
    frame = pd.read_csv(csv)
    assert {"35", "40"} <= set(frame.selection.astype(str))
    assert {"float64", "float32"} <= set(frame.dtype)
    assert frame.recovery_exact_raw.all() and frame.recovery_exact_shuffle.all()
    assert np.isclose(frame.delta_entropy_bpb, 0.0).all()
    assert (frame.delta_cond_entropy_bpb < 0).all()
    assert (frame.cr_shuffle > frame.cr_raw).all()
    assert json.loads(summary.read_text())["total_rows"] == len(frame)
