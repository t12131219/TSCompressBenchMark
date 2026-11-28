import ctypes as C
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import corad, hire, series
from basebench.runner.execute import check, prepare, recover, run

ROOT = Path(__file__).resolve().parents[2]


def config(name, path):
    example = ROOT / "examples" / (name + ".json")
    doc = json.loads(example.read_text())
    fixture = doc["input"]["fixture"]
    fixture["manifest"] = str((example.parent / fixture["manifest"]).resolve())
    path.write_text(json.dumps(doc))
    return doc


class TableModels(unittest.TestCase):
    def test_hire_reuses_one_frame_for_ordered_decode_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for selection, columns in ((81, 1), (82, 4)):
                with self.subTest(selection=selection):
                    cfg = work / f"{selection}.json"
                    doc = config("hire-layers", cfg)
                    doc["selection"] = selection
                    doc["execution"] = {"backend": "x86-64-v3"}
                    doc["input"]["fixture"]["dataset"] = f"float64-{columns}var-clean-05mb.csv"
                    threads = min(2, len(os.sched_getaffinity(0)))
                    doc["params"]["decode_threads"] = threads
                    requests = [0, 0.001, 0.01, 0.05, 0.1, 1.0]
                    doc["params"]["decode_requests"] = requests
                    cfg.write_text(json.dumps(doc))
                    info = check(cfg, ROOT)
                    self.assertEqual(info["execution"]["native_threads"], threads)
                    self.assertEqual(info["execution"]["backend"], "x86-64-v3")
                    output = work / str(selection)
                    rec = run(ROOT, cfg, output)
                    layers = rec["performance"]["hire_layers"]
                    self.assertEqual([x["request"] for x in layers], requests)
                    self.assertEqual(layers[0]["decode_ns_median"], rec["decode_ns_median"])
                    self.assertEqual(layers[0]["samples"][-1]["quality"], rec["quality"])
                    stages = {stage["name"]: stage for stage in rec["performance"]["stages"]}
                    forward, reverse = stages["hire_normalize"], stages["hire_denormalize"]
                    size = 513 * columns * 8
                    copied = stages["copy_decoded_values"]
                    self.assertEqual(copied["copied_bytes"], size)
                    self.assertFalse(copied["in_place"])
                    for layer in layers:
                        for sample in layer["samples"]:
                            copy = sample["output_copy"]
                            self.assertEqual((copy["copied_bytes"], copy["temporary_peak_bytes"]), (size, size))
                    self.assertEqual(forward["input_bytes"], 513 * columns * 8)
                    self.assertEqual(forward["output_bytes"], 512 * columns * 8)
                    self.assertEqual(stages["codec_encode"]["input_bytes"], forward["output_bytes"])
                    self.assertEqual(stages["codec_decode"]["output_bytes"], 512 * columns * 8)
                    self.assertGreaterEqual(forward["temporary_peak_bytes"], forward["output_bytes"])
                    self.assertGreater(forward["cpu_ns"], 0)
                    self.assertIs(reverse["in_place"], selection == 81)
                    self.assertEqual(reverse["allocated_bytes"], 0 if selection == 81 else 513 * columns * 8)
                    self.assertEqual(reverse["output_bytes"], 513 * columns * 8)
                    self.assertEqual(reverse["calls"], doc["repetitions"])
                    wire = (output / "frame.bin").read_bytes()
                    original = prepare(cfg)[1].values
                    codec = hire.Codec(ROOT, str(selection))
                    for layer in layers:
                        decoded, _ = codec.decode(wire, 513, columns, info, request=layer["request"])
                        self.assertEqual(len(layer["samples"]), doc["repetitions"])
                        for sample in layer["samples"]:
                            self.assertEqual(sample["execution"]["requested_threads"], threads)
                            self.assertEqual(sample["quality"], series.quality(original, decoded.data))
                            self.assertGreater(sample["wall_ns"], 0)
                            self.assertGreater(sample["inverse_normalization"]["wall_ns"], 0)
                            self.assertEqual(sample["inverse_normalization"]["input_bytes"], 512 * columns * 8)
                    destination = work / "restored.bin"
                    receipt = recover(ROOT, output, destination)
                    reverse_stages = {step["name"]: step for step in receipt["performance"]["stages"]}
                    self.assertEqual(reverse_stages["codec_decode"]["output_bytes"], 512 * columns * 8)
                    self.assertEqual(reverse_stages["hire_denormalize"]["output_bytes"], size)
                    self.assertEqual(destination.read_bytes(), codec.decode(wire, 513, columns, info)[0].data)
                    for request in (0.001, 0.01):
                        self.assertEqual(destination.read_bytes(), codec.decode(wire, 513, columns, info, request=request)[0].data)
                    values = struct.unpack(f"<{513 * columns}d", original)
                    minima = tuple(min(values[col::columns]) for col in range(columns))
                    self.assertEqual(destination.read_bytes()[-columns * 8:], struct.pack(f"<{columns}d", *minima))
                    if threads > 1:
                        doc["execution"] = {"cpu_budget": 1}
                        cfg.write_text(json.dumps(doc))
                        with self.assertRaisesRegex(ValueError, "CPU budget"):
                            check(cfg, ROOT)
                    doc.pop("execution", None)
                    doc["params"]["decode_requests"] = [-0.001]
                    cfg.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(ValueError, "decode_requests"):
                        check(cfg, ROOT)

    def test_hire_accepts_native_block_and_quantization_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("hire-f64", "hire-multivariate-f64"):
                cfg = work / f"{name}.json"
                doc = config(name, cfg)
                doc["repetitions"] = 1
                for block, rows, start, epsilon in ((1, 513, 0, 1 / 65534), (8192, 8192, 13, 0.75)):
                    with self.subTest(name=name, block=block):
                        doc["input"]["max_rows"] = rows
                        doc["params"] = dict(block_values=block, start_level=start, epsilon=epsilon)
                        cfg.write_text(json.dumps(doc))
                        info = check(cfg, ROOT)
                        self.assertEqual((info["block_values"], info["start_level"], info["epsilon"]),
                                         (block, start, epsilon))
                        out = work / f"{name}-{block}"
                        run(ROOT, cfg, out)
                        self.assertEqual(recover(ROOT, out, work / "restored.bin")["rows"], rows)
                doc["params"]["epsilon"] = 1 / 65536
                cfg.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "epsilon"):
                    check(cfg, ROOT)

    def test_hire_rejects_windows_without_complete_rounded_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("hire-f64", "hire-multivariate-f64"):
                cfg = work / f"{name}.json"
                doc = config(name, cfg)
                doc["params"]["block_values"] = 256
                for rows in (64, 384, 641):
                    with self.subTest(example=name, rows=rows):
                        doc["input"]["max_rows"] = rows
                        cfg.write_text(json.dumps(doc))
                        with self.assertRaisesRegex(ValueError, "rounded block count"):
                            check(cfg, ROOT)
                        with self.assertRaisesRegex(ValueError, "rounded block count"):
                            run(ROOT, cfg, work / "unsupported")
                self.assertFalse((work / "unsupported").exists())

    def test_hire_checks_cpu_before_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for example in ("hire-f64", "hire-multivariate-f64"):
                cfg = work / (example + ".json")
                config(example, cfg)
                with self.subTest(example=example), patch("basebench.runner.hire.bind", return_value=lambda: 0):
                    with self.assertRaisesRegex(ValueError, "requires an x86-64-v3 CPU"):
                        check(cfg, ROOT)
                    with self.assertRaisesRegex(ValueError, "requires an x86-64-v3 CPU"):
                        run(ROOT, cfg, work / example)

    def test_corad_resamples_unused_atoms_with_the_source_seed(self):
        codec = corad.Codec(ROOT, "80")
        opts = corad.TrainOptions()
        codec._init(C.byref(opts))
        opts.max_iter, opts.seed = 1, 12
        samples = (C.c_double * 9)(0, 0, 0, 1, 2, 3, -1, 0, 1)
        initial, fitted = (C.c_double * 6)(), (C.c_double * 6)()
        report = corad.TrainStats()
        self.assertEqual(codec._fit(samples, 3, 3, 2, C.byref(opts), initial, fitted, C.byref(report)), 0)
        self.assertEqual(report.resampled_atoms, 2)
        expected = (-0.7089764188376068, 0.007523866890096239, 0.7051920511174402,
                    -0.7126908574180655, 0.004368315692300823, 0.70146465311569)
        for actual, reference in zip(fitted, expected, strict=True):
            self.assertAlmostEqual(actual, reference, places=14)

    def test_corad_training_and_two_windows_with_a_shared_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / "train.json"
            doc = config("corad-train", cfg)
            doc["training"].update(atoms=7, solver=0, seed=12, training_columns=0b1010, tolerance=0)
            cfg.write_text(json.dumps(doc))
            trained = series.train(ROOT, cfg, work / "model")
            model = work / "model/model.bin"
            self.assertEqual(trained["training_statistics"]["training_samples"], (64 // 4) * 2)
            self.assertEqual(trained["model_bytes"], model.stat().st_size)
            preparation, fit, pack = trained["performance"]["stages"][-3:]
            self.assertEqual([stage["name"] for stage in (preparation, fit, pack)],
                             ["corad_prepare_training_tricklets", "model_fit", "model_write"])
            self.assertEqual((preparation["input_bytes"], preparation["output_bytes"], preparation["copied_bytes"]),
                             (64 * 4 * 8, 32 * 4 * 8, 0))
            self.assertEqual((fit["input_bytes"], fit["output_bytes"]), (32 * 4 * 8, 7 * 4 * 8))
            self.assertEqual((preparation["scope"], fit["scope"], pack["scope"]),
                             ("adapter", "native_training", "native_serialization"))
            cfg = work / "inference.json"
            doc = config("corad-f64", cfg)
            doc["params"].update(nonzero=3, threshold=0.5)
            outputs = []
            for skip, rows in ((64, 65), (128, 64)):
                doc["input"].update(skip_rows=skip, max_rows=rows)
                cfg.write_text(json.dumps(doc))
                out = work / str(skip)
                rec = run(ROOT, cfg, out, model=model)
                self.assertTrue(math.isfinite(rec["quality"]["rmse"]))
                coded_rows = rows // 4 * 4
                self.assertEqual(rec["quality"]["discarded_input_rows"], rows - coded_rows)
                self.assertEqual(rec["native_input_bytes"], coded_rows * 4 * 8)
                self.assertEqual(struct.unpack_from("<4sIHHHHd", (out / "frame.bin").read_bytes()),
                                 (b"CRD1", coded_rows, 4, 4, 7, 3, 0.5))
                codec_stages = {stage["name"]: stage for stage in rec["performance"]["stages"]}
                layout = codec_stages["column_major_layout"]
                size = coded_rows * 4 * 8
                input_size = rows * 4 * 8
                self.assertEqual(layout["copied_bytes"], input_size)
                self.assertEqual(layout["temporary_peak_bytes"], input_size)
                self.assertFalse(layout["in_place"])
                norm = codec_stages["corad_normalize"]
                self.assertEqual((norm["input_bytes"], norm["output_bytes"], norm["allocated_bytes"], norm["copied_bytes"]),
                                 (input_size, size, 1024, 0))
                denorm = codec_stages["corad_denormalize"]
                self.assertEqual((denorm["input_bytes"], denorm["output_bytes"], denorm["allocated_bytes"], denorm["copied_bytes"]),
                                 (size, size, 0, 0))
                self.assertTrue(norm["in_place"])
                self.assertTrue(denorm["in_place"])
                _, prepared, _ = prepare(cfg)
                values = list(struct.iter_unpack("<4d", prepared.values))
                stats = struct.iter_unpack("<2d", (out / "frame.bin").read_bytes()[32 + 7 * 4 * 8:32 + 7 * 4 * 8 + 4 * 16])
                for col, (mean, scale) in zip(zip(*values), stats, strict=True):
                    self.assertAlmostEqual(mean, math.fsum(col) / rows)
                    self.assertAlmostEqual(scale, math.sqrt(math.fsum((x - mean) ** 2 for x in col) / rows))
                outputs.append((out, coded_rows))
            doc["input"].update(max_rows=3)
            doc["params"]["model"] = str(model)
            cfg.write_text(json.dumps(doc))
            for execute in (lambda: check(cfg, ROOT), lambda: run(ROOT, cfg, work / "short")):
                with self.assertRaisesRegex(ValueError, "one complete tricklet of 4 rows"):
                    execute()
            doc["input"].update(skip_rows=128, max_rows=4)
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "nonconstant value columns"):
                run(ROOT, cfg, work / "constant")
            doc["input"].update(skip_rows=64, max_rows=65)
            doc["params"].pop("threshold")
            doc["params"]["mode"] = "sparse-only"
            cfg.write_text(json.dumps(doc))
            self.assertEqual(check(cfg, ROOT)["mode"], "sparse-only")
            sparse = work / "sparse-only"
            rec = run(ROOT, cfg, sparse)
            self.assertEqual(rec["codec_options"]["mode"], "sparse-only")
            self.assertEqual(rec["quality"]["recovered_rows"], 64)
            outputs.append((sparse, 64))
            doc["params"]["threshold"] = 0.75
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, "threshold applies only in correlation mode"):
                check(cfg, ROOT)
            model.rename(work / "detached-model.bin")
            for out, rows in outputs:
                report = recover(ROOT, out, work / "restored.bin")
                size = rows * 4 * 8
                self.assertEqual(report["bytes"], size)
                stages = report["performance"]["stages"]
                expected = ["codec_decode", "corad_denormalize", "restore_row_major_layout", "copy_decoded_values"]
                self.assertEqual(report["rows"], rows)
                self.assertTrue(stages[1]["in_place"])
                self.assertEqual(stages[1]["copied_bytes"], 0)
                self.assertEqual([stage["name"] for stage in stages], expected)
                self.assertEqual(stages[0]["output_bytes"], size)
                self.assertEqual(stages[-2]["allocated_bytes"], size)
                self.assertEqual(stages[-1]["copied_bytes"], size)

