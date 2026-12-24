import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from tscb.inputs.assessment import ReadError, SourceInputReject
from tscb.runner.execute import check, run
from tscb.suite import execute

ROOT = Path(__file__).resolve().parents[2]


class InputAssessmentTests(unittest.TestCase):
    def test_native_and_framework_preparation(self):
        for name, native, framework in (
            ("elf-f64", [], []),
            ("gorilla-f64", ["native_sample_layout_encode"], []),
            ("actsd-f32", ["pair_lane_layout"], []),
            ("actsd-timestamp-f32", ["pair_lane_layout"], []),
            ("leats-i64", [], []),
            ("neats-i64", ["integer_minimum_shift"], []),
            ("tsx-timestamp-f64", ["unix_ms_to_unix_s"], []),
            ("sprintz-large-message-u16", ["sprintz_prepare_block_input"], []),
            ("zstd-bytes", [], []),
            ("zfp-strided-f64", ["prepare_zfp_strided_field"], []),
            ("fabba-mean", ["fabba_fillna"], []),
            ("hire-multivariate-f64", ["hire_normalize"], []),
            ("acd-f32-pair", ["acd_morton_pair"], []),
            ("titchy-raw-bytes", ["titchy_unpack_raw_samples"], []),
            ("fse-f64", [], ["serialize_values_as_bytes"]),
        ):
            with self.subTest(example=name), TemporaryDirectory() as tmp:
                config = ROOT / "examples" / f"{name}.json"
                expected = {"status": "adapter-required" if native or framework else "direct",
                            "native_steps": native, "framework_steps": framework}
                self.assertEqual(check(config, ROOT)["input_assessment"], expected)
                record = run(ROOT, config, Path(tmp) / "result")
                self.assertEqual(record["input_assessment"], expected)
                steps = {s["name"] for s in record["performance"]["stages"] if s["direction"] == "forward"}
                self.assertLessEqual(set(native), steps)

    def test_read_errors_and_native_rejection_in_both_commands(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "invalid.csv").write_text("value\ninvalid\n")
            (root / "invalid.npy").write_bytes(b"\x93NUMPY\x01\x00\x02\x00[\n")
            (root / "integers.csv").write_text("value\n1\n2\n")
            for filename, fmt, dtype, status, why in (
                ("absent.csv", "csv", "float64", "read-error", "absent.csv"),
                ("invalid.csv", "csv", "float64", "read-error", "data row 0"),
                ("invalid.npy", "npy", "float64", "read-error", "invalid NPY header literal"),
                ("integers.csv", "csv", "int64", "source-input-reject", "ELF native input"),
            ):
                with self.subTest(filename=filename):
                    source = {"path": filename, "format": fmt, "dtype": dtype}
                    if fmt == "csv":
                        source["header"] = True
                    config = root / "input.json"
                    config.write_text(json.dumps({"selection": 1, "input": {"source": source}}))
                    for args in (("check",), ("run", "--output", str(root / "run"))):
                        result = subprocess.run([sys.executable, "-B", "-m", "tscb", *args,
                                                 "--config", str(config)], cwd=ROOT, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 3 if status == "source-input-reject" else 1, result.stderr)
                        self.assertIn(f"tscb: {status}:", result.stderr)
                        self.assertIn(why, result.stderr)
                    self.assertFalse((root / "run").exists())

    def test_saved_artifact_read_errors_match_for_check_and_run(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "broken.bin").write_bytes(b"not a model")
            (root / "empty.bin").write_bytes(b"")
            (root / "truncated-etb1.bin").write_bytes(b"ETB1\x01\x0a\x00\x00")
            (root / "huff-etb1.bin").write_bytes(b"ETB1\x02\x08\x04\x00")
            source = ROOT / "datasets/codec-input-fixtures-v2/float64-1var-clean-05mb.csv"
            for selection, fmt, artifact, reason in (
                (43, "csv", "missing.bin", "QABBA codebook"),
                (43, "csv", "broken.bin", "not a valid QCB2 model"),
                (80, "csv", "missing.bin", "CORAD model"),
                (80, "csv", "broken.bin", "not a valid CRD1 model"),
                (28, "bytes", "missing.bin", "native entropy table"),
                (28, "bytes", "truncated-etb1.bin", "not a valid FSE ETB1 model"),
                (28, "bytes", "huff-etb1.bin", "not a valid FSE ETB1 model"),
                (29, "bytes", "broken.bin", "not a valid Huff ETB1 model"),
                (40, "bytes", "missing.bin", "native dictionary"),
                (40, "bytes", "empty.bin", "native dictionary file is empty"),
            ):
                with self.subTest(selection=selection, artifact=artifact):
                    spec = {"path": str(source), "format": fmt}
                    if fmt == "csv":
                        spec.update(header=True, dtype="float64")
                    config = root / "input.json"
                    config.write_text(json.dumps({"selection": selection, "params": {"model": artifact},
                                                  "input": {"source": spec, "max_rows": 128}}))
                    output = root / "result"
                    with self.assertRaisesRegex(ReadError, reason) as inspected:
                        check(config, ROOT)
                    with self.assertRaisesRegex(ReadError, reason) as executed:
                        run(ROOT, config, output)
                    self.assertEqual(str(inspected.exception), str(executed.exception))
                    self.assertFalse(output.exists())

    def test_prebuilt_entropy_tables_reject_absent_symbols(self):
        from tscb.runner.entropy import Entropy

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "unseen.csv").write_bytes(b"1\n2\n9\n")
            for selection in (28, 29):
                with self.subTest(selection=selection):
                    model, _ = Entropy(ROOT).train(str(selection), b"1\n9\n" * 1024, {})
                    (root / "model.bin").write_bytes(model)
                    config = root / "config.json"
                    config.write_text(json.dumps({"selection": selection, "params": {"model": "model.bin"},
                                                  "input": {"source": {"path": "unseen.csv", "format": "bytes"}}}))
                    output = root / "result"
                    with self.assertRaisesRegex(SourceInputReject, "absent from"):
                        check(config, ROOT)
                    with self.assertRaisesRegex(SourceInputReject, "absent from"):
                        run(ROOT, config, output)
                    self.assertFalse(output.exists())

    def test_entropy_symbol_bounds_and_configuration_in_suite(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "symbols.csv").write_text("value\n1\n287\n")
            (root / "raw.bin").write_bytes(bytes([0, 31]))
            spec = {"path": "symbols.csv", "format": "csv", "header": True, "dtype": "uint16"}
            cases = {
                "symbol": (28, {"operation": "symbols16"}, spec, "input uint16 symbol exceeds max_symbol"),
                "byte": (29, {"max_symbol": 30}, {"path": "raw.bin", "format": "bytes"},
                         "input byte exceeds max_symbol"),
                "wrong-log": (28, {"operation": "symbols16", "table_log": 14}, spec, "table_log must be"),
            }
            suite = []
            for name, (selection, params, source, reason) in cases.items():
                cfg = root / f"{name}.json"
                cfg.write_text(json.dumps({"selection": selection, "params": params, "input": {"source": source}}))
                error = ValueError if name == "wrong-log" else SourceInputReject
                output = root / f"run-{name}"
                with self.assertRaisesRegex(error, reason) as inspected:
                    check(cfg, ROOT)
                with self.assertRaisesRegex(error, reason) as executed:
                    run(ROOT, cfg, output)
                self.assertIs(type(inspected.exception), error)
                self.assertEqual(str(inspected.exception), str(executed.exception))
                self.assertFalse(output.exists())
                suite.append({"name": name, "config": cfg.name, "expect_rejection": reason})
            cfg = root / "suite.json"
            cfg.write_text(json.dumps({"cases": suite}))
            result = execute(ROOT, cfg, root / "suite")
            self.assertEqual(result["status"], "failed")
            self.assertEqual([(case["status"], case.get("input_status")) for case in result["cases"]], [
                ("rejected_as_expected", "source-input-reject"), ("rejected_as_expected", "source-input-reject"),
                ("failed", None)])

    def test_suite_distinguishes_bad_source_file_from_expected_rejection(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "ints.csv").write_text("value\n1\n2\n")
            for name in ("absent", "ints"):
                (root / f"{name}.json").write_text(json.dumps({"selection": 1, "input": {"source": {
                    "path": f"{name}.csv", "format": "csv", "header": True, "dtype": "int64"}}}))
            config = root / "suite.json"
            config.write_text(json.dumps({"cases": [
                {"name": "unreadable", "config": "absent.json", "expect_rejection": "absent.csv"},
                {"name": "native_reject", "config": "ints.json", "expect_rejection": "requires float32 or float64"},
            ]}))
            result = execute(ROOT, config, root / "output")
            self.assertEqual(result["input_bytes"], 0)
            self.assertEqual([(r["status"], r["input_status"]) for r in result["cases"]], [
                ("failed", "read-error"), ("rejected_as_expected", "source-input-reject")])
