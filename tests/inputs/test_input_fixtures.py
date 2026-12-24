import json
from pathlib import Path
import struct
import unittest

import pytest

from tscb.inputs.typed_input import load

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "datasets"


class InputFixtureTests(unittest.TestCase):
    def _fixture(self, directory, filename, rows=37):
        return load({"input_mode": "typed", "fixture": {
            "manifest": str(DATA / directory / "manifest.json"), "dataset": filename},
            "max_rows": rows}, apply_operations=True, need_masks=True)

    def test_csv_txt_npy_preserve_values_and_dtype(self):
        results = [self._fixture("codec-input-fixtures-v2", f"float64-1var-clean-05mb.{ext}")
                   for ext in ("csv", "txt", "npy")]
        self.assertEqual({r.dtypes for r in results}, {("float64",)})
        self.assertEqual({r.shape for r in results}, {(37, 1)})
        self.assertEqual(results[0].values, results[1].values)
        self.assertEqual(results[0].values, results[2].values)

    def test_timestamp_fixture_preserves_axis_and_values(self):
        value = self._fixture("codec-input-fixtures-v2", "int32-1var-clean-05mb.csv")
        timed = self._fixture("codec-input-fixtures-v2-with-timestamp", "int32-1var-clean-05mb.csv")
        self.assertIsNone(value.time_axis)
        self.assertEqual(timed.values, value.values)
        self.assertEqual(len(timed.time_axis), timed.shape[0] * 8)

    def test_windows_keep_source_row_positions(self):
        result = load({"input_mode": "typed", "fixture": {
            "manifest": str(DATA / "codec-input-fixtures-v2-with-timestamp/manifest.json"),
            "dataset": "float32-1var-clean-05mb.csv"}, "skip_rows": 7, "max_rows": 11})
        self.assertEqual(result.provenance["window"], [7, 18])
        self.assertEqual(len(result.time_axis), 11 * 8)


def _imputed(tmp_path, rows, dtype, missing, **imputation):
    path = tmp_path / 'values.csv'
    path.write_text(rows, encoding='utf-8')
    return load({'input_mode': 'typed', 'source': {'path': path, 'format': 'csv', 'header': True,
                                                  'dtype': dtype, 'missing': missing},
                 'impute': imputation, 'retain_missing_mask': True})


@pytest.mark.parametrize('dtype,code', [('float32', 'f'), ('float64', 'd')])
def test_median_float_preserves_odd_word_and_computes_even_midpoint(tmp_path, dtype, code):
    result = _imputed(tmp_path, 'odd,even\n-1,1\nnan,nan\n-0.0,4\n1,nan\n', dtype,
                      {'kind': 'nan'}, method='median')
    assert result.column(0) == struct.pack('<' + 4 * code, -1., -0., -0., 1.)
    assert result.column(1) == struct.pack('<' + 4 * code, 1., 2.5, 4., 2.5)
    meta = result.provenance['imputation']
    assert {key: meta[key] for key in ('method', 'integer_rounding', 'counts', 'positions',
                                       'fill_rules', 'resolved_fill_values', 'valid_counts')} == dict(
        method='median', integer_rounding='exact', counts=(1, 2), positions=[[1], [1, 3]],
        fill_rules=['median', 'median'], resolved_fill_values=[-0., 2.5], valid_counts=[3, 2])
    assert result.missing['after'] == (0, 0)


def test_median_int16_exact_and_nearest_even(tmp_path):
    rule = {'kind': 'sentinel', 'value': -99}
    result = _imputed(tmp_path, 'x\n1\n-99\n5\n', 'int16', rule, method='median')
    assert result.values == struct.pack('<3h', 1, 3, 5)
    rows = 'x,y\n1,2\n-99,-99\n2,3\n'
    with pytest.raises(ValueError, match='integer median requires explicit rounding'):
        _imputed(tmp_path, rows, 'int16', rule, method='median')
    result = _imputed(tmp_path, rows, 'int16', rule, method='median', integer_rounding='nearest_even')
    assert result.values == struct.pack('<6h', 1, 2, 2, 2, 2, 3)
    assert result.provenance['imputation']['resolved_fill_values'] == [2, 2]


