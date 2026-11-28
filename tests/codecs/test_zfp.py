import json
import os
import subprocess
import tempfile
import struct
import unittest
from pathlib import Path
from unittest.mock import patch
from basebench.runner import zfp
from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class ZfpTests(unittest.TestCase):
    def test_reversible_float64(self):
        values = [float(i) / 11.0 for i in range(513)]
        raw = struct.pack("<" + "d" * len(values), *values)
        frame = zfp.encode(raw, ROOT, "float64", len(values), "reversible")
        restored, dtype, rows, mode, parameter = zfp.decode(frame, ROOT)
        self.assertEqual((restored, dtype, rows, mode, parameter), (raw, "float64", len(values), "reversible", 0.0))

    def test_rate_float32(self):
        values = [float(i % 37) / 7.0 for i in range(513)]
        raw = struct.pack("<" + "f" * len(values), *values)
        frame = zfp.encode(raw, ROOT, "float32", len(values), "rate", 8.0)
        restored, dtype, rows, mode, parameter = zfp.decode(frame, ROOT)
        self.assertEqual((dtype, rows, mode, parameter), ("float32", len(values), "rate", 8.0))
        self.assertEqual(len(restored), len(raw))
        self.assertTrue(all(abs(a - b) < 1.0 for a, b in zip(struct.unpack("<" + "f" * len(values), raw), struct.unpack("<" + "f" * len(values), restored))))


