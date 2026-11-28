from pathlib import Path
import struct
import tempfile
import unittest

from basebench.runner import series
from basebench.runner.execute import check, recover, run
from basebench.runner.transforms import Codec, options

ROOT = Path(__file__).resolve().parents[2]


class SpectrumTests(unittest.TestCase):
    def test_binary32_examples_preserve_block_lengths_and_precision(self):
        for selection, name, algorithm, mode in (("52", "dft", 3, 14),
                                                   ("58", "dst-ii", 10, 15),
                                                   ("59", "hartley", 11, 14)):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as directory:
                config = ROOT / f"examples/{name}-f32.json"
                self.assertEqual(check(config, ROOT)["dtype"], "float32")
                out, dest = Path(directory) / "run", Path(directory) / "restored.bin"
                record = run(ROOT, config, out)
                frame = (out / "frame.bin").read_bytes()
                self.assertEqual(struct.unpack_from("<4s4I", frame), (b"TSF2", algorithm, 513, mode, 175))
                offset = 40
                for rows in (175, 175, 163):
                    length, transform_rows, capacity, count = struct.unpack_from("<4I", frame, offset)
                    self.assertEqual((length, transform_rows), (rows, rows))
                    self.assertEqual(capacity, 2 * (rows // 2 + 1) if selection == "52" else rows)
                    offset += 16 + 8 * count
                self.assertEqual(offset, len(frame))
                self.assertEqual(record["value_bytes"], 513 * 4)
                result = recover(ROOT, out, dest)
                self.assertEqual((result["dtype"], result["bytes"]), ("float32", 513 * 4))
                self.assertEqual(dest.read_bytes(), Codec(ROOT, selection, "float32").decode(frame, 513).data)
                with self.assertRaisesRegex(RuntimeError, "decode"):
                    Codec(ROOT, selection).decode(frame, 513)

    def test_binary32_retains_dc_without_precision_conversion(self):
        raw = struct.pack("<5f", 2., 2., 2., 2., 2.)
        for selection, count in (("52", 2), ("59", 1)):
            with self.subTest(selection=selection):
                codec = Codec(ROOT, selection, "float32")
                keep = 0.1 if selection == "52" else 0.
                frame = codec.encode(raw, 5, options(selection, {"keep_fraction": keep}, dtype="float32")).data
                first = struct.pack("<If", 0, 10.)
                self.assertEqual(frame[56:], first + (struct.pack("<If", 1, 0.) if count == 2 else b""))
                self.assertEqual(codec.decode(frame, 5).data, raw)

    def test_exact_length_profiles_accept_large_finite_inputs(self):
        for selection in ("52", "58", "59"):
            for dtype, fmt, exponent in (("float32", "<f", 100), ("float64", "<d", 800)):
                with self.subTest(selection=selection, dtype=dtype):
                    raw = struct.pack(fmt, 2. ** exponent)
                    settings = series.inspect(selection, raw, 1, {"keep_fraction": 1}, None, dtype)
                    codec = Codec(ROOT, selection, dtype)
                    frame = codec.encode(raw, 1, settings).data
                    self.assertEqual(codec.decode(frame, 1).data, raw)

    def test_spectrum_rejects_overflowed_retained_coefficients(self):
        for selection in ("52", "58", "59"):
            for dtype, fmt, exponent in (("float32", "<f", 127), ("float64", "<d", 1023)):
                with self.subTest(selection=selection, dtype=dtype):
                    raw = struct.pack(fmt, 2. ** exponent) * 2
                    settings = series.inspect(selection, raw, 2, {"keep_fraction": 1}, None, dtype)
                    with self.assertRaisesRegex(RuntimeError, "encode"):
                        Codec(ROOT, selection, dtype).encode(raw, 2, settings)


