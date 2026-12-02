import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner.execute import check, prepare, recover, run

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"


class VariantTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)

    def config(self, name, changes):
        path = EXAMPLES / f"{name}.json"
        doc = json.loads(path.read_bytes())
        for name, field in [("source", "path"), ("fixture", "manifest")]:
            if name in doc["input"]:
                spec = doc["input"][name]
                spec[field] = str((path.parent / spec[field]).resolve())
        changes(doc)
        output = self.work / f"input-{len(list(self.work.glob('input-*.json')))}.json"
        output.write_text(json.dumps(doc))
        return output

    def run_case(self, config, destination):
        output = self.work / destination
        prepared = prepare(config)[1]
        result = run(ROOT, config, output)
        restored = output / "recovered.values"
        subprocess.run([ROOT / "bin/basebench", "recover", "--run", output, "--output", restored],
                       check=True, capture_output=True)
        if result["recovery_exact"]:
            self.assertEqual(restored.read_bytes(), prepared.values)
        if prepared.time_axis is not None:
            self.assertEqual((output / "recovered.values.time.bin").read_bytes(), prepared.time_axis)
        if prepared.coordinate_axis is not None:
            self.assertEqual((output / "recovered.values.x.bin").read_bytes(), prepared.coordinate_axis)
        self.assertEqual(restored.stat().st_size, len(prepared.values))
        self.assertEqual(result["payload_bytes"], (output / "frame.bin").stat().st_size)
        return result

    def test_fpc_odd_length_across_blocks(self):
        config = self.config("fpc-f64", lambda doc: doc["input"].update(max_rows=8193))
        record = self.run_case(config, "fpc-f64")
        self.assertEqual(record["version"], "unique-v1")
        self.assertGreater(record["shape"][0], 8192)
        self.assertEqual(record["shape"][0] % 2, 1)

    def test_lzsse_native_block_measurements(self):
        for step in (2, 8):
            name = f"lzsse{step}-f64"
            with self.subTest(name=name):
                config = self.config(name, lambda doc: doc["input"].update(max_rows=8193))
                record = self.run_case(config, name)
                meta = json.loads((self.work / name / "frame.json").read_text())
                self.assertEqual(record["version"], "unique-v1")
                self.assertEqual(len(meta["chunk_sizes"]), 2)
                self.assertEqual(sum(meta["chunk_sizes"]), record["payload_bytes"])
                stages = {s["name"]: s for s in record["performance"]["stages"]}
                self.assertEqual(stages["codec_encode"]["output_bytes"], record["payload_bytes"])
                self.assertEqual(stages["codec_decode"]["input_bytes"], record["payload_bytes"])
                self.assertEqual(stages["byte_block_join"]["scope"], "adapter")
                receipt = recover(ROOT, self.work / name, self.work / f"{name}.raw")
                decode, = [s for s in receipt["performance"]["stages"] if s["name"] == "codec_decode"]
                self.assertEqual((decode["calls"], decode["input_bytes"]), (2, record["payload_bytes"]))

    def test_lzsse_accepts_only_native_payload_version(self):
        for step in (2, 8):
            name = f"lzsse{step}-f64"
            with self.subTest(name=name):
                config = self.config(name, lambda doc: doc.update(version="basebench-v1"))
                with self.assertRaisesRegex(ValueError, "does not provide version"):
                    check(config)

    def test_plr_implicit_and_explicit_time(self):
        for selection in ("63", "64"):
            implicit = self.run_case(EXAMPLES / f"selection-{selection}.json", f"implicit-{selection}")
            self.assertEqual(implicit["codec_options"]["format"], "plr-model-v1")
            self.assertGreaterEqual(implicit["quality"]["max_abs_error"], 0)
            explicit = self.run_case(EXAMPLES / f"plr-{selection}-timestamp.json", f"explicit-{selection}")
            self.assertEqual(explicit["codec_options"]["format"], "PLRXY2")
            stages = {stage["name"]: stage for stage in explicit["performance"]["stages"]}
            for name in ("prepare_float64_coordinates", "restore_int64_coordinates"):
                self.assertEqual((stages[name]["scope"], stages[name]["backend"]), ("framework_layout", "scalar"))

    def test_piecewise_time_coordinates(self):
        for selection in ("73", "76", "78"):
            name = f"piecewise-{selection}-unique-v1-timestamp"
            with self.subTest(name=name):
                record = self.run_case(EXAMPLES / f"{name}.json", name)
                self.assertEqual(record["codec_options"]["format"], "PLX2")

    def test_piecewise_accepts_only_author_model_operations(self):
        for selection in ("73", "76", "78"):
            name = f"piecewise-{selection}-unique-v1-timestamp"
            for version in ("piecewise-stable-v1", "piecewise-stable-v2"):
                with self.subTest(selection=selection, version=version):
                    config = self.config(name, lambda doc: doc.update(version=version))
                    with self.assertRaisesRegex(ValueError, "does not provide version"):
                        check(config)

    def test_piecewise_coordinates_from_csv_txt_and_npy(self):
        rows = [(0.0, 100.0), (0.89, 4.2), (-0.0, 1.0), (0.13, 1.4), (0.63, 1.9),
                (0.26, 1.5), (1.28, 4.7), (2.55, 100.0)]
        coordinate_bytes = b"".join(struct.pack("<d", x) for x, _ in rows[1:-1])
        value_bytes = b"".join(struct.pack("<d", y) for _, y in rows[1:-1])
        frames = {}
        for fmt in ("csv", "txt", "npy"):
            source = {"path": f"input.{fmt}", "format": fmt, "dtype": "float64"}
            path = self.work / source["path"]
            if fmt == "npy":
                source["columns"] = ["value", "position"]
                header = repr({"descr": "<f8", "fortran_order": False, "shape": (len(rows), 2)}).encode()
                header += b" " * (-(len(header) + 11) % 64) + b"\n"
                path.write_bytes(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header +
                                 b"".join(struct.pack("<dd", y, x) for x, y in rows))
            else:
                sep = "," if fmt == "csv" else ";"
                source.update(header=True, delimiter=sep)
                path.write_text(f"position{sep}value\n" + "".join(f"{x}{sep}{y}\n" for x, y in rows))
            with self.subTest(fmt=fmt):
                cfg = self.work / f"{fmt}.json"
                cfg.write_text(json.dumps({"selection": 73, "repetitions": 2,
                                           "params": {"budget": 4},
                                           "input": {"source": source, "coordinate_column": "position",
                                                     "skip_rows": 1, "max_rows": len(rows) - 2}}))
                prepared = prepare(cfg)[1]
                self.assertEqual(prepared.coordinate_axis, coordinate_bytes)
                self.assertEqual(prepared.values, value_bytes)
                destination = fmt
                result = self.run_case(cfg, destination)
                frame = (self.work / destination / "frame.bin").read_bytes()
                self.assertEqual(frame, frames.setdefault("PLX2", frame))
                self.assertEqual(check(cfg)["format"], "PLX2")
                self.assertEqual(result["codec_options"]["format"], "PLX2")
                self.assertEqual(result["coordinate_axis_bytes"], len(coordinate_bytes))
                self.assertEqual(result["input_bytes"], len(coordinate_bytes) + len(value_bytes))
                stages = {stage["name"]: stage for stage in result["performance"]["stages"]}
                split = stages["split_piecewise_columns"]
                self.assertEqual(split["calls"], 1)
                self.assertEqual(split["temporary_peak_bytes"], 2 * result["input_bytes"])
                self.assertEqual(split["copied_bytes"], 2 * result["input_bytes"])
                for name, direction in (("split_piecewise_columns", "forward"),
                                        ("piecewise_model_storage", "forward"),
                                        ("extract_float64_coordinates", "reverse")):
                    stage = stages[name]
                    self.assertEqual((stage["scope"], stage["direction"]), ("framework_layout" if name == "split_piecewise_columns" else "adapter", direction))
                    self.assertGreater(stage["wall_ns"], 0)
                    self.assertIsNotNone(stage["cpu_ns"])
                self.assertNotIn("prepare_float64_coordinates", stages)
                self.assertNotIn("restore_int64_coordinates", stages)
                self.assertEqual(stages["codec_encode"]["input_bytes"], result["input_bytes"])
                self.assertEqual(stages["codec_decode"]["output_bytes"], len(value_bytes))

    def test_piecewise_degree_range(self):
        for selection in (73, 76):
            config = self.config("piecewise-coordinates", lambda doc: doc.update(
                selection=selection, params={"budget": 3, "degree_min": 2, "degree_max_exclusive": 3}))
            with self.subTest(selection=selection):
                self.assertEqual(check(config)["format"], "PLX2")
                doc = json.loads(config.read_text())
                doc["params"]["degree_max_exclusive"] = 4
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "degree_max_exclusive"):
                    check(config)

    def test_piecewise_workspace_limit(self):
        example = EXAMPLES / "piecewise-coordinates.json"
        required = check(example)["estimated_work_bytes"]
        for limit in (required - 1, required):
            with self.subTest(limit=limit):
                cfg = self.config(example.stem, lambda doc: doc["params"].update(work_bytes=limit))
                if limit < required:
                    error = rf"estimated {required} work bytes; work_bytes is {limit}"
                    with self.assertRaisesRegex(ValueError, error):
                        check(cfg)
                    out = self.work / "rejected"
                    with self.assertRaisesRegex(ValueError, error):
                        run(ROOT, cfg, out)
                    self.assertFalse(out.exists())
                else:
                    self.assertEqual(check(cfg)["estimated_work_bytes"], required)
                    result = self.run_case(cfg, "at-limit")
                    self.assertEqual(result["codec_options"]["estimated_work_bytes"], required)

    def test_actsd_joint_requires_two_value_columns(self):
        for columns in (['value_1'], ['value_1', 'value_2', 'value_3']):
            with self.subTest(columns=columns):
                def configure(doc):
                    doc['input']['source']['columns'] = columns
                    doc['delivery'] = {'columns': 'joint'}
                path = self.config('actsd-timestamp-f32', configure)
                with self.assertRaisesRegex(ValueError, 'exactly two value columns'):
                    check(path)

    def test_all_pcodec_routes(self):
        for route in ("standalone", "wrapped", "conv1", "dict"):
            def configure(doc):
                doc["params"] = {"route": route}
                doc["input"]["max_rows"] = 1025
                doc["repetitions"] = 1
            path = self.config("pcodec-f32", configure)
            record = self.run_case(path, route)
            self.assertEqual(record["codec_options"]["route"], route)

    def test_pcodec_conv1_order_recover(self):
        record = self.run_case(EXAMPLES / "pcodec-conv1-f32.json", "conv1-order-32")
        self.assertEqual(record["shape"], [531, 1])
        self.assertEqual(record["codec_options"]["conv1_order"], 32)
        self.assertTrue(record["recovery_exact"])
        self.assertEqual(record["performance"]["input_preparation"], "direct")

    def test_pcodec_wrapped_frame_accounting(self):
        record = self.run_case(EXAMPLES / "pcodec-wrapped-multipage-f32.json", "wrapped-pages")
        saved = json.loads((self.work / "wrapped-pages" / "records.json").read_text())
        self.assertEqual(saved["codec_options"]["page_rows"], 256)
        self.assertEqual(saved["codec_options"]["page_count"], 3)
        native = saved["payload_bytes"] - 13 - 24 - 3 * 8
        self.assertEqual(saved["native_payload_bytes"], native)
        self.assertEqual(record["performance"]["input_preparation"], "direct")
        stages = {(item["name"], item["direction"]): item for item in saved["performance"]["stages"]}
        for direction in ("forward", "reverse"):
            framing = stages["pcodec_frame", direction]
            self.assertEqual(framing["scope"], "framing")
            self.assertEqual(len(framing["samples"]), 3)
            self.assertGreater(framing["cpu_ns"], 0)
        frame = saved["payload_bytes"]
        outer_pack, outer_unpack = (stages["pcodec_frame", direction] for direction in ("forward", "reverse"))
        self.assertEqual((outer_pack["input_bytes"], outer_pack["output_bytes"], outer_pack["copied_bytes"]),
                         (frame - 13, frame, frame))
        self.assertEqual((outer_unpack["output_bytes"], outer_unpack["allocated_bytes"], outer_unpack["copied_bytes"]),
                         (frame - 13, 0, 0))
        pages = stages["pcodec_wrapped_pages", "forward"]
        self.assertEqual((pages["input_bytes"], pages["output_bytes"], pages["copied_bytes"]),
                         (native, frame - 13, native))
        copied = stages["pcodec_copy_output", "reverse"]
        self.assertEqual((copied["allocated_bytes"], copied["copied_bytes"]), (513 * 4, 513 * 4))
        self.assertEqual(stages["codec_encode", "forward"]["output_bytes"], native)
        self.assertEqual(stages["codec_decode", "reverse"]["input_bytes"], native)

    def test_tsx_block_timestamp_in_batch_and_online(self):
        start = 1_577_836_793
        online = EXAMPLES / "tsx-block-timestamp.json"
        self.assertEqual(check(online)["block_timestamp"], start)
        result = self.run_case(online, "tsx-online")
        self.assertEqual(result["codec_options"]["block_timestamp"], start)
        self.assertEqual(result["shape"], [513, 4])
        self.assertTrue(result["recovery_exact"])
        frame = (self.work / "tsx-online" / "frame.bin").read_bytes()
        self.assertEqual(struct.unpack_from("<Q", frame, 15 + 40)[0], start)
        self.assertEqual(struct.unpack_from("<Q", frame, 15 + 48)[0] >> 32, 16)

        batch = self.config("tsx-block-timestamp", lambda doc: doc["params"].update(operation="batch"))
        self.run_case(batch, "tsx-batch")
        self.assertEqual((self.work / "tsx-batch" / "frame.bin").read_bytes(), frame)

    def test_tsx_block_timestamp_validation(self):
        first = 1_577_836_809
        for value, message in ((first + 1, "first timestamp delta"),
                               (first - 16383, "first timestamp delta"),
                               (first - 2**32, "first timestamp delta"),
                               (first - (2**31 + 1), "delta-of-delta"),
                               (float(first), "block_timestamp must be an integer")):
            with self.subTest(value=value):
                cfg = self.config("tsx-block-timestamp", lambda doc: doc["params"].update(block_timestamp=value))
                output = self.work / "invalid-tsx"
                with self.assertRaisesRegex(ValueError, message):
                    check(cfg)
                with self.assertRaisesRegex(ValueError, message):
                    run(ROOT, cfg, output)
                self.assertFalse(output.exists())

        cfg = self.config("tsx-timestamp-f64", lambda doc: doc["input"].update(time_axis={"op": "drop"}))
        self.assertEqual(check(cfg)["time_mode"], "only-v")

    def test_tsx_time_measurements_and_subsecond_rejection(self):
        result = self.run_case(EXAMPLES / "tsx-timestamp-f64.json", "tsx")
        stages = {x["name"]: x for x in result["performance"]["stages"]}
        for name, direction in (("unix_ms_to_unix_s", "forward"), ("unix_s_to_unix_ms", "reverse")):
            stage = stages[name]
            self.assertEqual(stage["direction"], direction)
            self.assertEqual(stage["scope"], "adapter")
            self.assertEqual(stage["allocated_bytes"], result["time_axis_bytes"])
        def configure(doc):
            doc["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            doc["input"]["time_axis"] = {"op": "add_synthetic", "start_unix_ms": 1_700_000_000_001, "step_ms": 1000}
        path = self.config("tsx-timestamp-f64", configure)
        with self.assertRaisesRegex(ValueError, "exact Unix seconds"):
            check(path)
