import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from basebench.runner import neats
from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class NeatsTests(unittest.TestCase):
    def test_integer_backends_and_point_queries(self):
        signed = [-29, 0, 8, -4, 1, 16, 20] * 37
        raw = struct.pack(f"<{len(signed)}q", *signed)
        for selection in neats.CODECS:
            with self.subTest(selection=selection):
                codec = neats.Neats(ROOT, selection)
                encoded = codec.encode(raw, len(signed), 32)
                self.assertEqual(encoded.data[:4], b"NTI2")
                self.assertEqual(encoded.offset, (1 << 31) + 29 if selection == "14" else None)
                indices = [25, 1, 5, 0, 256]
                for backend in ("scalar", "simd"):
                    decoded = codec.decode(encoded.data, len(signed), backend, encoded.offset)
                    self.assertEqual(decoded.data, raw)
                    self.assertEqual(decoded.lanes > 1, backend == "simd")
                queried = codec.decode(encoded.data, len(signed), "scalar", encoded.offset, indices=indices)
                self.assertEqual(queried.data, struct.pack("<5q", *(signed[i] for i in indices)))

    def test_leats_upstream_partial_simd_blocks(self):
        codec = neats.Neats(ROOT, "15")
        for values in ([2**30 + i for i in range(5)], [2**30 + i % 7 for i in range(513)]):
            with self.subTest(rows=len(values)):
                n = len(values)
                encoded = codec.encode(struct.pack(f"<{n}q", *values), n, 32)
                scalar = codec.decode(encoded.data, n, "scalar", None).data
                simd = codec.decode(encoded.data, n, "simd", None).data
                points = codec.decode(encoded.data, n, "scalar", None, indices=[n - 1, 0])
                self.assertEqual(points.data, scalar[-8:] + scalar[:8])
                if n == 5:
                    self.assertNotEqual(simd[-8:], scalar[-8:])
                else:
                    self.assertEqual(simd, scalar)

    def test_large_int64_linear_models(self):
        for selection in neats.CODECS:
            for value in (2**61, -(2**61)):
                with self.subTest(selection=selection, value=value):
                    codec = neats.Neats(ROOT, selection)
                    raw = struct.pack("<4q", *([value] * 4))
                    encoded = codec.encode(raw, 4, 32)
                    for backend in neats.BACKENDS:
                        decoded = codec.decode(encoded.data, 4, backend, encoded.offset)
                        self.assertEqual(decoded.data, raw)

    def test_shift_bounds(self):
        ns = neats.options("14", {"bpc": 8})
        self.assertEqual(neats.input_offset(struct.pack("<2q", -50, 7), ns), 178)
        with self.assertRaisesRegex(ValueError, "exceed int64"):
            neats.input_offset(struct.pack("<2q", -20, (1 << 63) - 1), ns)

    def test_dataset_run_and_restore(self):
        with tempfile.TemporaryDirectory() as base:
            base = Path(base)
            for selection, name in (("14", "neats"), ("15", "leats")):
                with self.subTest(selection=selection):
                    path = ROOT / "examples" / f"{name}-i64.json"
                    info = check(path, ROOT)
                    self.assertEqual(info["shape"], (2, 1))
                    self.assertEqual(info["dtype"], "int64")
                    out = base / name
                    record = run(ROOT, path, out)
                    metadata = json.loads((out / "frame.json").read_text())
                    restored = recover(ROOT, out, base / f"{name}.bin")
                    self.assertEqual(restored["bytes"], 2 * 8)
                    self.assertEqual(record["native_payload_bytes"] + 8, (out / "frame.bin").stat().st_size)
                    adapters = {stage["name"]: stage for stage in record["performance"]["stages"]
                                if stage["scope"] == "adapter"}
                    copied = adapters.pop("neats_copy_output")
                    self.assertEqual((copied["direction"], copied["allocated_bytes"], copied["copied_bytes"]),
                                     ("reverse", 16, 16))
                    if selection == "14":
                        self.assertIsNotNone(metadata["inverse_offset"])
                        self.assertEqual(set(adapters), {"integer_minimum_shift", "integer_inverse_shift"})
                        for name, direction, size in (("integer_minimum_shift", "forward", 16),
                                                      ("integer_inverse_shift", "reverse", 0)):
                            stage = adapters[name]
                            self.assertEqual((stage["direction"], stage["allocated_bytes"]), (direction, size))
                            self.assertGreater(stage["wall_ns"], 0)
                            self.assertGreater(stage["cpu_ns"], 0)
                    else:
                        self.assertIsNone(metadata["inverse_offset"])
                        self.assertFalse(adapters)

    def test_point_and_range_experiment(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "signed.csv"
            source.write_text("v\n" + "\n".join(str(i - 40) for i in range(80)) + "\n")
            cfg = base / "experiment.json"
            for selection in neats.CODECS:
                with self.subTest(selection=selection):
                    options = {"point_indices": [32, 0, 32, 1], "backend": "scalar" if selection == "14" else "simd"}
                    expected_queries = {"point_indices": options["point_indices"]}
                    if selection == "14":
                        options["row_range"] = [1, 64]
                        expected_queries.update(row_range=[1, 64], range_backend="simd")
                    doc = {"selection": selection, "repetitions": 2, "params": options,
                           "input": {"source": {"path": "signed.csv", "format": "csv", "header": True,
                                                 "columns": ["v"], "dtype": "int64"},
                                     "skip_rows": 5, "max_rows": 64}}
                    cfg.write_text(json.dumps(doc))
                    self.assertEqual(check(cfg, ROOT)["queries"], expected_queries)
                    result = run(ROOT, cfg, base / selection)
                    queries = result["performance"]["native_queries"]
                    self.assertEqual(queries["input"], expected_queries)
                    self.assertEqual(len(queries["samples"]), 2)
                    for sample in queries["samples"]:
                        self.assertEqual((sample["point_access"]["backend"], sample["point_access"]["calls"]), ("scalar", 4))
                        self.assertGreater(sample["load"]["wall_ns"], 0)
                        self.assertEqual(sample["point_access"]["rows"], 4)
                        if selection == "14":
                            scan = sample["range_access"]
                            self.assertEqual((scan["backend"], scan["calls"], scan["rows"]), ("simd", 1, 63))
                            self.assertEqual(scan["inverse_shift_bytes"], 63 * 8)
                        else:
                            self.assertNotIn("range_access", sample)
                    doc["params"]["row_range"] = [63, 65]
                    cfg.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(ValueError, "row_range"):
                        check(cfg, ROOT)
                    with self.assertRaisesRegex(ValueError, "row_range"):
                        run(ROOT, cfg, base / "invalid")
                    self.assertFalse((base / "invalid").exists())

    def test_model_load_is_excluded_from_decode_samples(self):
        measure = neats.measure

        def clock(fn, *args):
            result, timing = measure(fn, *args)
            name = getattr(fn, "__name__", "")
            if name == "nts_load":
                timing = neats.Timing(9000, 8000)
            elif name == "nts_loaded_decode_integers":
                timing = neats.Timing(300, 200)
            return result, timing

        with tempfile.TemporaryDirectory() as directory, patch.object(neats, "measure", clock):
            work = Path(directory)
            cfg = ROOT / "examples" / "neats-i64.json"
            output = work / "run"
            record = run(ROOT, cfg, output)
            recovered = recover(ROOT, output, work / "values.bin")
            stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
            reverse = {stage["name"]: stage for stage in recovered["performance"]["stages"]}
            self.assertEqual((record["decode_ns_median"], record["decode_cpu_ns_median"]), (300, 200))
            for view in (stages, reverse):
                load, decode = view[neats.MODEL_LOAD], view["codec_decode"]
                self.assertEqual((load["scope"], load["input_bytes"], load["wall_ns"], load["cpu_ns"]),
                                 ("framing", record["payload_bytes"], 9000, 8000))
                self.assertEqual((decode["wall_ns"], decode["cpu_ns"]), (300, 200))
                self.assertEqual((decode["backend"], decode["backend_lanes"]), ("scalar", 1))

    def test_float64_csv_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            (work / "values.csv").write_text("v\n1.5\n-2.25\n")
            cfg = work / "experiment.json"
            for selection in neats.CODECS:
                with self.subTest(selection=selection):
                    cfg.write_text(json.dumps({"selection": selection, "input": {"source": {
                        "path": "values.csv", "format": "csv", "header": True,
                        "columns": ["v"], "dtype": "float64"}}}))
                    with self.assertRaisesRegex(ValueError, "requires int64"):
                        check(cfg, ROOT)
                    with self.assertRaisesRegex(ValueError, "requires int64"):
                        run(ROOT, cfg, work / "output")
                    self.assertFalse((work / "output").exists())
