import csv
from itertools import islice
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner.execute import check, prepare, recover, run
from basebench.runner.series import CODECS
from basebench.runner import cameo, native

ROOT = Path(__file__).resolve().parents[2]


class NativeSeriesTests(unittest.TestCase):
    def test_registered_variants(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            for selection, name in CODECS.items():
                with self.subTest(selection=selection):
                    path = ROOT / "examples" / f"{name.lower()}-f64.json"
                    info = check(path, ROOT)
                    self.assertEqual(info["shape"], (128, 1))
                    result = run(ROOT, path, directory / selection)
                    restored = recover(ROOT, directory / selection, directory / f"{selection}.f64")
                    self.assertEqual(restored["rows"], 72 if selection == "43" else 128)
                    self.assertEqual(restored["bytes"], restored["rows"] * 8)
                    self.assertGreater(result["encode_cpu_ns_median"], 0)
                    self.assertGreater(result["decode_cpu_ns_median"], 0)
                    if selection == "43":
                        self.assertEqual(result["codec_options"]["format"], "QAF1")
                        self.assertEqual(result["quality"]["comparison"], "different_sample_count")
                        self.assertEqual(result["quality"]["compared_values"], 0)
                    else:
                        self.assertEqual(result["quality"]["compared_values"], 128)
                    self.assertEqual(result["payload_bytes"], (directory / selection / "frame.bin").stat().st_size)
                    self.assertEqual(result["codec_options"]["native_threads"], 2 if selection in {"46", "47"} else 1)

    def test_encoded_frame_copy_is_excluded_from_codec_time(self):
        cases = (('abba-patches', 'abba_copy_encoded_frame'),
                 ('fabba-partitioned', 'abba_copy_encoded_frame'),
                 ('dct-f32', 'cof_copy_encoded_frame'),
                 ('vw-f64', 'cof_copy_encoded_frame'))
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for name, stage_name in cases:
                with self.subTest(name=name):
                    path = ROOT / 'examples' / (name + '.json')
                    original = native.C.string_at

                    def run_with_copy_delay(delay):
                        elapsed = 0

                        def clock():
                            nonlocal elapsed
                            elapsed += 10
                            return elapsed

                        def copy(*args):
                            nonlocal elapsed
                            elapsed += delay
                            return original(*args)

                        output = work / f'{name}-{delay}'
                        with (patch.object(native.time, 'perf_counter_ns', clock),
                              patch.object(native.C, 'string_at', copy)):
                            record = run(ROOT, path, output)
                        stages = {s['name']: s for s in record['performance']['stages']}
                        return record, stages[stage_name], (output / 'frame.bin').read_bytes()

                    base, before, original_frame = run_with_copy_delay(0)
                    slow, after, frame = run_with_copy_delay(1000)
                    self.assertEqual(frame, original_frame)
                    self.assertEqual(slow['encode_ns_median'], base['encode_ns_median'])
                    self.assertEqual(after['wall_ns'] - before['wall_ns'], 1000)
                    self.assertEqual(after['scope'], 'framing')
                    for key in ('copied_bytes', 'allocated_bytes', 'input_bytes', 'output_bytes'):
                        self.assertEqual(after[key], len(frame))

    def test_cameo_fg_preserves_the_working_model_across_thread_counts(self):
        cases = [(46, "cameo-fg", 29, 142, "-0x1.4b2123d17c240p+1"),
                 (47, "cameo-fg-agg", 32, 95, "0x1.6839d418343a6p+2")]
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for selection, name, count, index, expected in cases:
                with self.subTest(selection=selection):
                    example = json.loads((ROOT / "examples" / f"{name}-f64.json").read_text())
                    example["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
                    example["input"].update(skip_rows=97, max_rows=256)
                    example["params"].update(lags=12, hops=4)
                    if selection == 47:
                        example["params"]["kappa"] = 8
                    config = work / "case.json"
                    frames = []
                    for threads in (1, 2):
                        example["params"]["native_threads"] = threads
                        config.write_text(json.dumps(example))
                        case = work / f"{name}-{threads}"
                        result = run(ROOT, config, case)
                        self.assertEqual(result["codec_options"]["max_team_threads"], threads)
                        self.assertEqual(result["codec_options"]["parallel_tasks"] > 0, threads > 1)
                        frames.append((case / "frame.bin").read_bytes())
                    self.assertEqual(*frames)
                    self.assertEqual(frames[0][:6], b"CAM1" + bytes((selection - 44, 0)))
                    self.assertEqual(struct.unpack_from("<II", frames[0], 8), (256, count))
                    output = work / f"{name}.f64"
                    result = self.cli("recover", "--run", case, "--output", output)
                    self.assertEqual(result["rows"], 256)
                    self.assertEqual(struct.unpack_from("<d", output.read_bytes(), index * 8)[0],
                                     float.fromhex(expected))

    def test_cameo_framing_has_separate_time_and_buffers(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for rows in (128, 1):
                with self.subTest(rows=rows):
                    example = json.loads((ROOT / "examples/cameo-f64.json").read_text())
                    example["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
                    example["input"]["max_rows"] = rows
                    config = work / f"{rows}.json"
                    config.write_text(json.dumps(example))

                    def timed_case(delay):
                        elapsed = 0
                        real_init = cameo.Codec.__init__

                        def init(codec, *args):
                            real_init(codec, *args)
                            for name in ("_pack", "_unpack"):
                                def delayed(*args, fn=getattr(codec, name)):
                                    nonlocal elapsed
                                    elapsed += delay
                                    return fn(*args)
                                setattr(codec, name, delayed)

                        def clock():
                            nonlocal elapsed
                            elapsed += 10
                            return elapsed

                        case = work / f"{rows}-{delay}"
                        output = case.with_suffix(".f64")
                        with patch.object(cameo.Codec, "__init__", init), patch.object(native.time, "perf_counter_ns", clock), \
                                patch.object(native.time, "thread_time_ns", clock):
                            result = run(ROOT, config, case)
                            recovered = recover(ROOT, case, output)
                        return result, recovered, (case / "frame.bin").read_bytes(), output.read_bytes()

                    base, _, base_frame, base_values = timed_case(0)
                    slow, recovered, frame, values = timed_case(1000)
                    self.assertEqual((base_frame, base_values), (frame, values))
                    self.assertEqual(frame[5], rows == 1)
                    for key in ("encode_ns_median", "decode_ns_median", "encode_cpu_ns_median", "decode_cpu_ns_median"):
                        self.assertEqual(base[key], slow[key])
                    stages = {stage["name"]: stage for stage in slow["performance"]["stages"]}
                    earlier = {stage["name"]: stage for stage in base["performance"]["stages"]}
                    recovery_stages = {stage["name"]: stage for stage in recovered["performance"]["stages"]}
                    for name in ("cameo_frame_pack", "cameo_frame_unpack"):
                        for clock_name in ("wall_ns", "cpu_ns"):
                            self.assertEqual(stages[name][clock_name] - earlier[name][clock_name], 1000)
                    self.assertEqual(stages["cameo_frame_pack"]["allocated_bytes"], 24 + 9 * rows)
                    self.assertEqual(stages["cameo_copy_encoded_frame"]["copied_bytes"], len(frame))
                    model_bytes = struct.unpack_from("<I", frame, 12)[0] * (8 if rows == 1 else 12)
                    self.assertEqual(stages["cameo_frame_unpack"]["allocated_bytes"], model_bytes)
                    for name in ("cameo_frame_unpack", "codec_decode", "copy_decoded_values"):
                        for key in ("scope", "input_bytes", "output_bytes", "allocated_bytes"):
                            self.assertEqual(stages[name][key], recovery_stages[name][key])
                    if rows == 1:
                        self.assertEqual(stages["codec_decode"]["calls"], 0)
                        self.assertIsNone(slow["decode_bytes_per_second"])
                    else:
                        self.assertEqual(stages["codec_decode"]["input_bytes"], model_bytes)
                        self.assertGreater(slow["decode_bytes_per_second"], 0)

    def test_cameo_agg_preserves_rows_after_complete_groups(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            example = json.loads((ROOT / "examples/cameo-fg-agg-f64.json").read_text())
            manifest = ROOT / "datasets/codec-input-fixtures-v2/manifest.json"
            example["input"]["fixture"]["manifest"] = str(manifest)
            example["input"].update(skip_rows=97, max_rows=259)
            example["params"].update(lags=12, hops=4, kappa=8)
            config = work / "case.json"
            config.write_text(json.dumps(example))
            case = work / "run"
            result = run(ROOT, config, case)
            self.assertLess(result["payload_bytes"], 259 * 8)
            output = work / "restored.f64"
            self.assertEqual(recover(ROOT, case, output)["rows"], 259)
            self.assertEqual(output.read_bytes()[-24:], prepare(config)[1].values[-24:])

    def test_tp_preserves_the_working_series_values(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            case = work / "tp"
            result = run(ROOT, ROOT / "examples/tp-f64.json", case)
            restored = self.cli("recover", "--run", case, "--output", work / "restored.bin")
            frame = (case / "frame.bin").read_bytes()
            values = (work / "restored.bin").read_bytes()
            self.assertEqual(frame[:6], b"COF1\x02\x01")
            self.assertEqual(struct.unpack_from("<II", frame, 8), (128, 27))
            self.assertEqual(restored["rows"], 128)
            self.assertEqual(result["quality"]["compared_values"], 128)
            self.assertEqual(struct.unpack_from("<d", values, 7 * 8)[0],
                             float.fromhex("0x1.012b1c1a2e208p+6"))

    def test_tp_scores_first_turn_after_multiple_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            example = ROOT / "examples/tp-f64.json"
            config = work / "tp.json"
            doc = json.loads(example.read_text())
            doc["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            doc.update(params=dict(kappa=16, lags=12, acf_threshold=.02), repetitions=1)
            for start, kept in ((11, 20), (16, 20), (28, 22)):
                with self.subTest(start=start):
                    doc["input"].update(skip_rows=start, max_rows=161)
                    config.write_text(json.dumps(doc))
                    case = work / f"tp-{start}"
                    run(ROOT, config, case)
                    frame = (case / "frame.bin").read_bytes()
                    self.assertEqual(frame[:6], b"COF1\x02\x01")
                    self.assertEqual(struct.unpack_from("<II", frame, 8), (160, kept))
                    output = work / f"tp-{start}.bin"
                    self.assertEqual(self.cli("recover", "--run", case, "--output", output)["rows"], 160)
                    values = output.read_bytes()
                    expected = prepare(config)[1].values
                    self.assertEqual((values[:8], values[-8:]), (expected[:8], expected[159*8:160*8]))

    def test_line_simplification_uses_and_measures_the_complete_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            cases = (("vw", 16, 128), ("pip", 17, 128), ("tp", 27, 128), ("swab", 20, 112))
            for name, kept, restored_rows in cases:
                with self.subTest(codec=name):
                    example = json.loads((ROOT / f"examples/{name}-f64.json").read_text())
                    example["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
                    example.update(repetitions=1)
                    example["params"] = dict(kappa=16, lags=12, acf_threshold=.008, swab_error=1.5)
                    config = work / f"{name}.json"
                    runs = {}
                    for suffix, rows, kappa in (("trimmed", 129, 16), ("aligned", 128, 16), ("disabled", 128, 0)):
                        example["input"]["max_rows"] = rows
                        example["params"]["kappa"] = kappa
                        config.write_text(json.dumps(example))
                        case = work / f"{name}-{suffix}"
                        result = run(ROOT, config, case)
                        self.assertEqual(result["native_input_bytes"], 128 * 8)
                        stages = {stage["name"]: stage for stage in result["performance"]["stages"]}
                        runs[suffix] = (case / "frame.bin").read_bytes()
                        if suffix != "trimmed":
                            self.assertNotIn(cameo.LINE_PREFIX, stages)
                            continue
                        stage = stages[cameo.LINE_PREFIX]
                        self.assertEqual(stage["scope"], "adapter")
                        self.assertGreater(stage["wall_ns"], 0)
                        self.assertGreater(stage["cpu_ns"], 0)
                        for key, expected in (("input_bytes", 129), ("output_bytes", 128),
                                              ("allocated_bytes", 128), ("copied_bytes", 128)):
                            self.assertEqual(stage[key], expected * 8)
                        self.assertEqual(result["encode_ns_median"], stages["codec_encode"]["wall_ns"])
                        quality = result["quality"]
                        self.assertEqual((quality["input_rows"], quality["codec_input_rows"],
                                          quality["discarded_input_rows"], quality["recovered_rows"]),
                                         (129, 128, 1, restored_rows))
                        self.assertEqual(quality["compared_values"], 0 if name == "swab" else 128)
                        config.unlink()
                        output = work / f"{name}.bin"
                        recovered = self.cli("recover", "--run", case, "--output", output)
                        self.assertEqual(recovered["rows"], restored_rows)
                        self.assertEqual(output.stat().st_size, restored_rows * 8)
                    self.assertEqual(runs["trimmed"], runs["aligned"])
                    self.assertEqual(runs["trimmed"], runs["disabled"])
                    self.assertEqual(struct.unpack_from("<II", runs["trimmed"], 8), (128, kept))
                    example["params"]["kappa"] = 256
                    config.write_text(json.dumps(example))
                    with self.assertRaisesRegex(ValueError, "no complete group"):
                        check(config, ROOT)

    def test_sip_uses_the_line_simplification_prefix(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "sip.json"
            example = json.loads((ROOT / "examples/cameo-sip-kappa.json").read_text())
            example["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            example["repetitions"] = 1
            frames = []
            for rows, kappa in ((143, 32), (128, 32), (128, 0), (128, None)):
                with self.subTest(rows=rows, kappa=kappa):
                    example["input"]["max_rows"] = rows
                    if kappa is None:
                        del example["params"]["kappa"]
                    else:
                        example["params"]["kappa"] = kappa
                    config.write_text(json.dumps(example))
                    case = work / f"sip-{rows}-{kappa}"
                    result = run(ROOT, config, case)
                    frames.append((case / "frame.bin").read_bytes())
                    self.assertEqual(frames[-1][:5], b"CAM1\x00")
                    self.assertEqual(struct.unpack_from("<I", frames[-1], 8)[0], 128)
                    self.assertEqual(result["quality"]["compared_values"], 128)
                    stages = {stage["name"]: stage for stage in result["performance"]["stages"]}
                    if rows == 128:
                        self.assertNotIn(cameo.LINE_PREFIX, stages)
                        continue
                    self.assertEqual(result["native_input_bytes"], 128 * 8)
                    stage = stages[cameo.LINE_PREFIX]
                    self.assertEqual(stage["scope"], "adapter")
                    self.assertGreater(stage["wall_ns"], 0)
                    self.assertGreater(stage["cpu_ns"], 0)
                    self.assertEqual(stage["input_bytes"], 143 * 8)
                    for key in ("output_bytes", "copied_bytes", "allocated_bytes"):
                        self.assertEqual(stage[key], 128 * 8)
                    self.assertEqual(result["quality"]["discarded_input_rows"], 15)
                    self.assertEqual(result["encode_ns_median"], stages["codec_encode"]["wall_ns"])
                    config.unlink()
                    decoded = self.cli("recover", "--run", case, "--output", work / "sip.bin")
                    self.assertEqual(decoded["rows"], 128)
                    self.assertEqual(decoded["bytes"], 128 * 8)
            self.assertTrue(all(frame == frames[0] for frame in frames))
            example["params"]["kappa"] = 256
            config.write_text(json.dumps(example))
            with self.assertRaisesRegex(ValueError, "no complete group"):
                check(config, ROOT)
            example["selection"] = 46
            config.write_text(json.dumps(example))
            with self.assertRaisesRegex(ValueError, "not supported by CAMEO-FG"):
                check(config, ROOT)

    def test_vw_and_pip_preserve_working_values_in_dense_models(self):
        data = ROOT / "datasets/Forecast_TS/ETTh1.csv"
        with data.open(newline="") as stream:
            values = [float(row["OT"]) for row in islice(csv.DictReader(stream), 128)]
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            for selection in (48, 49):
                with self.subTest(selection=selection):
                    config = work / f"{selection}.json"
                    config.write_text(json.dumps({"selection": selection, "repetitions": 1,
                        "input": {"source": {"path": str(data), "format": "csv", "dtype": "float64",
                                             "header": True, "columns": ["OT"]}, "max_rows": 128},
                        "params": {"lags": 12, "acf_threshold": 1e-12}}))
                    case = work / str(selection)
                    result = run(ROOT, config, case)
                    frame = (case / "frame.bin").read_bytes()
                    self.assertEqual(frame[:6], b"COF1" + bytes((selection - 48, 0)))
                    self.assertEqual(struct.unpack_from("<II", frame, 8), (128, 128))
                    working_values = struct.unpack_from("<128d", frame, 32)
                    changed = [i for i, (before, after) in enumerate(zip(values, working_values)) if before != after]
                    self.assertEqual(len(changed), 1)
                    i, = changed
                    self.assertEqual(working_values[i], values[i - 1] + (values[i + 1] - values[i - 1]) / 2)
                    self.assertFalse(result["quality"]["bitwise_exact"])
                    out = work / f"{selection}.bin"
                    self.cli("recover", "--run", case, "--output", out)
                    self.assertEqual(out.read_bytes(), frame[32:])

    def test_swab_recovers_to_the_last_retained_row(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            config = work / "swab.json"
            params = {"swab_error": 1.5}
            example = json.loads((ROOT / "examples/swab-f64.json").read_text())
            example["params"] = params
            example["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            config.write_text(json.dumps(example))
            case = work / "swab"
            result = run(ROOT, config, case)
            output = work / "restored.bin"
            recovered = self.cli("recover", "--run", case, "--output", output)
            frame = (case / "frame.bin").read_bytes()
            self.assertEqual(frame[:6], b"COF1\x03\x01")
            self.assertEqual(struct.unpack_from("<II", frame, 8), (128, 20))
            self.assertEqual(recovered["rows"], 112)
            self.assertEqual(output.stat().st_size, 112 * 8)
            self.assertEqual(output.read_bytes()[-8:], frame[-8:])
            quality = result["quality"]
            self.assertEqual(quality["input_rows"], 128)
            self.assertEqual(quality["recovered_rows"], 112)
            self.assertEqual(quality["comparison"], "different_sample_count")
            self.assertEqual(quality["compared_values"], 0)
            self.assertIsNone(quality["max_abs_error"])

    def test_bottom_up_preserves_the_window_endpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            example = ROOT / "examples/swab-bottom-up.json"
            result = run(ROOT, example, work / "run")
            frame = (work / "run/frame.bin").read_bytes()
            self.assertEqual(frame[:6], b"COF1\x06\x01")
            self.assertEqual(struct.unpack_from("<I", frame, 8)[0], 129)
            self.assertEqual(result["codec_options"]["operation"], "bottom_up")
            self.assertEqual(result["quality"]["compared_values"], 129)
            out = work / "values.bin"
            restored = self.cli("recover", "--run", work / "run", "--output", out)
            self.assertEqual(restored["rows"], 129)
            self.assertEqual(out.read_bytes()[-8:], frame[-8:])

            doc = json.loads(example.read_text())
            doc["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            doc["params"]["swab_error"] = 0
            config = work / "zero.json"
            config.write_text(json.dumps(doc))
            exact = run(ROOT, config, work / "zero")
            self.assertTrue(exact["quality"]["bitwise_exact"])
            self.assertEqual((work / "zero/frame.bin").read_bytes()[:6], b"COF1\x06\x00")

    def test_train_and_recover_without_codebook(self):
        with tempfile.TemporaryDirectory() as directory:
            directory = Path(directory)
            source = json.loads((ROOT / "examples/qabba-f64.json").read_text())
            source["input"]["fixture"]["manifest"] = str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json")
            source["training"] = {"method": "kmeans", "symbols": 3, "seed": 17}
            train_path = directory / "train.json"
            train_path.write_text(json.dumps(source))
            model_dir = directory / "fit"
            fitted = self.cli("train", "--config", train_path, "--output", model_dir)
            book = model_dir / "model.bin"
            self.assertEqual(fitted["format"], "QCB2")
            self.assertEqual(fitted["model_bytes"], book.stat().st_size)
            self.assertTrue(book.read_bytes().startswith(b"QCB2"))
            source.pop("training")
            source["input"]["skip_rows"] = 128
            source["params"] = {"model": "fit/model.bin"}
            run_path = directory / "run.json"
            run_path.write_text(json.dumps(source))
            inspected = self.cli("check", "--config", run_path)
            encoded = self.cli("run", "--config", run_path, "--output", directory / "qab")
            self.assertEqual(inspected["input_assessment"], encoded["input_assessment"])
            stages = {stage["name"]: stage for stage in encoded["performance"]["stages"]}
            self.assertEqual(stages["model_read"]["allocated_bytes"], book.stat().st_size)
            self.assertEqual(stages["model_load"]["direction"], "forward")
            book.unlink()
            restored = self.cli("recover", "--run", directory / "qab", "--output", directory / "restored.bin")
            self.assertEqual(restored["rows"], 328)
            self.assertEqual(restored["bytes"], 328 * 8)

    def cli(self, *args):
        result = subprocess.run([sys.executable, "-B", "-m", "basebench", *map(str, args)], cwd=ROOT,
                                check=True, capture_output=True, text=True)
        return json.loads(result.stdout)