class ZfpFieldTests(unittest.TestCase):
    @unittest.skipUnless(len(os.sched_getaffinity(0)) >= 2, "requires a two-CPU budget")
    def test_openmp_observations_report_actual_team_and_serial_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cli = ROOT / "bin" / "basebench"
            config = ROOT / "examples" / "zfp-table-openmp-i32.json"
            results = []
            for limit in (1, 2):
                out = work / f"team-{limit}"
                env = dict(os.environ, OMP_DYNAMIC="FALSE", OMP_THREAD_LIMIT=str(limit))
                record = json.loads(subprocess.check_output([cli, "run", "--config", config, "--output", out], env=env))
                self.assertEqual(record["execution"]["native_threads"], 2)
                stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                encode, decode = stages["codec_encode"], stages["codec_decode"]
                self.assertEqual((encode["backend"], encode["native_threads"]), ("openmp", limit))
                self.assertEqual([sample["native_threads"] for sample in encode["samples"]], [limit] * record["repetitions"])
                self.assertEqual((decode["backend"], decode["native_threads"]), ("serial", 1))
                receipts = recover(ROOT, out, out.with_suffix(".bin"))["performance"]["stages"]
                native = next(stage for stage in receipts if stage["name"] == "codec_decode")
                self.assertEqual((native["backend"], native["native_threads"]), ("serial", 1))
                results.append(((out / "frame.bin").read_bytes(), out.with_suffix(".bin").read_bytes()))
            self.assertEqual(results[0], results[1])

    def test_integer_and_table_fields(self):
        codec = zfp.Zfp(ROOT)
        for dtype, fmt in (("int32", "i"), ("int64", "q"), ("float64", "d")):
            rows, columns = 37, 3
            values = b"".join(struct.pack("<" + fmt, i * i - 481) for i in range(rows * columns))
            with self.subTest(dtype=dtype):
                frame = codec.encode(values, dtype, rows, columns, "reversible", 0)
                self.assertEqual(frame.data[:3], b"ZP2")
                restored = codec.decode(frame.data)
                self.assertEqual(restored.options["columns"], columns)
                self.assertEqual(restored.data, values)

    @unittest.skipIf(len(os.sched_getaffinity(0)) < 2, "requires two CPUs")
    def test_openmp_stream_matches_serial_cpu_decode(self):
        codec = zfp.Zfp(ROOT)
        for rows, columns in ((513, 1), (513, 3)):
            values = b"".join(struct.pack("<d", i / 128) for i in range(rows * columns))
            serial = codec.encode(values, "float64", rows, columns, "reversible", 0)
            parallel = codec.encode(values, "float64", rows, columns, "reversible", 0, 2, 17)
            self.assertEqual(serial.data, parallel.data)
            self.assertGreaterEqual(parallel.options["workers"], 1)
            self.assertLessEqual(parallel.options["workers"], 2)
            self.assertEqual(codec.decode(parallel.data).data, values)

    def test_three_axis_field_recovers_independently(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            values = [i / 16 for i in range(64)]
            dataset = directory / "field.csv"
            dataset.write_text("x\n" + "\n".join(str(x) for x in values))
            config = directory / "field.json"
            doc = {"selection": 31, "params": {"field_shape": [2, 4, 8]}, "execution": {"backend": "serial"},
                   "repetitions": 1, "input": {"source": {"path": dataset.name, "format": "csv", "header": True,
                                                         "dtype": "float64", "columns": ["x"]}}}
            config.write_text(json.dumps(doc))
            self.assertEqual(check(config, ROOT)["field_shape"], [2, 4, 8])
            output = directory / "run"
            record = run(ROOT, config, output)
            frame = (output / "frame.bin").read_bytes()
            self.assertEqual(frame[:3], b"ZPN")
            self.assertEqual(record["execution"]["encode_backend"], "serial")
            self.assertEqual(record["execution"]["decode_backend"], "serial")
            dataset.unlink()
            destination = directory / "result.bin"
            self.assertEqual(recover(ROOT, output, destination)["rows"], 64)
            self.assertEqual(destination.read_bytes(), struct.pack("<64d", *values))

    def test_strided_field_layout_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            values = [i / 16 for i in range(24)]
            source = directory / "field.csv"
            source.write_text("value\n" + "\n".join(map(str, values)))
            config = directory / "field.json"
            doc = {"selection": 31, "params": {"field_shape": [2, 3, 4]}, "repetitions": 2,
                   "input": {"source": {"path": source.name, "format": "csv", "header": True,
                                         "dtype": "float64"}}}
            config.write_text(json.dumps(doc))
            run(ROOT, config, directory / "direct")
            doc["params"]["field_strides"] = [-28, 1, 6]
            config.write_text(json.dumps(doc))
            self.assertEqual(check(config, ROOT)["field_span_bytes"], 49 * 8)
            out = directory / "strided"
            record = run(ROOT, config, out)
            self.assertEqual((out / "frame.bin").read_bytes(), (directory / "direct/frame.bin").read_bytes())
            stage, = [s for s in record["performance"]["stages"] if s["name"] == "prepare_zfp_strided_field"]
            self.assertEqual((stage["calls"], stage["scope"], stage["temporary_peak_bytes"], stage["copied_bytes"]),
                             (2, "adapter", 49 * 8, 24 * 8))
            source.unlink()
            destination = directory / "restored.bin"
            recovered = recover(ROOT, out, destination)
            self.assertEqual(destination.read_bytes(), struct.pack("<24d", *values))
            stages = {s['name']: s for s in record['performance']['stages']}
            stage = stages['zfp_stage_field_input']
            self.assertEqual((stage['scope'], stage['input_bytes'], stage['copied_bytes'], stage['allocated_bytes']),
                             ('adapter', record['native_payload_bytes'], record['native_payload_bytes'], 0))
            self.assertGreater(stage['output_bytes'], stage['input_bytes'])
            reverse = next(s for s in recovered['performance']['stages'] if s['name'] == stage['name'])
            for key in ('input_bytes', 'output_bytes', 'copied_bytes', 'allocated_bytes'):
                self.assertEqual(reverse[key], stage[key])

    def test_field_input_preparation_is_outside_decode_timing(self):
        values = struct.pack('<37d', *(i / 16 for i in range(37)))
        codec = zfp.Zfp(ROOT)
        frame = codec.encode(values, 'float64', 37, 1, 'reversible', 0).data
        original = codec.stage_decode_input

        def decode(delay):
            now = 0

            def clock():
                nonlocal now
                now += 1
                return now

            def prepare(*args):
                nonlocal now
                result = original(*args)
                now += delay
                return result

            with patch.object(codec, 'stage_decode_input', prepare), patch('time.perf_counter_ns', clock):
                return codec.decode(frame)

        normal, delayed = decode(0), decode(500)
        self.assertEqual((normal.data, delayed.data), (values, values))
        self.assertEqual(normal.timing.wall_ns, delayed.timing.wall_ns)
        before, after = (next(x[1] for x in result.options['adapter_stages'] if x[0] == 'zfp_stage_field_input')
                         for result in (normal, delayed))
        self.assertEqual(after.wall_ns - before.wall_ns, 500)

    def test_strides_reject_overlap_and_unsupported_operations(self):
        for params, pattern in (
            ({"field_strides": [1, 1]}, "nonoverlapping"),
            ({"field_strides": [1]}, "one integer"),
            ({"field_strides": [1, 2**30]}, "1 GiB"),
            ({"field_strides": [1, 5], "backend": "cuda", "mode": "rate", "parameter": 8}, "without padding"),
            ({"field_strides": [1, 4], "operation": "array"}, "field operations only"),
        ):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, pattern):
                zfp.options("float64", 4, params, rows=12)

    def test_cuda_accepts_contiguous_host_field_strides(self):
        options = zfp.options("float64", 4, {"field_strides": [-12, 1], "backend": "cuda",
                                              "mode": "rate", "parameter": 24}, rows=12)
        self.assertEqual(options["field_strides"], [-12, 1])
        self.assertEqual(options["field_span_bytes"], 4 * 12 * 8)
        self.assertEqual(options["field_origin"], 36)

    def test_field_shape_and_backend_parameters(self):
        for params, pattern in (
            ({"field_shape": [2, 5, 8]}, "field_shape"),
            ({"backend": "serial", "native_threads": 2}, "OpenMP"),
            ({"backend": "cuda"}, "fixed-rate"),
            ({"backend": "cuda", "mode": "rate", "parameter": 8, "field_shape": [2, 2, 4, 4]}, "three axes"),
        ):
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, pattern):
                zfp.options("float64", 1, params, rows=64)


