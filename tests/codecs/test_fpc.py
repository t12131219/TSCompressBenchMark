import json
import struct
import tempfile
import unittest
from pathlib import Path

from basebench.runner.execute import check, recover, run
from basebench.runner.fpc import FPC, HEADER

ROOT = Path(__file__).resolve().parents[2]


class FpcTests(unittest.TestCase):
    def test_float64_levels_round_trip(self):
        rows = 50001
        raw = b"".join(struct.pack("<d", float(i % 100) + .1) for i in range(rows))
        codec = FPC(ROOT)
        for level in (0, 20, 24):
            with self.subTest(level=level):
                encoded = codec.encode(raw, rows, level)
                self.assertEqual(HEADER.unpack_from(encoded.data), (b"FPC1", level, rows))
                decoded = codec.decode(encoded.data, rows)
                self.assertEqual(decoded.data, raw)
                self.assertGreater(encoded.timing.cpu_ns, 0)
                self.assertGreater(decoded.timing.cpu_ns, 0)

    def test_npy_preserves_binary64_words(self):
        words = [0x7ff0000000000000, 0xfff0000000000000, 0x7ff0000000000001,
                 0xfff8000000000015, 0x8000000000000000, 1, 0x7fefffffffffffff]
        raw = struct.pack("<7Q", *words)
        header = repr({"descr": "<f8", "fortran_order": False, "shape": (len(words),)}).encode()
        header += b" " * (-(len(header) + 11) % 64) + b"\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "values.npy").write_bytes(b"\x93NUMPY\x01\x00" + struct.pack("<H", len(header)) + header + raw)
            config = root / "config.json"
            config.write_text(json.dumps({"selection": 16, "repetitions": 1,
                "params": {"level": 4}, "input": {"source": {"path": "values.npy", "format": "npy"}}}))
            self.assertEqual(check(config, ROOT)["input_assessment"]["status"], "direct")
            output = root / "run"
            record = run(ROOT, config, output)
            self.assertTrue(record["recovery_exact"])
            target = root / "restored.bin"
            recover(ROOT, output, target)
            self.assertEqual(target.read_bytes(), raw)

    def test_check_rejects_unavailable_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'values.csv').write_text('v\n1.25\n')
            config = root / 'config.json'
            config.write_text(json.dumps({'selection': 16, 'version': 'basebench-v1', 'input': {
                'source': {'path': 'values.csv', 'format': 'csv', 'header': True, 'dtype': 'float64'}}}))
            with self.assertRaisesRegex(ValueError, 'does not provide version'):
                check(config, ROOT)

    def test_file_codec_does_not_accept_block_size_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "values.csv").write_text("v\n1.25\n2\n4\n")
            config = root / "run.json"
            config.write_text(json.dumps({"selection": 16, "params": {"block_values": 2},
                "input": {"source": {"path": "values.csv", "format": "csv", "header": True, "dtype": "float64"}}}))
            with self.assertRaisesRegex(ValueError, "unknown FPC parameters: block_values"):
                check(config, ROOT)
            output = root / "out"
            with self.assertRaisesRegex(ValueError, "unknown FPC parameters: block_values"):
                run(ROOT, config, output)
            self.assertFalse(output.exists())

    def test_file_odd_control_and_framing_measurement(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'values.csv').write_text('v\n1.25\n2\n4\n')
            config = root / 'run.json'
            config.write_text(json.dumps({'selection': 16, 'repetitions': 2, 'params': {'level': 4},
                'input': {'source': {'path': 'values.csv', 'format': 'csv', 'header': True,
                                     'columns': ['v'], 'dtype': 'float64'}}}))
            out = root / 'out'
            record = run(ROOT, config, out)
            frame = (out / 'frame.bin').read_bytes()
            payload = frame[HEADER.size:]
            self.assertEqual(payload[1 + 6 + 1] & 15, 0)
            # The low nibble for the absent fourth value has no effect on decoding.
            changed = bytearray(frame)
            changed[HEADER.size + 1 + 6 + 1] |= 15
            expected = struct.pack('<3d', 1.25, 2, 4)
            self.assertEqual(FPC(ROOT).decode(bytes(changed), 3).data, expected)
            stages = {stage['direction']: stage for stage in record['performance']['stages']
                      if stage['name'] == 'fpc_frame'}
            self.assertEqual({d: (s['input_bytes'], s['output_bytes']) for d, s in stages.items()},
                             {'forward': (len(payload), len(frame)), 'reverse': (len(frame), len(payload))})
            for stage in stages.values():
                self.assertEqual(stage['scope'], 'framing')
                self.assertEqual(stage['calls'], 2)
                self.assertGreater(stage['cpu_ns'], 0)
            self.assertEqual(stages['forward']['copied_bytes'], len(payload))
            self.assertEqual(stages['reverse']['copied_bytes'], 0)
            self.assertEqual(stages['reverse']['allocated_bytes'], 0)
            native = {s['direction']: s for s in record['performance']['stages'] if s['scope'] == 'native_codec'}
            self.assertEqual(native['forward']['output_bytes'], len(payload))
            self.assertEqual(native['reverse']['input_bytes'], len(payload))
            recover(ROOT, out, root / 'recovered.bin')
            self.assertEqual((root / 'recovered.bin').read_bytes(), expected)
