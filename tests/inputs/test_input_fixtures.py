import json
from pathlib import Path
import unittest
from basebench.inputs.typed_input import load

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


if __name__ == "__main__":
    unittest.main()
