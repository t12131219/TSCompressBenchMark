import json
import math
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import native
from basebench.runner.abba import Codec, options
from basebench.runner.execute import run, recover, check

ROOT = Path(__file__).resolve().parents[2]

class AbbaOperations(unittest.TestCase):
    def test_native_fill_rules(self):
        codec = Codec(ROOT, "42")
        data = struct.pack("<7d", float("nan"), 3, float("nan"), 7, 9, float("nan"), float("nan"))
        for method, expected in {
            "zero": [0,3,0,7,9,0,0], "mean": [19/3,3,19/3,7,9,19/3,19/3],
            "median": [7,3,7,7,9,7,7], "ffill": [0,3,3,7,9,9,9], "bfill": [3,3,7,7,9,0,0],
        }.items():
            with self.subTest(method=method):
                filled, measurement = codec.fill(data, 7, method)
                self.assertEqual(list(struct.unpack("<7d", filled)), expected)
                self.assertGreater(measurement.preparation.wall_ns, 0)
                self.assertGreater(measurement.output_copy.cpu_ns, 0)
                buffers = 2 if method in ("mean", "median") else 1
                self.assertEqual(measurement.workspace_bytes, buffers * len(data))
                self.assertEqual(measurement.copied_bytes, buffers * 3 * 8)

    def test_mean_preserves_source_reduction_order(self):
        data = struct.pack("<9d", 1e16, float("nan"), 1, 1, -1e16, 1, 1, 1, 1)
        for selection, expected in (("42", 0.5), ("43", 0.625)):
            with self.subTest(selection=selection):
                filled, _ = Codec(ROOT, selection).fill(data, 9, "mean")
                self.assertEqual(struct.unpack_from("<d", filled, 8)[0], expected)
                self.assertEqual(filled[:8] + filled[16:], data[:8] + data[16:])

    def test_csv_fill_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for catalog in ("codec-input-fixtures-v2", "codec-input-fixtures-v2-with-timestamp"):
                for method in ("mean", "median"):
                    with self.subTest(catalog=catalog, method=method):
                        doc = json.loads((ROOT/"examples"/f"fabba-{method}.json").read_text())
                        doc["input"]["fixture"]["manifest"] = str(ROOT/"datasets"/catalog/"manifest.json")
                        if "with-timestamp" in catalog: doc["input"]["time_axis"] = {"op":"drop"}
                        path = work/"config.json"; path.write_text(json.dumps(doc))
                        self.assertEqual(check(path, ROOT)["fillm"], method)
                        output = work/f"{catalog}-{method}"
                        record = run(ROOT, path, output)
                        self.assertEqual(record["quality"]["reference"], "native_filled_values")
                        self.assertGreater(record["quality"]["filled_values"], 0)
                        stages = record["performance"]["stages"]
                        stage = next(x for x in stages if x["name"] == "fabba_fillna")
                        self.assertEqual(stage["calls"], doc["repetitions"])
                        self.assertGreater(stage["cpu_ns"], 0)
                        size = stage["input_bytes"]
                        self.assertEqual(stage["allocated_bytes"], 2 * size)
                        self.assertEqual(stage["copied_bytes"], 2 * (size - 8 * record["quality"]["filled_values"]))
                        copied = next(x for x in stages if x["name"] == "fabba_fillna_copy_output")
                        self.assertEqual(copied["allocated_bytes"], size)
                        self.assertEqual(copied["copied_bytes"], size)
                        self.assertEqual(recover(ROOT, output, work/"out.bin")["rows"], 513)

    def test_fabba_partitioned_input_and_workers(self):
        codec = Codec(ROOT, "42")
        values = struct.pack("<8d", 100, 102, 104, 106, 108, 110, 112, 114)
        for params in ({"partition": 3}, {"partition_rate": 1.2}):
            settings = options("42", {**params, "native_threads": 2})
            coded = codec.encode(values, 8, settings)
            partitions = 3 if "partition" in params else 4
            self.assertEqual(coded.options["partitions"], partitions)
            self.assertIn(coded.options["encode_threads"], (1, 2))
            self.assertEqual(struct.unpack_from("<III3d", coded.data, 8),
                             (8, partitions, 2, 0.0, 1.0, 100.0))
            self.assertEqual(codec.decode(coded.data, 8).data, values)
        serial = options("42", {"partition": 3})
        self.assertEqual(codec.encode(values, 8, serial).data,
                         codec.encode(values, 8, {**serial, "native_threads": 2}).data)
        with self.assertRaisesRegex(ValueError, "choose partition or partition_rate"):
            options("42", {"partition": 3, "partition_rate": 1.2})

    def test_fabba_partition_boundaries(self):
        codec = Codec(ROOT, "42")
        raw = struct.pack("<513d", *range(513))
        settings = options("42", {"partition": 98, "alpha": 0.01})
        frame = codec.encode(raw, 513, settings).data
        rows, pieces, centers = struct.unpack_from("<III", frame, 8)
        self.assertEqual((rows, pieces), (513, 98))
        lengths = [length for length, _ in struct.iter_unpack("<dd", frame[44:44 + 16 * centers])]
        bits = frame[5]
        symbols = int.from_bytes(frame[44 + 16 * centers:], "little")
        self.assertEqual(sum(lengths[(symbols >> (j * bits)) & ((1 << bits) - 1)] for j in range(49)), 255)

    def test_fabba_partitioned_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = ROOT / "examples/fabba-partitioned.json"
            self.assertEqual(check(config, ROOT)["partitions"], 7)
            result = run(ROOT, config, work / "run")
            self.assertEqual(result["codec_options"]["partitions"], 7)
            self.assertEqual(result["codec_options"]["encode_threads"], 1)
            self.assertEqual(recover(ROOT, work / "run", work / "decoded.bin")["rows"], 513)

    def test_abba_incremental_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            output = work / "run"
            record = run(ROOT, ROOT / "examples/abba-incremental.json", output)
            settings = record["codec_options"]
            self.assertEqual(settings["clustering"]["method"], "incremental")
            self.assertTrue(settings["clustering"]["symmetric"])
            self.assertEqual(settings["min_k"], 2)
            self.assertEqual(recover(ROOT, output, work / "out.bin")["rows"], 128)

    def test_abba_incremental_symbol_order(self):
        codec = Codec(ROOT, "41")
        values = struct.pack("<6d", 0, 4, 3, 2, 5, 4)
        params = {"clustering": {"method": "incremental", "symmetric": False},
                  "max_len": 1, "dtol": 0.01}
        frame = codec.encode(values, 6, options("41", params)).data
        self.assertEqual(struct.unpack_from("<III", frame, 8), (6, 5, 3))
        self.assertEqual(frame[44 + 3 * 16:], bytes.fromhex("8100"))
        with self.assertRaisesRegex(RuntimeError, "ABBA encode"):
            codec.encode(values, 6, options("41", {**params, "min_k": 6}))

    def test_abba_incremental_endpoint_rounding_and_patches(self):
        codec = Codec(ROOT, "41")
        values = struct.pack("<8d", -10, 8, 5, 19, 86, -87, 72, 67)
        params = {"clustering": {"method": "incremental", "weighted": True},
                  "norm": 1, "max_len": 1}
        linear = codec.encode(values, 8, options("41", params)).data
        self.assertEqual(struct.unpack_from("<II", linear, 8), (8, 7))
        patches = codec.encode(values, 8, options("41", {**params, "reconstruction": "patches"})).data
        self.assertEqual(patches[:4], b"ABP1")
        self.assertEqual(patches[8:8 + len(linear)], linear)
        for frame in (linear, patches):
            self.assertEqual(len(codec.decode(frame, 8).data), len(values))

    def test_qabba_digitizer_centers_and_symbols(self):
        example = ROOT / "examples/qabba-sampled-kmeans.json"
        doc = json.loads(example.read_bytes())
        doc["input"]["fixture"]["manifest"] = str((example.parent / doc["input"]["fixture"]["manifest"]).resolve())
        expected = {
            "kmeans": ([(-128, -32768), (-128, 32767), (127, 14361)], "8880144551"),
            "sampled-kmeans": ([(-128, 32767), (-128, -32768), (127, -18267)], "2208144551"),
        }
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for method, (centers, symbols) in expected.items():
                with self.subTest(method=method):
                    doc["params"]["clustering"] = {"method": method, "symbols": 3, "seed": 7}
                    if method == "sampled-kmeans":
                        doc["params"]["clustering"]["sample_rate"] = 0.5
                    cfg = work / f"{method}.json"
                    cfg.write_text(json.dumps(doc))
                    output = work / method
                    record = run(ROOT, cfg, output)
                    self.assertEqual(record["codec_options"]["clustering"]["method"], method)
                    frame = (output / "frame.bin").read_bytes()
                    self.assertEqual(frame[:8], b"QAF1\x02\x02\x08\x10")
                    self.assertEqual(struct.unpack_from("<III", frame, 8), (72, 20, 3))
                    self.assertEqual(list(struct.iter_unpack("<bh", frame[76:85])), centers)
                    self.assertEqual(frame[85:], bytes.fromhex(symbols))

    def test_abba_ckmeans_axis_selection_and_symbol_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = work / "experiment.json"
            manifest = ROOT / "datasets/codec-input-fixtures-v2/manifest.json"
            for scl, expected_clusters in ((0, 12), ("inf", 8)):
                with self.subTest(scl=scl):
                    params = {"scl": scl, "tol": 0.2, "dtol": 0, "max_len": 11, "min_k": 2, "max_k": 12}
                    doc = {"selection": 41, "params": params, "repetitions": 1, "input": {
                        "fixture": {"manifest": str(manifest), "dataset": "float64-1var-clean-05mb.csv"},
                        "skip_rows": 1143, "max_rows": 513}}
                    frames = []
                    for explicit in (False, True):
                        if explicit:
                            params["clustering"] = {"method": "kmeans"}
                        config.write_text(json.dumps(doc))
                        output = work / f"{scl}-{explicit}"
                        result = run(ROOT, config, output)
                        frame = (output / "frame.bin").read_bytes()
                        _, symbols, clusters = struct.unpack_from("<III", frame, 8)
                        self.assertEqual((symbols, clusters), (75, expected_clusters))
                        bits = frame[5]
                        packed = int.from_bytes(frame[44 + 16 * clusters:], "little")
                        labels = [(packed >> (i * bits)) & ((1 << bits) - 1) for i in range(symbols)]
                        self.assertEqual(sorted(set(labels), key=lambda x: (-labels.count(x), labels.index(x))),
                                         list(range(clusters)))
                        restored = recover(ROOT, output, work / "restored.bin")
                        self.assertEqual(restored["rows"], result["quality"]["recovered_rows"])
                        frames.append(frame)
                    self.assertEqual(frames[0], frames[1])

    def test_abba_elkan_matches_reference_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = work / "experiment.json"
            doc = {"selection": 41, "repetitions": 1, "params": {
                "scl": 1.25, "tol": 0.2, "dtol": 0.18, "max_len": 11, "min_k": 2, "max_k": 12,
                "clustering": {"method": "kmeans", "seed": 0}}, "input": {
                "fixture": {"manifest": str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json"),
                            "dataset": "float64-1var-clean-05mb.csv"}, "skip_rows": 1143, "max_rows": 513}}
            config.write_text(json.dumps(doc))
            output = work / "run"
            result = run(ROOT, config, output)
            frame = (output / "frame.bin").read_bytes()
            _, count, centers = struct.unpack_from("<III", frame, 8)
            self.assertEqual((count, centers), (75, 9))
            bits = frame[5]
            encoded = int.from_bytes(frame[44 + centers * 16:], "little")
            symbols = "".join(chr(97 + ((encoded >> (i * bits)) & ((1 << bits) - 1))) for i in range(count))
            self.assertEqual(symbols, "cdaaaabeabhaaaaaceaacdabfabfabhabiabgaacgabgaaceabdabeabgaachaaaabfabdaacfc")
            self.assertEqual(recover(ROOT, output, work / "restored.bin")["rows"], result["quality"]["recovered_rows"])
            with self.assertRaisesRegex(ValueError, "seed"):
                options("41", {"clustering": {"method": "kmeans", "seed": 1 << 32}})

    def test_abba_normalization_is_excluded_from_codec_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            real_init = Codec.__init__

            def exercise(name, forward, reverse, config):
                elapsed = 0

                def clock():
                    nonlocal elapsed
                    elapsed += 10
                    return elapsed

                def init(codec, *args):
                    real_init(codec, *args)
                    for method, delay in (("_normalize", forward), ("_denormalize", reverse)):
                        def delayed(*args, fn=getattr(codec, method), delay=delay):
                            nonlocal elapsed
                            elapsed += delay
                            return fn(*args)
                        setattr(codec, method, delayed)

                target = work / name
                with (patch.object(Codec, "__init__", init),
                      patch.object(native.time, "perf_counter_ns", clock),
                      patch.object(native.time, "thread_time_ns", clock)):
                    record = run(ROOT, config, target)
                    recovered = recover(ROOT, target, target / "restored.bin")
                return record, recovered, (target / "frame.bin").read_bytes(), (target / "restored.bin").read_bytes()

            def stage(result, name):
                return next(x for x in result["performance"]["stages"] if x["name"] == name)

            for config in (ROOT / "examples/abba-incremental.json", ROOT / "examples/abba-patches.json"):
                with self.subTest(config=config.name):
                    base, recovery, frame, values = exercise(config.stem + "-base", 0, 0, config)
                    forward = stage(base, "abba_normalize")
                    reverse = stage(base, "abba_denormalize")
                    self.assertEqual(forward["allocated_bytes"], forward["output_bytes"] + 16)
                    self.assertEqual(forward["temporary_peak_bytes"], forward["allocated_bytes"])
                    self.assertEqual(reverse["allocated_bytes"], 0)
                    self.assertEqual(reverse["temporary_peak_bytes"], 0)
                    self.assertEqual(reverse["input_bytes"], len(values))
                    self.assertFalse(forward["in_place"])
                    self.assertTrue(reverse["in_place"])
                    self.assertEqual(forward["copied_bytes"], 0)
                    self.assertEqual(reverse["copied_bytes"], 0)
                    for direction, extra in (("forward", (1000, 0)), ("reverse", (0, 1000))):
                        changed, restored, new_frame, new_values = exercise(config.stem + direction, *extra, config)
                        self.assertEqual((new_frame, new_values), (frame, values))
                        for key in ("encode_ns_median", "decode_ns_median", "encode_cpu_ns_median", "decode_cpu_ns_median",
                                    "encode_bytes_per_second", "decode_bytes_per_second"):
                            self.assertEqual(changed[key], base[key])
                        for before, delay in zip((forward, reverse), extra, strict=True):
                            after = stage(changed, before["name"])
                            for key in ("wall_ns", "cpu_ns"):
                                self.assertEqual(after[key] - before[key], delay)
                        for key, delay in zip(("encode_window_ns_median", "decode_frame_ns_median"), extra, strict=True):
                            self.assertEqual(changed["performance"][key] - base["performance"][key], delay)
                        self.assertEqual(stage(restored, "abba_denormalize")["wall_ns"] -
                                         stage(recovery, "abba_denormalize")["wall_ns"], extra[1])

    def test_symbol_recovery_preserves_quantized_duration(self):
        for selection, algorithm in (("41", 0), ("42", 1)):
            with self.subTest(selection=selection):
                frame = struct.pack("<4s4BIII5d", b"ABF1", algorithm, 0, 8, 16,
                                    5, 2, 1, 0, 1, 10, 1.5, 4)
                decoded = Codec(ROOT, selection).decode(frame, 5)
                self.assertEqual(decoded.data, struct.pack("<4d", 10, 12, 14, 18))
                self.assertEqual(decoded.buffer_bytes, 4 * 8)

    def test_patch_model_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("abba", "fabba"):
                with self.subTest(name=name):
                    cfg = ROOT/"examples"/(name+"-patches.json")
                    rec = run(ROOT,cfg,work/name)
                    frame = (work/name/"frame.bin").read_bytes()
                    self.assertEqual(frame[:4], b"ABP1")
                    recovered = recover(ROOT, work/name, work/(name+".bin"))
                    self.assertEqual(recovered["rows"], rec["quality"]["recovered_rows"])
                    self.assertEqual(recovered["bytes"], recovered["rows"]*8)
                    self.assertGreater(len(frame), struct.unpack_from("<I",frame,4)[0])

    def test_qabba_fill_preserves_missing_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / "series.csv"
            source.write_text("value\nnan\n0\n0\n0\n0\n")
            config = work / "config.json"
            config.write_text(json.dumps({"selection": 43, "repetitions": 2, "params": {"fill_value": "zero"},
                "input": {"source": {"path": source.name, "format": "csv", "header": True,
                                     "dtype": "float64", "columns": ["value"], "missing": {"kind": "nan"}}}}))
            output = work / "run"
            record = run(ROOT, config, output)
            stage = next(s for s in record["performance"]["stages"] if s["name"] == "qabba_fill")
            self.assertEqual((stage["scope"], stage["direction"], stage["calls"]), ("adapter", "forward", 2))
            self.assertEqual((stage["input_bytes"], stage["output_bytes"]), (40, 40))
            self.assertEqual((stage["temporary_peak_bytes"], stage["copied_bytes"]), (40, 32))
            copy = next(s for s in record["performance"]["stages"] if s["name"] == "qabba_fill_copy_output")
            self.assertEqual((copy["allocated_bytes"], copy["copied_bytes"]), (40, 40))
            self.assertGreater(stage["cpu_ns"], 0)
            self.assertEqual(record["quality"]["filled_values"], 1)
            self.assertEqual(record["quality"]["comparison"], "missing_initial_value")
            target = work / "restored.bin"
            self.assertEqual(recover(ROOT, output, target)["rows"], 5)
            self.assertTrue(all(math.isnan(x) for x, in struct.iter_unpack("<d", target.read_bytes())))

    def test_qabba_frame_signature_controls_reconstruction(self):
        codec = Codec(ROOT, "43")
        values = struct.pack("<4d", 0, 1, 2, 3)
        frame = codec.encode(values, 4, options("43", {})).data
        self.assertEqual(frame[:4], b"QAF1")
        self.assertEqual(codec.decode(frame, 4).data, values)
        for magic in (b"ABF1", b"ABF2"):
            with self.subTest(magic=magic), self.assertRaisesRegex(RuntimeError, "QABBA decode"):
                codec.decode(magic + frame[4:], 4)

    def test_qabba_byte_symbols(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            fixed = work/"fixed"
            run(ROOT, ROOT/"examples/qabba-f64.json", fixed)
            recover(ROOT, fixed, work/"fixed.bin")
            for mode in ("zlib", "gzip", "bz2", "lzma", "zstd"):
                with self.subTest(mode=mode):
                    rec = run(ROOT, ROOT/"examples"/("qabba-symbol-"+mode+".json"), work/mode)
                    self.assertEqual((work/mode/"frame.bin").read_bytes()[:4], b"QSB1")
                    report = recover(ROOT, work/mode, work/(mode+".bin"))
                    framing, native, labels, copied = report['performance']['stages']
                    self.assertEqual([s['name'] for s in (framing, native, labels, copied)],
                                     ['qabba_symbol_frame_unpack', 'codec_decode', 'qabba_symbol_id_restore',
                                      'copy_decoded_values'])
                    self.assertEqual(framing['input_bytes'] - framing['output_bytes'], 9)
                    self.assertEqual([c['name'] for c in native['components']],
                                     ['qabba_decode_symbol_bytes', 'qabba_decode_model'])
                    self.assertEqual(sum(c['wall_ns'] for c in native['components']), native['wall_ns'])
                    self.assertEqual(labels['output_bytes'], native['components'][1]['input_bytes'])
                    self.assertEqual(copied['copied_bytes'], report['bytes'])
                    self.assertEqual((work/(mode+".bin")).read_bytes(), (work/"fixed.bin").read_bytes())
                    self.assertGreater(rec["codec_options"]["symbol_payload_bytes"], 0)
                    stages = {s['name']: s for s in rec['performance']['stages']}
                    native_payload = rec['codec_options']['symbol_payload_bytes']
                    model_bytes = rec['codec_options']['symbol_model_bytes']
                    packed = stages['qabba_symbol_frame_pack']
                    self.assertEqual(packed['input_bytes'], model_bytes + native_payload)
                    self.assertEqual(packed['output_bytes'], rec['payload_bytes'])
                    self.assertEqual(packed['allocated_bytes'], rec['payload_bytes'] + 9)
                    self.assertEqual(packed['copied_bytes'], rec['payload_bytes'])
                    self.assertEqual(stages['qabba_copy_encoded_symbols']['copied_bytes'], native_payload)
                    self.assertEqual(stages['qabba_symbol_ids']['output_bytes'], rec['codec_options']['symbol_raw_bytes'])
                    self.assertEqual(stages['qabba_symbol_ids']['copied_bytes'], 0)
                    self.assertEqual(labels['copied_bytes'], model_bytes)
                    for step in (framing, labels, copied):
                        for key in ('input_bytes', 'output_bytes', 'allocated_bytes', 'copied_bytes', 'scope'):
                            self.assertEqual(stages[step['name']][key], step[key])

    def test_qabba_symbol_mapping_is_excluded_from_codec_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            real_init = Codec.__init__

            def run_with_delay(delay):
                elapsed = 0

                def clock():
                    nonlocal elapsed
                    elapsed += 10
                    return elapsed

                def init(codec, *args):
                    real_init(codec, *args)
                    for name in ('_symbol_ids', '_symbol_restore'):
                        def delayed(*args, fn=getattr(codec, name)):
                            nonlocal elapsed
                            elapsed += delay
                            return fn(*args)
                        setattr(codec, name, delayed)

                case = work / str(delay)
                with (patch.object(Codec, '__init__', init),
                      patch.object(native.time, 'perf_counter_ns', clock),
                      patch.object(native.time, 'thread_time_ns', clock)):
                    record = run(ROOT, ROOT / 'examples/qabba-symbol-zlib.json', case)
                return record, (case / 'frame.bin').read_bytes()

            fast, fast_frame = run_with_delay(0)
            slow, slow_frame = run_with_delay(1000)
            self.assertEqual(fast_frame, slow_frame)
            for key in ('encode_ns_median', 'decode_ns_median', 'encode_cpu_ns_median', 'decode_cpu_ns_median',
                        'encode_bytes_per_second', 'decode_bytes_per_second'):
                self.assertEqual(fast[key], slow[key])
            by_stage = lambda rec: {s['name']: s for s in rec['performance']['stages']}
            before, after = by_stage(fast), by_stage(slow)
            for stage in ('qabba_symbol_ids', 'qabba_symbol_id_restore'):
                for clock_name in ('wall_ns', 'cpu_ns'):
                    self.assertEqual(after[stage][clock_name] - before[stage][clock_name], 1000)