def test_median_rejects_all_missing_and_sentinel_collision(tmp_path):
    rule = {'kind': 'sentinel', 'value': 0}
    with pytest.raises(ValueError, match='median cannot fill an all-missing column'):
        _imputed(tmp_path, 'x\n0\n0\n', 'int16', rule, method='median')
    with pytest.raises(ValueError, match='collides with missing sentinel'):
        _imputed(tmp_path, 'x\n-1\n0\n1\n', 'int16', rule, method='median')


@pytest.mark.parametrize('dtype,code,raw,rule,constant,expected', [
    ('int64', 'q', '0', {'kind': 'sentinel', 'value': 0}, -9007199254740993, -9007199254740993),
    ('uint64', 'Q', '0', {'kind': 'sentinel', 'value': 0}, '9007199254740993', 9007199254740993),
    ('float32', 'f', 'nan', {'kind': 'nan'}, '-12.5', -12.5),
    ('float64', 'd', 'nan', {'kind': 'nan'}, 1.25, 1.25),
])
def test_constant_fills_each_missing_slot(tmp_path, dtype, code, raw, rule, constant, expected):
    result = _imputed(tmp_path, f'x\n{raw}\n1\n{raw}\n', dtype, rule,
                      method='constant', fill_value=constant)
    assert result.values == struct.pack('<3' + code, expected, 1, expected)
    info = result.provenance['imputation']
    assert info['fill_rules'] == ['constant']
    assert info['resolved_fill_values'] == [expected]
    assert info['valid_counts'] == [1]


def test_constant_resolves_values_for_mixed_columns(tmp_path):
    result = _imputed(tmp_path, 'a,b\n0,1.5\n2,3.5\n', {'a': 'int64', 'b': 'float32'},
                      [{'kind': 'sentinel', 'value': 0}, {'kind': 'nan'}],
                      method='constant', fill_value='-99')
    assert result.values == (struct.pack('<2q', -99, 2), struct.pack('<2f', 1.5, 3.5))
    meta = result.provenance['imputation']
    assert meta['positions'] == [[0], []]
    assert meta['resolved_fill_values'] == [-99, -99.]
    assert meta['valid_counts'] == [1, 2]


@pytest.mark.parametrize('method', ['linear', 'zero', 'forward_fill', 'backward_fill', 'median'])
def test_non_constant_method_rejects_fill_value(tmp_path, method):
    with pytest.raises(ValueError, match='fill_value is only allowed for constant'):
        _imputed(tmp_path, 'x\n1\n', 'int16', {'kind': 'none'}, method=method, fill_value=None)


def test_constant_requires_fill_value(tmp_path):
    with pytest.raises(ValueError, match='constant requires fill_value'):
        _imputed(tmp_path, 'x\n1\n', 'int16', {'kind': 'none'}, method='constant')


@pytest.mark.parametrize('constant', [True, None, float('inf'), 'NaN', '0xff', '0', '1.5', 32768])
def test_constant_rejects_invalid_integer_fill(tmp_path, constant):
    with pytest.raises(ValueError, match='constant fill_value|collides with missing sentinel'):
        _imputed(tmp_path, 'x\n0\n', 'int16', {'kind': 'sentinel', 'value': 0},
                 method='constant', fill_value=constant)


@pytest.mark.parametrize('dtype,value', [('float32', '1e39'), ('float64', '1e400')])
def test_constant_rejects_floating_overflow(tmp_path, dtype, value):
    with pytest.raises(ValueError, match='range|overflow'):
        _imputed(tmp_path, 'x\nnan\n', dtype, {'kind': 'nan'}, method='constant', fill_value=value)


def test_zero_and_directional_fill_provenance(tmp_path):
    for method, expected in [('zero', 0), ('forward_fill', None)]:
        result = _imputed(tmp_path, 'x\n2\n-99\n', 'int16', {'kind': 'sentinel', 'value': -99}, method=method)
        meta = result.provenance['imputation']
        assert meta['fill_rules'] == [method]
        assert meta['resolved_fill_values'] == [expected]
        assert meta['valid_counts'] == [1]


if __name__ == "__main__":
    unittest.main()
