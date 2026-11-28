import json
import struct
import tempfile
import unittest
from pathlib import Path
from basebench.runner.alp import CODECS, encode, decode
ROOT=Path(__file__).resolve().parents[2]
class AlpTests(unittest.TestCase):
 def test_float_widths_round_trip(self):
  for dtype,raw in [('float32',b'\x00\x00\x80?'+b'\x00\x00\x00@'*1023),('float64',b'\x00\x00\x00\x00\x00\x00\xf0?'+b'\x00\x00\x00\x00\x00\x00\x00@'*1023)]:
   for sel in CODECS:
    with self.subTest(dtype=dtype,selection=sel):
     frame,_=encode(raw,ROOT,sel,dtype);self.assertEqual(decode(frame,ROOT,sel,len(raw)//(int(dtype[5:])//8)),raw)


class AlpBackendTests(unittest.TestCase):
    def test_fused_decode_reports_vectors_and_preserves_bytes(self):
        from basebench.runner.alp import Alp, BACKENDS

        codec = Alp(ROOT)
        raw = b"".join(struct.pack("<d", ((i % 39) * 0.125)) for i in range(4096))
        encoded = codec.encode(raw, 64, 0)
        for backend in ("falp-scalar", "falp-avx2", "falp-avx512bw"):
            if not codec.available(BACKENDS[backend], 64):
                continue
            restored = codec.decode_measured(encoded, 4096, backend)
            with self.subTest(backend=backend):
                self.assertEqual(restored.data, raw)
                self.assertGreater(restored.options[backend.replace("-", "_") + "_vectors"], 0)
        with self.assertRaises(ValueError):
            codec.check_backend("falp-avx2", 32)

    def test_report_only_executed_decode_paths(self):
        from basebench.runner.execute import run

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            config = directory / "config.json"
            for selection, rows, expected in ((9, 4096, "falp-scalar"), (10, 4096, "rd")):
                with self.subTest(selection=selection, rows=rows):
                    (directory / "samples.csv").write_text("v\n" + "".join(f"{i % 39 * .125}\n" for i in range(rows)))
                    config.write_text(json.dumps({"selection": selection, "execution": {"backend": "falp-scalar"},
                        "input": {"source": {"path": "samples.csv", "format": "csv", "header": True,
                                             "columns": ["v"], "dtype": "float64"}}}))
                    result = run(ROOT, config, directory / expected)
                    options = result["codec_options"]
                    self.assertEqual(options["decode_policy"], "falp-scalar")
                    self.assertEqual(result["execution"]["backend"], expected)
                    self.assertEqual(options["decode_paths"], [expected])
                    counts = options["encode_counts"]
                    self.assertEqual(counts[{"falp-scalar": "alp_groups", "rd": "rd_groups"}[expected]], 1)
                    self.assertEqual(counts["coded_vectors"], (rows + 1023) // 1024)
                    stages = {stage["name"]: stage for stage in result["performance"]["stages"]}
                    self.assertEqual(stages["codec_encode"]["rowgroups"], counts)
                    self.assertEqual(stages["codec_decode"]["decode_paths"], [expected])

    def test_tail_padding_is_measured_separately_and_recovers_exact_rows(self):
        from basebench.runner.execute import check, recover, run

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "samples.csv").write_text("v\n" + "0.125\n" * 1024 + "7.5\n")
            config = directory / "config.json"
            for selection in CODECS:
                config.write_text(json.dumps({"selection": selection, "repetitions": 1, "input": {"source": {
                    "path": "samples.csv", "format": "csv", "header": True, "dtype": "float64"}}}))
                with self.subTest(selection=selection):
                    check(config, ROOT)
                    out = directory / selection
                    report = run(ROOT, config, out)
                    self.assertEqual(report["codec_options"]["encode_counts"]["coded_vectors"], 2)
                    stages = {stage["name"]: stage for stage in report["performance"]["stages"]}
                    padding = stages["alp_pad_tail_vector"]
                    self.assertEqual(tuple(padding[k] for k in ("input_bytes", "output_bytes", "allocated_bytes",
                                     "temporary_peak_bytes", "padding_bytes")), (8, 8192, 0, 8192, 8184))
                    self.assertEqual(padding["samples"][0]["temporary_peak_bytes"], 8192)
                    self.assertEqual(padding["samples"][0]["padding_bytes"], 8184)
                    dest = out / "values.bin"
                    recover(ROOT, out, dest)
                    self.assertEqual(dest.read_bytes(), struct.pack("<d", 0.125)*1024 + struct.pack("<d", 7.5))

    def test_npy_preserves_nonfinite_float_words(self):
        from basebench.runner.execute import recover, run

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            config = directory / "config.json"
            for width, fmt, words in ((32, "I", [0x7f800000, 0x7f800001, 0xffc00015, 0x80000000]),
                                      (64, "Q", [0x7ff0000000000000, 0x7ff0000000000001,
                                                 0xfff8000000000015, 0x8000000000000000])):
                raw = struct.pack(f"<4{fmt}", *words) * 256
                header = repr({"descr": f"<f{width // 8}", "fortran_order": False, "shape": (1024,)}).encode()
                header += b" " * (-(len(header) + 11) % 64) + b"\n"
                (directory / "samples.npy").write_bytes(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header + raw)
                for selection in CODECS:
                    with self.subTest(width=width, selection=selection):
                        config.write_text(json.dumps({"selection": selection, "repetitions": 1,
                            "input": {"source": {"path": "samples.npy", "format": "npy"}}}))
                        out = directory / f"{width}-{selection}"
                        restored = out / "restored.bin"
                        record = run(ROOT, config, out)
                        stage = next(stage for stage in record["performance"]["stages"] if stage["name"] == "codec_decode")
                        self.assertEqual(stage["native_threads"], 1)
                        if selection == "10":
                            self.assertEqual(stage["backend"], "rd")
                        self.assertIn(stage["backend"], ("rd", "falp-scalar", "falp-avx2", "falp-avx512bw"))
                        report = recover(ROOT, out, restored)
                        header, native, copy = report["performance"]["stages"]
                        self.assertEqual([s["name"] for s in (header, native, copy)],
                                         ["alp_inspect_header", "codec_decode", "alp_copy_output"])
                        self.assertEqual((header["input_bytes"], header["copied_bytes"]), (7, 0))
                        self.assertEqual((native["decode_policy"], native["decode_paths"]), ("scalar-unfused", ["rd"] if native["backend"] == "rd" else ["scalar-unfused"]))
                        self.assertEqual(copy["copied_bytes"], len(raw))
                        self.assertEqual(restored.read_bytes(), raw)


if __name__ == "__main__":
    unittest.main()