class ZfpArrayTests(unittest.TestCase):
    def test_array_updates_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp)
            dataset = dest / "array.csv"
            dataset.write_text("a,b,c\n" + "\n".join(f"{i / 16},{(i + 1) / 16},{(i + 2) / 16}" for i in range(37)))
            cfg = dest / "run.json"
            for dtype, columns in (("float64", ["a"]), ("float32", ["a", "b", "c"])):
                with self.subTest(dtype=dtype, columns=columns):
                    opts = {"operation": "array", "parameter": 15.875, "cache_bytes": 256,
                            "updates": [[11, 1.25], [24, -0.75]], "read_ranges": [[9, 13], [23, 26]]}
                    conf = {"selection": 31, "params": opts, "repetitions": 1,
                            "input": {"source": {"path": "array.csv", "format": "csv", "header": True,
                                                 "dtype": dtype, "columns": columns}}}
                    cfg.write_text(json.dumps(conf))
                    self.assertEqual(check(cfg, ROOT)["format"], "ZPA1")
                    result = run(ROOT, cfg, dest / dtype)
                    sample, = result["performance"]["array"]["samples"]
                    self.assertGreaterEqual(sample["cache_bytes"], 256)
                    self.assertGreaterEqual(sample["effective_rate"], 15.875)
                    self.assertEqual(sample["update"]["calls"], 2)
                    target = dest / (dtype + ".bin")
                    recovered = recover(ROOT, dest / dtype, target)
                    framing, loaded, native, copied = recovered['performance']['stages']
                    self.assertEqual([stage['name'] for stage in (framing, loaded, native, copied)],
                                     ['zfp_frame_unpack', 'zfp_array_import', 'codec_decode', 'zfp_copy_output'])
                    size = result['native_payload_bytes']
                    self.assertEqual((framing['scope'], framing['input_bytes'], framing['copied_bytes']),
                                     ('framing', result['payload_bytes'], 0))
                    self.assertEqual((loaded['scope'], loaded['copied_bytes'], loaded['allocated_bytes']),
                                     ('adapter', size, None))
                    self.assertEqual((native['input_bytes'], native['output_bytes'], native['backend']),
                                     (size, target.stat().st_size, 'serial'))
                    run_stages = {stage['name']: stage for stage in result['performance']['stages']}
                    self.assertEqual(run_stages['zfp_array_import']['wall_ns'], sample['import']['wall_ns'])
                    self.assertEqual(run_stages['zfp_array_export']['copied_bytes'], size)
                    self.assertEqual(run_stages['zfp_frame_pack']['copied_bytes'], result['payload_bytes'])
                    self.assertEqual((framing['output_bytes'], framing['allocated_bytes']), (size, 0))
                    self.assertEqual(copied['copied_bytes'], target.stat().st_size)
                    self.assertEqual(run_stages['codec_decode']['wall_ns'], result['decode_ns_median'])
                    restored = [v for v, in struct.iter_unpack("<" + zfp.PACK_CODES[dtype], target.read_bytes())]
                    self.assertEqual(len(restored), 37 * len(columns))
                    for report in sample["read_ranges"]:
                        start, end = report["range"]
                        self.assertEqual(report["values"], restored[start:end])
                    self.assertLess(result["max_abs_error"], 0.1)
                    opts["read_ranges"] = [[1, 500]]
                    cfg.write_text(json.dumps(conf))
                    with self.assertRaisesRegex(ValueError, "read_ranges"):
                        check(cfg, ROOT)


    def test_explicit_array_shape_and_tail_updates(self):
        for dtype, shape in (("float32", [3, 5, 9]), ("float64", [3, 5, 4, 9])):
            with self.subTest(dtype=dtype, shape=shape), tempfile.TemporaryDirectory() as temp:
                dest = Path(temp)
                rows = 135 if len(shape) == 3 else 540
                dataset = dest / "values.txt"
                dataset.write_text("\n".join(str(i / 16) for i in range(rows)))
                cfg = dest / "config.json"
                doc = {"selection": 31, "repetitions": 1, "input": {"source": {
                    "path": dataset.name, "format": "txt", "header": False, "dtype": dtype, "columns": [0]}},
                    "params": {"operation": "array", "field_shape": shape, "parameter": 24, "cache_bytes": 1,
                               "updates": [[0, 2.25], [rows - 1, -0.5]],
                               "read_ranges": [[0, 4], [rows - 4, rows]]}}
                cfg.write_text(json.dumps(doc))
                self.assertEqual(check(cfg, ROOT)["format"], "ZPA2")
                result = run(ROOT, cfg, dest / "run")
                self.assertEqual(result["codec_options"]["field_shape"], shape)
                dataset.unlink()
                target = dest / "restored.bin"
                recover(ROOT, dest / "run", target)
                raw = target.read_bytes()
                restored = [v for v, in struct.iter_unpack("<" + zfp.PACK_CODES[dtype], raw)]
                self.assertEqual(len(restored), rows)
                for report in result["performance"]["array"]["samples"][0]["read_ranges"]:
                    start, end = report["range"]
                    self.assertEqual(report["values"], restored[start:end])
                self.assertAlmostEqual(restored[-1], -0.5, delta=0.01)
                frame = (dest / "run/frame.bin").read_bytes()
                self.assertEqual(zfp.Array(ROOT).decode(frame).options["field_shape"], shape)
                wrong_shape = bytearray(frame)
                struct.pack_into("<Q", wrong_shape, zfp.ARRAY_HEADER.size + 1, shape[0] + 1)
                with self.assertRaisesRegex(ValueError, "field_shape"):
                    zfp.Array(ROOT).decode(bytes(wrong_shape))


