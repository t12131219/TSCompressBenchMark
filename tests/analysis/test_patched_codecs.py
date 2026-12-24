import csv
import ctypes as C
import io
import json

import numpy as np
import pytest

from analysis.patched_codecs.build_all import build_all
from analysis.patched_codecs.run_paired import (
    FIELDS, decode, encode, fixtures, main, measure, native,
)

CASES = {case.dataset: case for case in fixtures()}


@pytest.fixture(scope="module", autouse=True)
def libraries():
    build_all()


@pytest.mark.parametrize("codec,dataset", [
    ("optimal-plr", "plr_offset"),
    ("mixpiece", "mixsim_offset"),
    ("simpiece", "mixsim_offset"),
    ("pmcmr", "float64_tight"),
    ("swing", "float64_tight"),
])
def test_strict_error_bound(codec, dataset):
    case = CASES[dataset]
    orig = measure(codec, "orig", case, 1)
    assert orig["status"] == "bound_violation"
    assert orig["max_abs_error"] > case.eps
    fixed = measure(codec, "patched", case, 1)
    assert fixed["status"] == "ok"
    assert fixed["bound_met"] is True
    assert fixed["max_abs_error"] <= case.eps


@pytest.mark.parametrize("codec", ["neats", "leats"])
def test_int64_wide_models(codec):
    case = CASES["int64_above_2p53"]
    orig = measure(codec, "orig", case, 1)
    assert orig["status"] == "not_exact"
    assert orig["max_abs_error"] > 0
    status, payload, _ = encode(codec, "patched", case.values, 0)
    assert status == 0 and payload.startswith(b"NTI3")
    assert not payload[7] & 4  # The trigger uses the wide model and residuals.
    assert encode(codec, "patched", case.values, 0)[1] == payload
    status, restored, _ = decode(codec, "patched", payload, case.values.size)
    assert status == 0
    np.testing.assert_array_equal(restored, case.values)


@pytest.mark.parametrize("codec,base", [("neats", 2**63 - 1024), ("leats", -2**63)])
def test_int64_residual_fallback(codec, base):
    i = np.arange(256, dtype=np.int64)
    values = base + (3*i + i % 5)
    status, payload, _ = encode(codec, "patched", values, 0)
    assert status == 0 and payload[7] & 4
    status, restored, _ = decode(codec, "patched", payload, values.size)
    assert status == 0
    np.testing.assert_array_equal(restored, values)


@pytest.mark.parametrize("dataset", ["camel_precision", "camel_carry"])
def test_camel_out_of_contract(dataset):
    case = CASES[dataset]
    orig = measure("camel", "orig", case, 1)
    assert orig["status"] == "not_exact" and orig["max_abs_error"] > 0
    status, payload, _ = encode("camel", "safe_reject", case.values, 0)
    assert status == 6 and payload is None
    extended = measure("camel", "ext", case, 1)
    assert extended["status"] == "ok" and extended["exact"] is True


def test_camel_in_domain_and_signed_zero():
    case = CASES["camel_in_domain"]
    orig = encode("camel", "orig", case.values, 0)
    safe = encode("camel", "safe_reject", case.values, 0)
    assert orig[:2] == safe[:2] and orig[0] == 0
    values = np.resize(np.r_[-0.0, 0.0, -4.125, -0.0, 0.007], 1027)
    values[1024] = -0.0
    for variant in ("safe_reject", "ext"):
        status, payload, _ = encode("camel", variant, values, 0)
        assert status == 0
        status, restored, _ = decode("camel", variant, payload, values.size)
        assert status == 0
        np.testing.assert_array_equal(restored.view(np.uint64), values.view(np.uint64))


@pytest.mark.parametrize("codec,expected", [("pmcmr", 4), ("swing", 0), ("mixpiece", 8), ("simpiece", 8)])
def test_wire_width_delta_on_single_model(codec, expected):
    values = np.full(32, 7.0)
    payloads = []
    for variant in ("orig", "patched"):
        status, payload, _ = encode(codec, variant, values, 0.125)
        assert status == 0
        if codec in ("mixpiece", "simpiece"):
            size = native("mixsim", variant).ZSTD_getFrameContentSize
            size.argtypes, size.restype = [C.c_void_p, C.c_size_t], C.c_ulonglong
            payloads.append(size(payload, len(payload)))
        else:
            payloads.append(len(payload))
    assert payloads[1] - payloads[0] == expected


def test_cli_outputs(tmp_path, capsys):
    np.save(tmp_path / "column.npy", np.full((16, 1), 4.125))
    assert main(["--dataset-dir", str(tmp_path), "--datasets", "column.npy",
                 "--format", "json", "--repeats", "1"]) == 0
    rows = json.loads(capsys.readouterr().out)
    real = [row for row in rows if row["dataset"] == "column.npy"]
    assert len(real) == 17 and all(set(row) == set(FIELDS) for row in real)
    assert any(row["codec"] == "camel-ext" and row["exact"] is True for row in real)
    assert any(row["codec"] == "leats" and row["status"] == "input_domain" for row in real)
    assert main(["--fixtures-only", "--repeats", "1"]) == 0
    reader = csv.DictReader(io.StringIO(capsys.readouterr().out))
    assert tuple(reader.fieldnames) == FIELDS
    assert len(list(reader)) == 23


@pytest.mark.parametrize("codec", ["mixpiece", "simpiece", "swing"])
def test_strict_bound_at_rounding_tie(codec):
    # The middle sample and -1.0 differ by more than 1, even in a case where
    # subtraction rounds the difference to 1 in both binary64 and long double.
    from fractions import Fraction

    values = np.array([-2.0, 2.0**-70, -1.0])
    status, payload, _ = encode(codec, "patched", values, 1.0)
    assert status == 0
    status, restored, _ = decode(codec, "patched", payload, values.size)
    assert status == 0
    assert all(abs(Fraction(x) - Fraction(y)) <= 1 for x, y in zip(values, restored))
