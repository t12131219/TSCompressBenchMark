import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import native

from basebench.runner.cameo import Codec, options
from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class DctTests(unittest.TestCase):
    def test_odd_window_coefficients_and_inverse(self):
        dct = Codec(ROOT, "53")
        raw = struct.pack("<5d", 0., 1., -0., 4., 8.)
        frame = dct.encode(raw, 5, options("53", {"fraction": 0.4})).data
        self.assertEqual(frame[:6], b"COF1\x05\x03")
        self.assertEqual(struct.unpack_from("<II", frame, 8), (5, 3))
        self.assertEqual(frame[32:].hex(), "41f1abb04e41174070f3247b81b517c0ca714a26dbed0840")
        self.assertEqual(dct.decode(frame, 5).data.hex(),
                         "3ea749453d22e43f2ef6588ded31cbbf34a749453d22e43ff030ebeb17c71040f82c2d2fe8091f40")

    def test_empty_prefix_keeps_actual_inverse_length(self):
        dct = Codec(ROOT, "53")
        rows = 4093
        for fraction in (0., 1e-5, 1.):
            with self.subTest(fraction=fraction):
                frame = dct.encode(struct.pack("<d", 1.0) * rows, rows, options("53", {"fraction": fraction})).data
                self.assertEqual(len(frame), 32)
                self.assertEqual(struct.unpack_from("<II", frame, 8), (rows, 0))
                raw = dct.decode(frame, rows).data
                self.assertEqual(sum(word == (1 << 63) for word, in struct.iter_unpack("<Q", raw)), 503)
                self.assertTrue(all(value == 0. for value, in struct.iter_unpack("<d", raw)))

    def test_long_window_is_one_transform(self):
        config = ROOT / "examples/dct-long-window.json"
        self.assertEqual(check(config, ROOT)["shape"], (65537, 1))
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            out, dest = work / "run", work / "restored.bin"
            record = run(ROOT, config, out)
            frame = (out / "frame.bin").read_bytes()
            self.assertEqual(struct.unpack_from("<II", frame, 8), (65537, 32769))
            self.assertEqual(len(frame), 32 + 8 * 32769)
            self.assertEqual(record["quality"]["compared_values"], 65537)
            meta = json.loads((out / "frame.json").read_bytes())
            self.assertEqual(meta["rows"], 65537)
            self.assertEqual(recover(ROOT, out, dest)["bytes"], 8 * 65537)

    def test_float32_coefficients_and_inverse(self):
        codec = Codec(ROOT, "53", "float32")
        raw = struct.pack("<5f", 0., 1., -0., 4., 8.)
        frame = codec.encode(raw, 5, options("53", {"fraction": 0.4})).data
        self.assertEqual(frame[:6], b"COF1\x05\x04")
        self.assertEqual(struct.unpack_from("<II", frame, 8), (5, 3))
        self.assertEqual(frame[32:].hex(), "750aba400cacbdc0da6e4740")
        self.assertEqual(codec.decode(frame, 5).data.hex(), "e311213f998f59bee211213fc0388640424ff840")
        with self.assertRaisesRegex(RuntimeError, "DCT decode"):
            Codec(ROOT, "53").decode(frame, 5)

    def test_frame_processing_is_excluded_from_transform_time(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            real_init = Codec.__init__
            for dtype, width in (("f32", 4), ("f64", 8)):
                with self.subTest(dtype=dtype):
                    config = ROOT / "examples" / f"dct-{dtype}.json"

                    def run_with_delay(delay):
                        elapsed = 0

                        def clock():
                            nonlocal elapsed
                            elapsed += 10
                            return elapsed

                        def init(codec, *args):
                            real_init(codec, *args)
                            for name in ("_header", "_unpack"):
                                def delayed(*args, fn=getattr(codec, name)):
                                    nonlocal elapsed
                                    elapsed += delay
                                    return fn(*args)
                                setattr(codec, name, delayed)

                        out = work / f"{dtype}-{delay}"
                        dest = out.with_suffix(".bin")
                        with (patch.object(Codec, "__init__", init),
                              patch.object(native.time, "perf_counter_ns", clock),
                              patch.object(native.time, "thread_time_ns", clock)):
                            record = run(ROOT, config, out)
                            recovery = recover(ROOT, out, dest)
                        return record, recovery, (out / "frame.bin").read_bytes(), dest.read_bytes()

                    fast, _, fast_frame, fast_data = run_with_delay(0)
                    slow, recovery, frame, data = run_with_delay(1000)
                    self.assertEqual((fast_frame, fast_data), (frame, data))
                    for name in ("encode_ns_median", "decode_ns_median", "encode_cpu_ns_median", "decode_cpu_ns_median",
                                 "encode_bytes_per_second", "decode_bytes_per_second"):
                        self.assertEqual(fast[name], slow[name])
                    def stages(record):
                        return {stage["name"]: stage for stage in record["performance"]["stages"]}
                    before, after, recovered = stages(fast), stages(slow), stages(recovery)
                    for name in ("dct_frame_pack", "dct_frame_unpack"):
                        self.assertEqual(after[name]["scope"], "framing")
                        for clock_name in ("wall_ns", "cpu_ns"):
                            self.assertEqual(after[name][clock_name] - before[name][clock_name], 1000)
                    rows, kept = struct.unpack_from("<II", frame, 8)
                    self.assertTrue(after["dct_frame_pack"]["in_place"])
                    self.assertEqual(after["dct_frame_pack"]["allocated_bytes"], 0)
                    self.assertEqual(after["dct_frame_pack"]["copied_bytes"], 0)
                    self.assertEqual(after["dct_frame_unpack"]["copied_bytes"], kept * width)
                    self.assertEqual(after["dct_frame_unpack"]["allocated_bytes"], rows * width)
                    self.assertEqual(after["codec_decode"]["allocated_bytes"], 0)
                    for name in ("dct_frame_unpack", "codec_decode", "copy_decoded_values"):
                        for key in ("input_bytes", "output_bytes", "copied_bytes", "allocated_bytes"):
                            self.assertEqual(after[name].get(key), recovered[name].get(key))

    def test_raw_float64_frame_requires_only_unpacking(self):
        codec = Codec(ROOT, "53")
        raw = struct.pack("<3d", 1., -0., -4.)
        frame = struct.pack("<4sBB2xIId8x", b"COF1", 5, 0, 3, 3, .5) + raw
        decoded = codec.decode(frame, 3)
        self.assertEqual(decoded.data, raw)
        self.assertEqual(decoded.timing, native.Timing(0, 0))

    def test_float32_example_preserves_dtype_and_frame_width(self):
        config = ROOT / "examples/dct-f32.json"
        self.assertEqual(check(config, ROOT)["dtype"], "float32")
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            out, dest = work / "run", work / "restored.bin"
            record = run(ROOT, config, out)
            self.assertEqual(record["value_bytes"], 513 * 4)
            self.assertEqual(record["quality"]["compared_values"], 513)
            frame = (out / "frame.bin").read_bytes()
            self.assertEqual(struct.unpack_from("<4sBB2xII", frame), (b"COF1", 5, 4, 513, 257))
            self.assertEqual(len(frame), 32 + 4 * 257)
            result = recover(ROOT, out, dest)
            self.assertEqual((result["dtype"], result["bytes"]), ("float32", 513 * 4))
            self.assertEqual(dest.read_bytes(), Codec(ROOT, "53", "float32").decode(frame, 513).data)