class ZfpExpertTests(unittest.TestCase):
    def test_native_header_and_recovery(self):
        codec = zfp.Zfp(ROOT)
        params = {"minbits": 16, "maxbits": 128, "maxprec": 21, "minexp": -40}
        for dtype, fmt in zfp.PACK_CODES.items():
            with self.subTest(dtype=dtype):
                values = [i * i / 16 if fmt in "fd" else i * i for i in range(37)]
                raw = struct.pack("<" + fmt * len(values), *values)
                settings = params if fmt in "fd" else dict(params, maxbits=512, maxprec=64)
                frame = codec.encode(raw, dtype, len(values), 1, "expert", settings).data
                self.assertEqual(frame[:3], b"zfp")
                decoded, detected, count, mode, effective = zfp.decode(frame, ROOT)
                self.assertEqual((detected, count, mode, effective), (dtype, len(values), "expert", settings))
                if fmt in "fd":
                    self.assertEqual(decoded, raw)
                else:
                    recovered = [x for x, in struct.iter_unpack("<" + fmt, decoded)]
                    self.assertLessEqual(max(abs(x - y) for x, y in zip(values, recovered, strict=True)), 1)

    def test_table_and_explicit_shapes_recover_with_native_header(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            dataset = directory / "field.csv"
            values = [[(row - 13) / 16, (row % 7) / 4, (row * 7 % 11) / 8] for row in range(45)]
            dataset.write_text("x,y,z\n" + "\n".join(",".join(map(str, row)) for row in values))
            params = {"mode": "expert", "parameter": dict(minbits=16, maxbits=8192, maxprec=53, minexp=-60)}
            raw = b"".join(struct.pack("<3d", *row) for row in values)
            for dim, axes in ((2, [3, 45]), (3, [3, 3, 15]), (4, [3, 3, 3, 5])):
                with self.subTest(axes=axes):
                    config = directory / f"field-{dim}.json"
                    options = params if dim == 2 else dict(params, field_shape=axes)
                    doc = {"selection": 31, "params": options, "repetitions": 1,
                           "input": {"source": {"path": dataset.name, "format": "csv", "header": True,
                                                "dtype": "float64", "columns": ["x", "y", "z"]}}}
                    config.write_text(json.dumps(doc))
                    self.assertEqual(check(config, ROOT)["field_shape"], axes)
                    output = directory / f"run-{dim}"
                    record = run(ROOT, config, output)
                    frame = (output / "frame.bin").read_bytes()
                    self.assertEqual(frame[:3], b"zfp")
                    self.assertEqual(record["native_payload_bytes"], len(frame))
                    self.assertEqual(record["shape"], [45, 3])
                    self.assertEqual(record["codec_options"]["field_shape"], axes)
                    decoded = zfp.Zfp(ROOT).decode(frame)
                    self.assertEqual(decoded.options["field_shape"], tuple(axes))
                    self.assertEqual(decoded.data, raw)
            dataset.unlink()
            for dim in (2, 3, 4):
                target = directory / f"restored-{dim}.bin"
                self.assertEqual(recover(ROOT, directory / f"run-{dim}", target)["rows"], 45)
                self.assertEqual(target.read_bytes(), raw)

    @unittest.skipIf(len(os.sched_getaffinity(0)) < 2, "requires two CPUs")
    def test_openmp_expert_field_matches_serial(self):
        codec = zfp.Zfp(ROOT)
        shape = [5, 9, 3, 7]
        count = 5 * 9 * 3 * 7
        raw = struct.pack(f"<{count}f", *(float(i % 31) / 8 for i in range(count)))
        settings = dict(minbits=16, maxbits=768, maxprec=21, minexp=-40)
        serial = codec.encode(raw, "float32", count, 1, "expert", settings, field_shape=shape)
        parallel = codec.encode(raw, "float32", count, 1, "expert", settings, threads=2, chunk_size=2,
                                field_shape=shape)
        self.assertEqual(parallel.options["workers"], 2)
        self.assertEqual(parallel.data, serial.data)
        self.assertEqual(codec.decode(serial.data).data, codec.decode(parallel.data).data)

    def test_input_checks_use_native_blocks_and_header_limits(self):
        exponent = -1074
        params = {"mode": "expert", "parameter": dict(minbits=16, maxbits=128, maxprec=21, minexp=exponent)}
        tiny = 2.0 ** -1000
        with self.assertRaisesRegex(ValueError, "scale overflows"):
            zfp.options("float64", 1, params, struct.pack("<d", tiny), rows=1)
        # Contiguous rows contain samples from two different ZFP blocks along x.
        # The second block has a nonzero value but no value large enough to scale it safely.
        data = [1, 0, 0, 0, tiny] + [0] * 15
        with self.assertRaisesRegex(ValueError, r"scale overflows.*\(4, 0\)"):
            zfp.options("float64", 5, params, struct.pack("<20d", *data), rows=4)
        # In a 4x4 block the second row shares the first row's safe peak.
        safe = [1, 0, 0, 0, tiny] + [0] * 11
        self.assertEqual(zfp.options("float64", 4, params, struct.pack("<16d", *safe), rows=4)["field_shape"], [4, 4])
        with self.assertRaisesRegex(ValueError, "does not fit the native header"):
            zfp.options("float64", 1, params | {"field_shape": [4097, 1, 1, 1]}, rows=4097)
        with self.assertRaisesRegex(ValueError, "lossy header range"):
            zfp.options("float64", 1, params | {"parameter": dict(params["parameter"], maxprec=65)}, rows=1)


if __name__ == "__main__":
    unittest.main()
