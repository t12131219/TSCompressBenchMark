import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import mixsim, native

from basebench.runner.execute import check, prepare, run
from basebench.runner.mixsim import Codec, options

ROOT = Path(__file__).resolve().parents[2]


class MixSimTests(unittest.TestCase):
    def test_range_epsilon_matches_explicit_absolute_epsilon(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "run.json"
            data = work / "values.csv"
            data.write_text("v\n-3\n2\n5\n1\n")
            for selection in (83, 84):
                doc = {"selection": selection, "repetitions": 1, "input": {"source": {
                    "path": str(data), "format": "csv", "header": True, "dtype": "float64"}}}
                for key, value in (("epsilon_ratio", 0.025), ("epsilon", 0.2)):
                    doc["params"] = {key: value}
                    config.write_text(json.dumps(doc))
                    self.assertEqual(check(config, ROOT)["effective_epsilon"], 0.2)
                    record = run(ROOT, config, work / f"{selection}-{key}")
                    self.assertEqual(record["codec_options"]["effective_epsilon"], 0.2)
                self.assertEqual((work / f"{selection}-epsilon_ratio/frame.bin").read_bytes(),
                                 (work / f"{selection}-epsilon/frame.bin").read_bytes())
                doc["params"] = {"epsilon": 0.2, "epsilon_ratio": 0.025}
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "either epsilon or epsilon_ratio"):
                    check(config, ROOT)
                doc["params"] = {"epsilon": 0}
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "epsilon"):
                    check(config, ROOT)
            data.write_text("v\n5\n5\n5\n5\n")
            doc["params"] = {"epsilon_ratio": 0.005}
            config.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "absolute epsilon for constant input"):
                check(config, ROOT)
            doc["params"] = {"epsilon": 0.2}
            config.write_text(json.dumps(doc))
            run(ROOT, config, work / "constant")

    def test_regular_timestamp_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            for name, selection in (("mix-piece", "83"), ("sim-piece", "84")):
                with self.subTest(codec=name):
                    example = ROOT / "examples" / f"{name}-unit-timestamp-f64.json"
                    axis = check(example, ROOT)["regular_time_axis"]
                    self.assertEqual(axis["mode"], "source-timestamp")
                    _, prepared, _ = prepare(example)
                    output = directory / name
                    record = run(ROOT, example, output)
                    decoded = directory / "recovered.bin"
                    subprocess.run([sys.executable, "-B", "-m", "basebench", "recover", "--run", str(output),
                                    "--output", str(decoded)], cwd=ROOT, check=True, capture_output=True)
                    self.assertEqual(decoded.stat().st_size, len(prepared.values))
                    self.assertEqual(decoded.with_suffix(".bin.time.bin").read_bytes(), prepared.time_axis)
                    with self.assertRaisesRegex(RuntimeError, "decode"):
                        Codec(ROOT, selection).decode((output / "frame.bin").read_bytes(), prepared.shape[0],
                                                      axis | {"origin_unix_ms": axis["origin_unix_ms"] + 1})
                    stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                    self.assertEqual(stages["epsilon_prepare"]["copied_bytes"], 0)
                    self.assertEqual(stages["copy_decoded_values"]["copied_bytes"], len(prepared.values))
                    axis_size = len(prepared.time_axis)
                    restored = stages["restore_regular_time_axis"]
                    copied = stages["mixsim_copy_time_axis"]
                    self.assertEqual((restored["input_bytes"], restored["allocated_bytes"], restored["copied_bytes"]),
                                     (16, axis_size, 0))
                    self.assertEqual((copied["input_bytes"], copied["allocated_bytes"], copied["copied_bytes"]),
                                     (axis_size, axis_size, axis_size))
                    export = stages["mixsim_copy_frame"]
                    self.assertEqual((export["scope"], export["copied_bytes"]), ("framing", record["payload_bytes"]))

                    no_time = ROOT / "examples" / f"{name}-f64.json"
                    plain = run(ROOT, no_time, directory / f"{name}-no-time")
                    plain_names = {stage["name"] for stage in plain["performance"]["stages"]}
                    self.assertNotIn("mixsim_copy_time_axis", plain_names)
                    self.assertNotIn("restore_regular_time_axis", plain_names)
                    self.assertIn("mixsim_copy_frame", plain_names)

    def test_time_axis_and_frame_copy_do_not_affect_codec_throughput(self):
        clock = native.measure

        def measure(fn, *args, **kwargs):
            value, timing = clock(fn, *args, **kwargs)
            name = getattr(fn, "__name__", "")
            if name in {"ms_c_encode_time", "ms_c_decode_time"}:
                timing = native.Timing(300, 200)
            elif name in {"restore_axis", "string_at"}:
                timing = native.Timing(9000, 8000)
            return value, timing

        with tempfile.TemporaryDirectory() as directory, patch.object(native, "measure", measure), \
                patch.object(mixsim, "measure", measure):
            for name in ("mix-piece", "sim-piece"):
                with self.subTest(codec=name):
                    cfg = ROOT / "examples" / f"{name}-unit-timestamp-f64.json"
                    record = run(ROOT, cfg, Path(directory) / name)
                    stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                    for direction in ("encode", "decode"):
                        self.assertEqual(record[f"{direction}_ns_median"], 300)
                        self.assertEqual(record[f"{direction}_cpu_ns_median"], 200)
                        native_size = stages[f"codec_{direction}"]["input_bytes" if direction == "encode" else "output_bytes"]
                        self.assertEqual(record[f"{direction}_bytes_per_second"], native_size * 1_000_000_000 / 300)
                    for stage in (mixsim.AXIS_RESTORE, mixsim.AXIS_COPY, mixsim.FRAME_COPY):
                        self.assertEqual((stages[stage]["wall_ns"], stages[stage]["cpu_ns"]), (9000, 8000))

    def test_irregular_timestamp_recovery_evaluates_every_integer_coordinate(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            example = ROOT / "examples/mix-piece-irregular-timestamp-f64.json"
            doc = json.loads(example.read_text())
            doc["input"]["source"]["path"] = str((example.parent / doc["input"]["source"]["path"]).resolve())
            doc["repetitions"] = 1
            ticks = [19, 22, 30, 31]
            actual = [10., 13., 21., 22.]
            for selection in (83, 84):
                with self.subTest(selection=selection):
                    config = work / f"{selection}.json"
                    doc["selection"] = selection
                    config.write_text(json.dumps(doc))
                    axis = check(config, ROOT)["regular_time_axis"]
                    self.assertEqual(axis, {"origin_unix_ms": 19, "step_unix_ms": 1,
                                            "mode": "dense-native-timestamp", "restored_rows": 13})
                    case = work / str(selection)
                    record = run(ROOT, config, case)
                    quality = record["quality"]
                    self.assertFalse(record["recovery_exact"])
                    self.assertEqual(quality["comparison"], "source_timestamps")
                    self.assertEqual((quality["input_rows"], quality["recovered_rows"], quality["interpolated_rows"],
                                      quality["compared_values"]), (4, 13, 9, 4))
                    stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                    self.assertEqual(stages["codec_decode"]["output_bytes"], 13 * 8)
                    self.assertEqual(stages[mixsim.AXIS_RESTORE]["allocated_bytes"], 13 * 8)
                    self.assertEqual(stages[mixsim.AXIS_COPY]["copied_bytes"], 13 * 8)
                    config.unlink()
                    restored = work / f"{selection}-restored.bin"
                    result = subprocess.run([sys.executable, "-B", "-m", "basebench", "recover", "--run", str(case),
                                             "--output", str(restored)], cwd=ROOT, check=True, capture_output=True)
                    self.assertEqual(json.loads(result.stdout)["rows"], 13)
                    axis_output = restored.with_suffix(".bin.time.bin").read_bytes()
                    self.assertEqual(axis_output, struct.pack("<13q", *range(19, 32)))
                    grid = struct.unpack("<13d", restored.read_bytes())
                    self.assertEqual(quality["max_abs_error"], max(abs(grid[t - 19] - v) for t, v in zip(ticks, actual)))
                    self.assertLessEqual(quality["max_abs_error"], .125)

    def test_timestamps_require_strict_order_and_a_supported_grid_span(self):
        for values, pattern in (((19, 19, 30), "strictly increasing"), ((20, 19, 30), "strictly increasing"),
                                ((19, 21, 1000019), "timestamp window exceeds")):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, pattern):
                options("83", {}, struct.pack("<3q", *values))

    def test_timestamp_representation_boundaries(self):
        for values in ((-2, -1, 0), (2**31-2, 2**31-1, 2**31)):
            with self.subTest(values=values), self.assertRaisesRegex(ValueError, "int32"):
                options("84", {}, struct.pack("<3q", *values))
        self.assertEqual(options("84", {}, struct.pack("<3q", 2**31-3, 2**31-2, 2**31-1))
                         ["regular_time_axis"]["origin_unix_ms"], 2**31-3)

    def test_encoder_uses_native_default_zstd_level(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name in ("mix-piece", "sim-piece"):
                example = ROOT / "examples" / f"{name}-unit-timestamp-f64.json"
                cfg = json.loads(example.read_text())
                fixture = cfg["input"]["fixture"]
                fixture["manifest"] = str((example.parent / fixture["manifest"]).resolve())
                path = work / f"{name}.json"
                path.write_text(json.dumps(cfg))
                check(path, ROOT)
                run(ROOT, path, work / name)
                cfg.setdefault("params", {})["zstd_level"] = -12
                path.write_text(json.dumps(cfg))
                output = work / "rejected"
                for call in (lambda: check(path, ROOT), lambda: run(ROOT, path, output)):
                    with self.assertRaisesRegex(ValueError, "native default Zstandard level"):
                        call()
                self.assertFalse(output.exists())
