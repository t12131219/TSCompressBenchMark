import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class ElfRoundtripTests(unittest.TestCase):
    def test_chimp_variants_capture_and_fresh_process_recovery(self):
        for config_name in ("chimp-f32.json", "chimpn-f64.json", "chimpn-lifecycle.json"):
            with self.subTest(config=config_name), tempfile.TemporaryDirectory() as temp:
                run_dir = Path(temp) / "run"
                restored = Path(temp) / "restored.bin"
                subprocess.run([str(ROOT / "bin/basebench"), "run", "--config", str(ROOT / "examples" / config_name),
                                "--output", str(run_dir)], cwd=temp, check=True, capture_output=True, text=True)
                record = json.loads((run_dir / "records.json").read_text())
                frame = json.loads((run_dir / "frame.json").read_text())
                self.assertEqual(record["status"], "passed")
                self.assertEqual(frame["codec"], "Chimp" if config_name.startswith("chimp-") else "ChimpN")
                self.assertTrue(record["recovery_exact"])
                self.assertGreater(record["payload_bytes"], 0)
                self.assertGreater(record["encode_cpu_ns_median"], 0)
                self.assertGreater(record["decode_cpu_ns_median"], 0)
                stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                self.assertEqual(stages["codec_encode"]["cpu_ns"], record["encode_cpu_ns_median"])
                recovered = json.loads(subprocess.check_output([ROOT / "bin/basebench", "recover", "--run", run_dir,
                                                                 "--output", restored], cwd=temp))
                native, copy, *joins = recovered["performance"]["stages"]
                self.assertEqual(native["name"], "codec_decode")
                self.assertEqual(native["blocks"], len(frame["chunk_sizes"]))
                self.assertEqual(copy["name"], "chimp_copy_blocks")
                self.assertEqual(copy["copied_bytes"], record["input_bytes"])
                self.assertEqual([s["name"] for s in joins], ["chimp_join_blocks"] if native["blocks"] > 1 else [])
                self.assertEqual(len(restored.read_bytes()), record["input_bytes"])

    def test_chimp_csv_txt_npy_produce_identical_frames(self):
        import tempfile
        for extension in ("csv", "txt", "npy"):
            with self.subTest(extension=extension), tempfile.TemporaryDirectory() as temp:
                temp = Path(temp)
                config = {
                    "selection": 5,
                    "input": {"fixture": {
                        "manifest": str(ROOT / "datasets/codec-input-fixtures-v2/manifest.json"),
                        "dataset": f"float32-1var-clean-05mb.{extension}"}, "max_rows": 513},
                    "params": {"window": 1}, "repetitions": 1,
                }
                config_path = temp / "config.json"
                config_path.write_text(json.dumps(config))
                run_dir = temp / "run"
                subprocess.run([str(ROOT / "bin/basebench"), "run", "--config", str(config_path),
                                "--output", str(run_dir)], check=True, capture_output=True, text=True)
                if extension == "csv":
                    expected = (run_dir / "frame.bin").read_bytes()
                else:
                    self.assertEqual((run_dir / "frame.bin").read_bytes(), expected)

    def test_gorilla_variants_preserve_timestamp_axis_across_recovery(self):
        from basebench.inputs.typed_input import load
        for selection in (7, 8):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as temp:
                temp = Path(temp)
                manifest = ROOT / "datasets/codec-input-fixtures-v2-with-timestamp/manifest.json"
                dataset = "float64-1var-clean-05mb.csv"
                config = {"selection": selection, "input": {"fixture": {"manifest": str(manifest), "dataset": dataset},
                           "max_rows": 513}, "repetitions": 1}
                config_path, run_dir, restored = temp / "config.json", temp / "run", temp / "values.bin"
                config_path.write_text(json.dumps(config))
                subprocess.run([str(ROOT / "bin/basebench"), "run", "--config", str(config_path),
                                "--output", str(run_dir)], check=True, capture_output=True, text=True)
                subprocess.run([str(ROOT / "bin/basebench"), "recover", "--run", str(run_dir),
                                "--output", str(restored)], check=True, capture_output=True, text=True)
                original = load({"input_mode": "typed", "fixture": {"manifest": str(manifest), "dataset": dataset},
                                 "max_rows": 513}, apply_operations=True, need_masks=True)
                record = json.loads((run_dir / "records.json").read_text())
                self.assertTrue(record["recovery_exact"])
                self.assertEqual(record["codec"], "Gorilla" if selection == 7 else "Gorilla XOR2")
                stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
                self.assertEqual(stages["native_sample_layout_encode"]["output_bytes"], 513 * (16 if selection == 7 else 24))
                self.assertGreater(stages["native_sample_layout_decode"]["cpu_ns"], 0)
                native_bytes = 513 * (16 if selection == 7 else 24)
                self.assertEqual(stages["codec_encode"]["input_bytes"], native_bytes)
                self.assertEqual(stages["codec_decode"]["output_bytes"], native_bytes)
                self.assertEqual(stages["gorilla_copy_frame"]["copied_bytes"], record["payload_bytes"])
                self.assertEqual(stages["gorilla_copy_columns"]["copied_bytes"], 513 * 16)
                self.assertEqual(stages["codec_encode"]["output_bytes"], record["payload_bytes"])
                self.assertEqual(restored.read_bytes(), original.column(0))
                self.assertEqual(Path(str(restored) + ".time.bin").read_bytes(), original.time_axis)

    def test_timestamp_fixture_with_explicit_axis_drop(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            config = {
                "selection": 6,
                "input": {"fixture": {
                    "manifest": str(ROOT / "datasets/codec-input-fixtures-v2-with-timestamp/manifest.json"),
                    "dataset": "float64-1var-clean-05mb.csv"}, "max_rows": 513,
                    "time_axis": {"op": "drop"}},
                "params": {"window": 128}, "repetitions": 1,
            }
            config_path, run_dir = temp / "config.json", temp / "run"
            config_path.write_text(json.dumps(config))
            subprocess.run([str(ROOT / "bin/basebench"), "run", "--config", str(config_path),
                            "--output", str(run_dir)], check=True, capture_output=True, text=True)
            record = json.loads((run_dir / "records.json").read_text())
            self.assertEqual(record["provenance"]["time_operation"], "drop")
            self.assertEqual(record["shape"], [513, 1])
            self.assertTrue(record["recovery_exact"])

    def test_capture_and_fresh_process_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            run_dir = Path(temp) / "run"
            restored = Path(temp) / "restored.bin"
            subprocess.run([str(ROOT / "bin/basebench"), "run", "--config", str(ROOT / "examples/elf-f64.json"),
                            "--output", str(run_dir)], cwd=temp, check=True, capture_output=True, text=True)
            frame = json.loads((run_dir / "frame.json").read_text())
            record = json.loads((run_dir / "records.json").read_text())
            self.assertEqual(frame["codec"], "ELF")
            self.assertGreater(record["encode_ns_median"], 0)
            self.assertGreater(record["decode_ns_median"], 0)
            self.assertGreater(record["encode_cpu_ns_median"], 0)
            self.assertGreater(record["decode_cpu_ns_median"], 0)
            self.assertTrue(record["recovery_exact"])
            stages = {stage["name"]: stage for stage in record["performance"]["stages"]}
            self.assertEqual(set(stages), {"input_prepare", "elf_prepare_bit_lengths", "elf_copy_output",
                                           "elf_copy_encoded_payload", "elf_export_bit_lengths",
                                           "codec_encode", "codec_decode"})
            self.assertEqual(stages["elf_prepare_bit_lengths"]["scope"], "framing")
            self.assertEqual(stages["elf_copy_output"]["copied_bytes"], record["input_bytes"])
            self.assertEqual(stages["codec_encode"]["output_bytes"], record["payload_bytes"])
            self.assertEqual(stages["codec_decode"]["output_bytes"], record["input_bytes"])
            subprocess.run([str(ROOT / "bin/basebench"), "recover", "--run", str(run_dir),
                            "--output", str(restored)], cwd=temp, check=True, capture_output=True, text=True)
            self.assertEqual(len(restored.read_bytes()), record["input_bytes"])


if __name__ == "__main__":
    unittest.main()
