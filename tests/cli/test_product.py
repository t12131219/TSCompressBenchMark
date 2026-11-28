import csv
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.report import write
from basebench.runner import lzbench
from basebench.runner.execute import check, prepare, recover, run
from basebench.runner.series import train
from basebench.suite import execute

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"


class ProductTests(unittest.TestCase):
    def test_native_examples_and_new_process_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            for name in ("alp-f64", "alp-rd-f32", "elf-transport-f64", "elf-plus-transport-f64",
                         "selfstar-transport-f64", "hire-f64", "hire-multivariate-f64",
                         "kangaroo-f64", "pbepla-f64", "actsd-f32", "actsd-timestamp-f32"):
                with self.subTest(name=name):
                    cfg = EXAMPLES / f"{name}.json"
                    inp = prepare(cfg)[1]
                    result = run(ROOT, cfg, output / name)
                    self.assertEqual(result["status"], "passed")
                    restored = output / f"{name}.values"
                    subprocess.run([ROOT / "bin/basebench", "recover", "--run", output / name,
                                    "--output", restored], check=True, capture_output=True)
                    self.assertEqual(restored.stat().st_size, len(inp.values))
                    if result["recovery_exact"]:
                        self.assertEqual(restored.read_bytes(), inp.values)
                    if inp.time_axis is not None:
                        self.assertEqual(restored.with_suffix(restored.suffix + ".time.bin").read_bytes(), inp.time_axis)
                    frame = output / name / "frame.bin"
                    self.assertEqual(result["payload_bytes"], frame.stat().st_size)
                    if "transport" in name:
                        meta = json.loads(frame.with_suffix(".json").read_text())
                        self.assertEqual(len(meta["packet_lengths"]), inp.shape[0])
                        self.assertLess(meta["block_values"], inp.shape[0])
                        self.assertGreater(result["codec_options"]["first_output_ns_median"], 0)

    def test_corad_model_is_part_of_the_frame(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp)
            training = train(ROOT, EXAMPLES / "corad-train.json", output / "train")
            model = Path(training["model"])
            cfg, _ = read_example("corad-f64")
            cfg["params"]["model"] = str(model)
            path = output / "test.json"
            path.write_text(json.dumps(cfg))
            result = run(ROOT, path, output / "run")
            model.unlink()
            restored = output / "restored"
            subprocess.run([ROOT / "bin/basebench", "recover", "--run", output / "run",
                            "--output", restored], check=True, capture_output=True)
            self.assertEqual(restored.stat().st_size, result["input_bytes"])
            names = {stage["name"] for stage in result["performance"]["stages"] if stage["scope"] == "adapter"}
            self.assertIn("model_load", names)
            self.assertGreaterEqual(len(names), 3)

    def test_external_axis_paths_and_suite_override(self):
        from basebench.inputs.typed_input import digest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "calling directory"
            cwd.mkdir()
            app = ROOT / "bin/basebench"

            def invoke(*args):
                return json.loads(subprocess.check_output([app, *args], cwd=cwd))

            config = EXAMPLES / "tsx-external-axis.json"
            direct = root / "direct"
            invoke("check", "--config", config)
            record = invoke("run", "--config", config, "--output", direct)
            original = [1700000001000, 1700000003000, 1700000007000, 1700000008000, 1700000015000]
            data = [-2.25, 8.5, 0.0, 2.25, -1.0]
            inline = root / "inline.csv"
            inline.write_text("milliseconds,value\n" + "".join(f"{t},{v}\n" for t, v in zip(original, data)))
            inline_spec = root / "inline.json"
            inline_spec.write_text(json.dumps({"selection": 17, "repetitions": 1, "input": {"source": {
                "path": inline.name, "format": "csv", "header": True, "dtype": "float64",
                "time": {"column": "milliseconds", "unit": "unix_ms"}}}}))
            inline_run = root / "inline"
            invoke("run", "--config", inline_spec, "--output", inline_run)
            self.assertEqual((direct / "frame.bin").read_bytes(), (inline_run / "frame.bin").read_bytes())
            self.assertIn("input_time_axis_add_external", record["performance"]["stages"][0]["includes"])

            overrides = root / "suite data"
            overrides.mkdir()
            axis = overrides / "axis.bin"
            axis_values = [1700000018000 + i*1000 for i in range(7)]
            axis.write_bytes(struct.pack("<7q", *axis_values))
            external = json.loads(config.read_text())["input"]["time_axis"]
            alternate = {"op": "add_external", "path": "suite data/axis.bin", "format": "i64le", "unit": "unix_ms",
                         "alignment": "source_row_index", "source_binding": external["source_binding"],
                         "sha256": digest(axis.read_bytes())}
            suite = root / "suite.json"
            suite.write_text(json.dumps({"cpu_budget": 1, "cases": [
                {"name": "inherited", "config": str(config)},
                {"name": "overridden", "config": str(config), "input": {"time_axis": alternate}}]}))
            batch = root / "batch"
            self.assertEqual(invoke("suite", "--config", suite, "--output", batch)["status"], "passed")
            self.assertEqual((direct / "frame.bin").read_bytes(), (batch / "inherited/frame.bin").read_bytes())
            axis.unlink()
            for name, expected in (("inherited", original), ("overridden", axis_values[1:6])):
                recovered = root / f"{name}.bin"
                result = invoke("recover", "--run", batch / name, "--output", recovered)
                self.assertEqual(recovered.read_bytes(), struct.pack("<5d", *data))
                self.assertEqual(Path(result["time_axis_output"]).read_bytes(), struct.pack("<5q", *expected))

    def test_suite_budget_and_report(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            spec = {"cpu_budget": 1, "workers": 1, "cases": [
                {"name": "one", "config": str(EXAMPLES / "elf-f64.json"), "repetitions": 1},
                {"name": "excess-threads", "config": str(EXAMPLES / "hire-multivariate-f64.json")} ]}
            config = temp / "suite.json"
            config.write_text(json.dumps(spec))
            batch = execute(ROOT, config, temp / "batch")
            self.assertEqual(batch["status"], "failed")
            self.assertEqual(batch["peak_external_tasks"], 1)
            self.assertEqual(batch["peak_reserved_native_threads"], 1)
            self.assertIn("CPU budget 1", batch["cases"][1]["reason"])
            self.assertEqual(batch["batch_bytes_per_second"], batch["input_bytes"] * 1e9 / batch["batch_wall_ns"])
            report = temp / "report.csv"
            write(temp / "batch", report)
            with report.open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual([row["status"] for row in rows], ["passed", "failed"])
            self.assertEqual(rows[0]["input_bytes"], str(batch["input_bytes"]))
            stages = temp / "batch-stages.csv"
            batch_report = write(temp / "batch", stages, stages=True)
            with stages.open() as file:
                details = list(csv.DictReader(file))
            self.assertEqual(batch_report["rows"], len(details))
            self.assertIn("codec_encode", [row["name"] for row in details if row["case"] == "one"])
            failed, = [row for row in details if row["case"] == "excess-threads"]
            self.assertEqual((failed["status"], failed["name"], failed["wall_ns"]), ("failed", "", ""))
            self.assertIn("CPU budget 1", failed["reason"])
            with self.assertRaises(FileExistsError):
                run(ROOT, EXAMPLES / "elf-f64.json", temp / "batch" / "one")

    def test_suite_distinguishes_rejection_skip_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / "suite.json"
            elf = str(EXAMPLES / "elf-format-npy.json")
            negative = {"name": "time-axis", "config": elf, "expect_rejection": "does not accept a time axis",
                        "input": {"time_axis": {"op": "add_synthetic", "start_unix_ms": 2000, "step_ms": 1}}}
            skipped = {"name": "not-run", "skip_reason": "requires a separate GPU run"}
            positive = {"name": "npy", "config": elf, "repetitions": 1}
            cfg.write_text(json.dumps({"cases": [positive, negative, skipped]}))
            command = [ROOT / "bin/basebench", "suite", "--config", cfg, "--output"]
            result = json.loads(subprocess.check_output([*command, work / "mixed"]))
            self.assertEqual(result["status"], "passed")
            self.assertEqual([row["status"] for row in result["cases"]], ["passed", "rejected_as_expected", "skipped"])
            self.assertEqual(result["input_bytes"], result["cases"][0]["input_bytes"])
            for name in ("time-axis", "not-run"):
                self.assertFalse((work / "mixed" / name).exists())
            for stages in (False, True):
                report = work / f"mixed-{stages}.csv"
                write(work / "mixed", report, stages=stages)
                with report.open() as handle:
                    rows = {row["case"]: row for row in csv.DictReader(handle)}
                self.assertIn("does not accept a time axis", rows["time-axis"]["reason"])
                self.assertEqual(rows["not-run"]["reason"], skipped["skip_reason"])
            absent = work / "absent.json"
            absent.write_text(json.dumps({"selection": 1, "input": {"source": {"path": "absent.csv", "format": "csv"}}}))
            cfg.write_text(json.dumps({"cases": [
                {**negative, "expect_rejection": "different rejection"},
                {**positive, "expect_rejection": "does not accept a time axis"},
                {"name": "missing-file", "config": str(absent), "expect_rejection": "absent.csv"},
            ]}))
            failure = subprocess.run([*command, work / "failed"], check=False, capture_output=True)
            self.assertEqual(failure.returncode, 1)
            result = json.loads(failure.stdout)
            self.assertEqual([row["status"] for row in result["cases"]], ["failed"] * 3)
            self.assertIn("input was accepted", result["cases"][1]["reason"])
            self.assertIn("absent.csv", result["cases"][2]["reason"])
            cfg.write_text(json.dumps({"cases": [skipped]}))
            result = json.loads(subprocess.check_output([*command, work / "skipped"]))
            self.assertEqual((result["status"], result["peak_external_tasks"], result["input_bytes"]), ("skipped", 0, 0))

    def test_stage_report_exports_single_run_without_measuring_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = run(ROOT, EXAMPLES / "lzsse8-f64.json", work / "one")
            records = work / "one" / "records.json"
            original = records.read_bytes()
            dest = work / "one.csv"
            command = [ROOT / "bin/basebench", "report", "--run", work / "one", "--output", dest, "--stages"]
            exported = json.loads(subprocess.check_output(command))
            with dest.open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(len(rows), len(result["performance"]["stages"]))
            self.assertEqual(exported["rows"], len(rows))
            self.assertEqual(records.read_bytes(), original)
            self.assertEqual({row["case"] for row in rows}, {"one"})
            self.assertEqual(rows[0]["cpu_ns"], "")
            for row, stage in zip(rows, result["performance"]["stages"], strict=True):
                self.assertEqual((row["name"], row["direction"], row["wall_ns"]),
                                 (stage["name"], stage["direction"], str(stage["wall_ns"])))

    def test_stage_samples_preserve_repetitions_and_window_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = json.loads((EXAMPLES / "fse-f64.json").read_text())
            config["input"]["fixture"]["manifest"] = str(ROOT / "datasets" / "codec-input-fixtures-v2" / "manifest.json")
            config["input"]["max_rows"] = 8201
            config["repetitions"] = 3
            cfg = work / "config.json"
            cfg.write_text(json.dumps(config))
            result = run(ROOT, cfg, work / "run")
            dest = work / "samples.csv"
            command = [ROOT / "bin/basebench", "report", "--run", work / "run", "--output", dest, "--stage-samples"]
            exported = json.loads(subprocess.check_output(command))
            with dest.open() as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(exported["rows"], len(rows))
            self.assertEqual({row["case"] for row in rows}, {"run"})
            window = [row for row in rows if row["name"] == "byte_input_window_read"]
            self.assertEqual([(row["repetition"], row["reused_by"]) for row in window], [("", "all_repetitions")])
            stages = {stage["name"]: stage for stage in result["performance"]["stages"]}
            for direction in ("encode", "decode"):
                stage = stages[f"codec_{direction}"]
                samples = [row for row in rows if row["name"] == stage["name"]]
                self.assertEqual(stage["calls"], 9)
                self.assertEqual([row["repetition"] for row in samples], ["1", "2", "3"])
                for row, measurement, repetition in zip(samples, stage["samples"], result["performance"]["repetitions"], strict=True):
                    self.assertEqual(row["calls"], "3")
                    self.assertEqual(row["wall_ns"], str(repetition[f"{direction}_ns"]))
                    self.assertEqual(row["cpu_ns"], str(measurement["cpu_ns"]))
                    self.assertEqual(row["allocated_bytes"], "")

    def test_suite_applies_execution_overrides_before_native_parameter_mapping(self):
        import os

        if len(os.sched_getaffinity(0)) < 2:
            self.skipTest("requires a two-CPU budget")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.bin"
            raw = b"100.21,-2.23,133.32\n" * 3073
            source.write_bytes(raw)
            config = root / "zstd.json"
            document = {"selection": 40, "repetitions": 1, "params": {"operation": "stream"},
                        "input": {"source": {"path": source.name, "format": "bytes"}},
                        "execution": {"native_threads": 2}}
            config.write_text(json.dumps(document))
            suite = root / "suite.json"
            suite.write_text(json.dumps({"cpu_budget": 2, "workers": 2, "cases": [
                {"name": "serial-a", "config": config.name, "execution": {"native_threads": 1}},
                {"name": "serial-b", "config": config.name, "execution": {"native_threads": 1}},
                {"name": "parallel", "config": config.name},
                {"name": "conflict", "config": config.name, "params": {"workers": 0}}]}))
            output = root / "suite"
            result = execute(ROOT, suite, output)
            self.assertEqual([x["status"] for x in result["cases"]], ["passed", "passed", "passed", "failed"])
            self.assertIn("conflicts with params.workers", result["cases"][-1]["reason"])
            self.assertEqual(result["peak_external_tasks"], 2)
            self.assertEqual(result["peak_reserved_native_threads"], 2)
            self.assertEqual(result["input_bytes"], 3 * len(raw))
            document["execution"]["native_threads"] = 1
            config.write_text(json.dumps(document))
            direct = root / "direct"
            run(ROOT, config, direct)
            self.assertEqual((output / "serial-a/frame.bin").read_bytes(), (direct / "frame.bin").read_bytes())
            for case, threads in zip(result["cases"][:3], (1, 1, 2), strict=True):
                name = case["name"]
                self.assertEqual(case["native_threads"], threads)
                record = json.loads((output / case["record"]).read_text())
                self.assertEqual(record["codec_options"]["native_parameters"]["workers"], threads-1)
                restored = root / f"{name}.bin"
                recover(ROOT, output / name, restored)
                self.assertEqual(restored.read_bytes(), raw)

    def test_suite_caps_training_and_can_run_openmp_after_training(self):
        import os

        if len(os.sched_getaffinity(0)) < 2:
            self.skipTest("requires a two-CPU budget")
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            manifest = ROOT / "datasets/codec-input-fixtures-v2/manifest.json"
            train_dir = work / "train.json"
            suite = work / "suite.json"
            training = json.loads((EXAMPLES / "qabba-multi-train.json").read_text())
            for window in (training["input"], *training["training"]["series"]):
                window["fixture"]["manifest"] = str(manifest)
            training["training"]["n_jobs"] = 2
            train_dir.write_text(json.dumps(training))
            qabba = {"name": "qabba", "config": str(EXAMPLES / "qabba-model-f64.json"),
                     "training": train_dir.name}
            fabba = {"name": "fabba", "config": str(EXAMPLES / "fabba-partitioned.json"),
                     "execution": {"native_threads": 2}}
            command = [ROOT / "bin/basebench", "suite", "--config", suite, "--output"]

            suite.write_text(json.dumps({"cpu_budget": 2, "workers": 1, "cases": [qabba, fabba]}))
            output = work / "parallel"
            parallel = json.loads(subprocess.check_output([*command, output], timeout=20))
            self.assertEqual([case["status"] for case in parallel["cases"]], ["passed", "passed"])
            self.assertEqual(parallel["peak_reserved_native_threads"], 2)
            model = output / "models/qabba/records.json"
            record = json.loads(model.read_text())
            self.assertEqual(record["cpu_budget"], 2)
            self.assertEqual(record["training_statistics"]["segment_workers"], 2)
            fabba_record = json.loads((output / "fabba/records.json").read_text())
            stages = {stage["name"]: stage for stage in fabba_record["performance"]["stages"]}
            self.assertEqual(stages["codec_encode"]["native_threads"], 2)
            self.assertEqual(stages["codec_decode"]["native_threads"], 1)

            suite.write_text(json.dumps({"cpu_budget": 1, "cases": [qabba]}))
            rejected = work / "rejected"
            process = subprocess.run([*command, rejected], capture_output=True, timeout=20)
            self.assertEqual(process.returncode, 1)
            reason = json.loads(process.stdout)["cases"][0]["reason"]
            self.assertIn("n_jobs must be an integer in [-1, 1]", reason)
            self.assertFalse((rejected / "models/qabba").exists())

            training["training"]["n_jobs"] = -1
            train_dir.write_text(json.dumps(training))
            serial = work / "serial"
            result = json.loads(subprocess.check_output([*command, serial], timeout=20))
            self.assertEqual(result["status"], "passed")
            serial_model = serial / "models/qabba/records.json"
            record = json.loads(serial_model.read_text())
            self.assertEqual(record["cpu_budget"], 1)
            stats = record["training_statistics"]
            self.assertEqual((stats["segment_workers_requested"], stats["segment_workers"]), (1, 1))
            self.assertEqual(model.with_name("model.bin").read_bytes(), serial_model.with_name("model.bin").read_bytes())
            self.assertEqual((output / "qabba/frame.bin").read_bytes(), (serial / "qabba/frame.bin").read_bytes())

    def test_explicit_missing_values_and_zstd_levels(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            raw = temp / "missing.csv"
            raw.write_text('v\n1.0\n""\n3.0\n')
            path = temp / "input.json"
            path.write_text(json.dumps({"selection": 1, "input": {
                "source": {"path": raw.name, "dtype": "float64", "format": "csv", "header": True, "columns": ["v"], "missing": {"kind": "tokens", "tokens": [""]}},
                "impute": {"method": "linear"}}}))
            self.assertEqual(prepare(path)[1].column(0), struct.pack("<3d", 1, 2, 3))
        raw = b"".join((str(i % 52) * (i % 100 + 1)).encode() for i in range(3600))
        first, lengths, _ = lzbench.encode(raw, ROOT, "40", 1)
        second, other_lengths, _ = lzbench.encode(raw, ROOT, "40", 9)
        self.assertNotEqual(first, second)
        self.assertEqual(lzbench.decode(first, ROOT, "40", lengths, len(raw), 1), raw)
        self.assertEqual(lzbench.decode(second, ROOT, "40", other_lengths, len(raw), 9), raw)


def read_example(name):
    from basebench.runner.execute import load_config
    return load_config(EXAMPLES / f"{name}.json")
