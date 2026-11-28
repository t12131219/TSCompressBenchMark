import json
from pathlib import Path
import struct
import tempfile
import unittest

from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class KangarooTests(unittest.TestCase):
    def test_empty_native_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            raw = b"{'descr': '<f8', 'fortran_order': False, 'shape': (0,), }"
            header = raw + b' ' * (-(len(raw) + 11) % 64) + b'\n'
            cases = (('csv', False, b''), ('csv', True, b'value_1\n'),
                     ('txt', True, b'value_1\n'),
                     ('npy', None, b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header))
            for index, (fmt, has_header, data) in enumerate(cases):
                with self.subTest(format=fmt, header=has_header):
                    path = work/f'empty.{fmt}'
                    path.write_bytes(data)
                    source = {'format': fmt, 'path': str(path), 'dtype': 'float64'}
                    if has_header is not None:
                        source['header'] = has_header
                    cfg = work/'config.json'
                    cfg.write_text(json.dumps(dict(selection=86, input={'source': source}, repetitions=1)))
                    dest = work/str(index)
                    run(ROOT, cfg, dest)
                    frame = (dest/'frame.bin').read_bytes()
                    self.assertEqual(len(frame), 40)
                    self.assertEqual(frame[:4], b'KANG')
                    output = work/f'restored-{index}.bin'
                    self.assertEqual(recover(ROOT, dest, output)['rows'], 0)
                    self.assertEqual(output.read_bytes(), b'')

    def test_history_modes_and_binary64_recovery(self):
        patterns = (0x8000000000000000, 0, 1, 0x8000000000000001,
                    0x7ff0000000000000, 0xfff0000000000000, 0x7ff8000000001234, 0x7ff0000000001234)
        words = b''.join(struct.pack('<Q', word) for word in patterns + patterns[::-1] * 4)
        header = b"{'descr': '<f8', 'fortran_order': False, 'shape': (40,), }"
        header += b' ' * (-(len(header) + 11) % 64) + b'\n'
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'bits.npy').write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + words)
            cfg = work/'config.json'
            doc = {'selection': 86, 'input': {'source': {'path': 'bits.npy', 'format': 'npy'}}, 'repetitions': 1}
            for index, (window, mode, erasure) in enumerate(((1, 'fast', 1), (17, 'compact', 0), (65536, 'compact', 1))):
                with self.subTest(window=window, mode=mode, erasure=erasure):
                    params = {'history_window': window, 'reference_mode': mode, 'use_erasure': erasure}
                    cfg.write_text(json.dumps({**doc, 'params': params}))
                    self.assertEqual(check(cfg, ROOT)['history_window'], window)
                    dest = work/str(index)
                    run(ROOT, cfg, dest)
                    frame = (dest/'frame.bin').read_bytes()
                    self.assertEqual(frame[:4], b'KANG')
                    self.assertEqual(frame[5], erasure | (2 if mode == 'compact' else 0))
                    self.assertEqual(struct.unpack_from('<I', frame, 8)[0], window)
                    cfg.unlink()
                    recover(ROOT, dest, work/'restored.bin')
                    self.assertEqual((work/'restored.bin').read_bytes(), words)
            for params in ({'history_window': 0}, {'history_window': 65537}, {'reference_mode': 'other'}, {'use_erasure': 2}):
                with self.subTest(params=params), self.assertRaises(ValueError):
                    cfg.write_text(json.dumps({**doc, 'params': params}))
                    check(cfg, ROOT)
