import json
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from basebench.runner import serf
from basebench.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


class SerfTests(unittest.TestCase):
    def test_native_float_widths_and_block_framing(self):
        for selection in serf.CODECS:
            for dtype, fmt in (("float32", "f"), ("float64", "d")):
                with self.subTest(selection=selection, dtype=dtype):
                    raw = struct.pack(f"<70000{fmt}", *(0.25 + i * 0.0001 for i in range(70000)))
                    codec = serf.Codec(ROOT, selection)
                    opts = serf.options(selection, dtype, {"window": 1024} if selection == "12" else {})
                    frame, batch = codec.encode(raw, dtype, 70000, opts)
                    online_frame, online = codec.encode(raw, dtype, 70000, {**opts, "append_values": 1024})
                    restored, decoded = codec.decode(frame, dtype, 70000)
                    self.assertEqual(online_frame, frame)
                    self.assertEqual(online.block_bits, batch.block_bits)
                    self.assertEqual(len(batch.block_bits), 2)
                    offset = 5 + serf.HEADERS[selection][1].size
                    for bits in batch.block_bits:
                        (byte_count,) = struct.unpack_from("<I", frame, offset)
                        self.assertEqual((bits + 7) // 8, byte_count)
                        offset += 4 + byte_count
                    self.assertEqual(offset, len(frame))
                    self.assertEqual((batch.native_calls, decoded.native_calls), (2, 2))
                    self.assertEqual(online.native_calls, 73)
                    for measured, direction, total, calls in (
                        (batch, "forward", len(raw), 2), (online, "forward", len(raw), 69),
                        (decoded, "reverse", batch.payload_bytes, 2),
                    ):
                        stages = {s["name"]: s for s in serf.stage_records(direction, [measured, measured])}
                        borrowed = stages["serf_input_blocks"]
                        self.assertEqual(borrowed["calls"], 2 * calls)
                        for sample in borrowed["samples"]:
                            self.assertEqual(sample["calls"], calls)
                            self.assertEqual((sample["input_bytes"], sample["output_bytes"]), (total, total))
                            self.assertEqual((sample["copied_bytes"], sample["allocated_bytes"],
                                              sample["temporary_peak_bytes"]), (0, 0, 0))
                        output = stages["serf_output_blocks"]
                        size = len(raw) if direction == "reverse" else batch.payload_bytes
                        self.assertEqual(output["calls"], 4)
                        self.assertEqual((output["copied_bytes"], output["allocated_bytes"],
                                          output["temporary_peak_bytes"]), (size, size, size))
                        framing = stages["serf_frame"]
                        if direction == "reverse":
                            self.assertEqual((framing["copied_bytes"], framing["allocated_bytes"]), (0, 0))
                            join = stages["serf_join_values"]
                            self.assertEqual((join["copied_bytes"], join["allocated_bytes"]), (len(raw), len(raw)))
                        else:
                            self.assertEqual(framing["copied_bytes"], batch.payload_bytes)
                            self.assertEqual(framing["allocated_bytes"], 2 * len(frame) - batch.payload_bytes)
                    self.assertEqual(batch.effective_epsilon, decoded.effective_epsilon)
                    self.assertEqual(len(frame) - batch.payload_bytes, 5 + serf.HEADERS[selection][1].size + 8)
                    quality = serf.quality(raw, restored, dtype, opts["epsilon"], batch.effective_epsilon)
                    self.assertLessEqual(quality["max_abs_error"], 0.001000001)

    def test_qt_configured_block_size_uses_native_row_counts(self):
        codec = serf.Codec(ROOT, "13")
        raw = struct.pack("<9d", *(2 + i * 0.0001 for i in range(9)))
        setup = serf.options("13", "float64", {"block_values": 4})
        frame, stats = codec.encode(raw, "float64", 9, setup)
        self.assertEqual(stats.blocks, 3)
        offset = 5 + serf.HEADERS["13"][1].size
        expected = []
        for first, count in ((0, 4), (4, 4), (8, 1)):
            size, = struct.unpack_from("<I", frame, offset)
            self.assertEqual(struct.unpack_from(">H", frame, offset + 4), (count,))
            source = raw[8 * first:8 * (first + count)]
            block, _ = codec.encode(source, "float64", count, setup)
            self.assertEqual(frame[offset + 4:offset + 4 + size], block[29:])
            expected.append(codec.decode(block, "float64", count)[0])
            offset += 4 + size
        self.assertEqual(offset, len(frame))
        self.assertEqual(codec.decode(frame, "float64", 9)[0], b"".join(expected))
        with self.assertRaisesRegex(ValueError, "row or block count differs"):
            codec.decode(frame[:29] + b"\x00\x03" + frame[31:], "float64", 9)
        self.assertEqual(serf.options("13", "float64", {})["block_values"], 65535)
        for selection, count in (("12", 0), ("13", 0), ("13", 65536)):
            with self.subTest(selection=selection, count=count), self.assertRaisesRegex(ValueError, "block_values"):
                serf.options(selection, "float64", {"block_values": count})

    def test_qt_reuses_equal_size_blocks_and_resets_before_short_tail(self):
        for dtype, code in (("float32", "f"), ("float64", "d")):
            with self.subTest(dtype=dtype):
                codec = serf.Codec(ROOT, "13")
                values = [i * 0.125 for i in range(64)] + [-i * 0.5 for i in range(64)] + [11.25]
                raw = struct.pack(f"<129{code}", *values)
                settings = serf.options("13", dtype, {"block_values": 64})
                batch, _ = codec.encode(raw, dtype, 129, settings)
                streamed, _ = codec.encode(raw, dtype, 129, settings | {"append_values": 17})
                self.assertEqual(batch, streamed)
                recovered, _ = codec.decode(batch, dtype, 129)
                expected = bytearray()
                width = serf.WIDTHS[dtype]
                for first, rows in ((0, 64), (64, 64), (128, 1)):
                    part, _ = codec.encode(raw[first * width:(first + rows) * width], dtype, rows, settings)
                    restored, _ = codec.decode(part, dtype, rows)
                    expected.extend(restored)
                self.assertEqual(recovered, bytes(expected))

    def test_xor_configured_blocks_decode_through_native_end_markers(self):
        codec = serf.Codec(ROOT, "12")
        raw = struct.pack("<513d", *(0.25 + i * 0.0001 for i in range(513)))
        params = {"block_values": 64, "window": 128}
        settings = serf.options("12", "float64", params)
        frame, stats = codec.encode(raw, "float64", 513, settings)
        self.assertEqual(stats.blocks, 9)
        streamed, _ = codec.encode(raw, "float64", 513, {**settings, "append_values": 17})
        self.assertEqual(frame, streamed)
        restored, decoded = codec.decode(frame, "float64", 513)
        self.assertEqual(decoded.blocks, 9)
        self.assertEqual(len(restored), len(raw))
        self.assertLessEqual(serf.quality(raw, restored, "float64", 0.001, stats.effective_epsilon)["max_abs_error"],
                             0.001000001)
        wrong_rows = frame[:17] + struct.pack("<Q", 514) + frame[25:]
        with self.assertRaisesRegex(ValueError, "row or block count differs"):
            codec.decode(wrong_rows, "float64", 514)

    def test_observed_error_and_stage_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "values.txt").write_text("16384.029296875\n")
            cfg = root / "config.json"
            doc = {"selection": 13, "repetitions": 2, "input": {"source": {
                "path": "values.txt", "format": "txt", "header": False, "columns": [0], "dtype": "float32"}}}
            cfg.write_text(json.dumps(doc))
            info = check(cfg, ROOT)
            output = root / "run"
            record = run(ROOT, cfg, output)
            quality = record["serf_quality"]
            self.assertEqual(quality["requested_epsilon"], 0.001)
            self.assertEqual(quality["effective_epsilon"], info["effective_epsilon"])
            self.assertEqual(quality["max_abs_error"], 0.001953125)
            self.assertNotIn("error_bound", record)
            self.assertEqual(record["payload_bytes"], record["native_payload_bytes"] +
                             record["frame_header_bytes"] + record["frame_block_directory_bytes"])
            stages = {(stage["name"], stage["direction"]): stage for stage in record["performance"]["stages"]}
            self.assertEqual(stages["serf_frame", "forward"]["scope"], "framing")
            self.assertEqual(stages["serf_output_blocks", "reverse"]["temporary_peak_bytes"], 4)
            self.assertEqual(stages["codec_encode", "forward"]["output_bytes"], record["native_payload_bytes"])
            self.assertEqual(stages["codec_encode", "forward"]["cpu_ns"], record["encode_cpu_ns_median"])
            restored = root / "restored.bin"
            subprocess.run([ROOT / "bin/basebench", "recover", "--run", output, "--output", restored],
                           check=True, capture_output=True)
            self.assertEqual(restored.read_bytes(), struct.pack("<f", 16384.03125))

    def test_qt_wide_gamma_payload(self):
        codec = serf.Codec(ROOT, "13")
        raw = struct.pack("<d", 10000000000000.045)
        frame, _ = codec.encode(raw, "float64", 1, serf.options("13", "float64", {}))
        expected = bytes.fromhex("00013f505e1c15097c81000000000000047201a25b073ea0")
        self.assertEqual(frame[29:], expected)
        restored, _ = codec.decode(frame, "float64", 1)
        self.assertEqual(restored, raw)

    def test_qt_gamma_width_just_below_a_power_of_two(self):
        codec = serf.Codec(ROOT, "13")
        raw = struct.pack("<d", (1 << 51) + 1)
        settings = serf.options("13", "float64", {"epsilon": 0.5 / 0.999})
        frame, encoded = codec.encode(raw, "float64", 1, settings)
        self.assertEqual(encoded.block_bits, [80 + 103])
        self.assertEqual(codec.decode(frame, "float64", 1)[0], raw)

    def test_xor_grows_output_for_a_block_larger_than_its_history(self):
        codec = serf.Codec(ROOT, "12")
        values = [((i * 2654435761) % (1 << 32)) / 10000 for i in range(513)]
        raw = struct.pack("<513f", *values)
        settings = serf.options("12", "float32", {"window": 32})
        frame, batch = codec.encode(raw, "float32", 513, settings)
        self.assertGreater(batch.payload_bytes, 172)
        online_frame, online = codec.encode(raw, "float32", 513, {**settings, "append_values": 17})
        self.assertEqual((online_frame, online.block_bits), (frame, batch.block_bits))
        self.assertEqual(len(codec.decode(frame, "float32", 513)[0]), len(raw))

    def test_rejects_truncated_native_block(self):
        for selection in serf.CODECS:
            with self.subTest(selection=selection):
                codec = serf.Codec(ROOT, selection)
                raw = struct.pack("<64d", *(float(i) for i in range(64)))
                settings = serf.options(selection, "float64", {})
                frame, batch = codec.encode(raw, "float64", 64, settings)
                offset = 5 + serf.HEADERS[selection][1].size
                size = batch.payload_bytes - 1
                truncated = frame[:offset] + struct.pack("<I", size) + frame[offset + 4:-1]
                with self.assertRaisesRegex(RuntimeError, "truncated Serf stream"):
                    codec.decode(truncated, "float64", 64)

    def test_completed_frames_remain_valid_after_later_blocks(self):
        for selection in serf.CODECS:
            for dtype, fmt in (("float32", "f"), ("float64", "d")):
                with self.subTest(selection=selection, dtype=dtype):
                    codec = serf.Codec(ROOT, selection)
                    settings = serf.options(selection, dtype, {"block_values": 64})
                    raw = struct.pack(f"<193{fmt}", *(i * 0.125 for i in range(193)))
                    frame, stats = codec.encode(raw, dtype, 193, settings)
                    restored, _ = codec.decode(frame, dtype, 193)
                    other = struct.pack(f"<129{fmt}", *(-i * 0.25 for i in range(129)))
                    codec.encode(other, dtype, 129, {**settings, "append_values": 17})
                    replay, measured = codec.encode(raw, dtype, 193, settings)
                    self.assertEqual(replay, frame)
                    self.assertEqual(measured.block_bits, stats.block_bits)
                    self.assertEqual(codec.decode(frame, dtype, 193)[0], restored)

    def test_only_xor_accepts_window_and_adjustment(self):
        for name, value in (("window", 4096), ("adjustment", 0)):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, name):
                serf.options("13", "float64", {name: value})

    def test_adjustment_validation(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "values.txt").write_text("0.125\n0.25\n")
            cfg = root / "config.json"
            doc = {"selection": 12, "repetitions": 1, "params": {"adjustment": 2}, "input": {"source": {
                "path": "values.txt", "format": "txt", "header": False, "columns": [0], "dtype": "float64"}}}
            cfg.write_text(json.dumps(doc))
            self.assertEqual(check(cfg, ROOT)["adjustment"], 2)
            self.assertEqual(run(ROOT, cfg, root / "valid")["codec_options"]["adjustment"], 2)
            doc["input"]["source"]["dtype"] = "float32"
            cfg.write_text(json.dumps(doc))
            for fn in (lambda: check(cfg, ROOT), lambda: run(ROOT, cfg, root / "invalid")):
                with self.assertRaisesRegex(ValueError, "adjustment is supported only for float64"):
                    fn()
