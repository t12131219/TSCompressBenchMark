import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner import series
from basebench.runner.execute import run
from basebench.runner.transforms import Codec, options

ROOT = Path(__file__).resolve().parents[2]


class PaaSegmentTests(unittest.TestCase):
    def test_fixed_segments_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work/'values.csv'
            source.write_text('value\n0\n2\n4\n6\n8\n10\n12\n14\n')
            config = work/'input.json'
            config.write_text(json.dumps({'selection':61,'params':{'segments':2,'block_rows':5},'repetitions':1,
                  'input':{'source':{'path':source.name,'format':'csv','header':True,'dtype':'float64','columns':['value']}}}))
            output = work/'run'
            result = run(ROOT, config, output)
            payload = (output/'frame.bin').read_bytes()
            self.assertEqual(result['codec_options']['segments'], 2)
            self.assertEqual(struct.unpack_from('<6I', payload, 4), (2,8,13,5,2,0))
            self.assertEqual(struct.unpack_from('<4I', payload, 40), (5,5,2,2))
            self.assertEqual(struct.unpack_from('<4I', payload, 80), (3,3,2,2))
            source.unlink()
            restored = work/'restored.bin'
            metadata = json.loads(subprocess.check_output([ROOT/'bin/basebench','recover','--run',output,
                                                          '--output',restored], cwd=work))
            self.assertEqual(metadata['rows'], 8)
            for actual, expected in zip(struct.unpack('<8d',restored.read_bytes()), (1.6,1.6,4,6.4,6.4,32/3,12,40/3)):
                self.assertAlmostEqual(actual, expected)

    def test_count_cannot_exceed_shortest_block(self):
        values = struct.pack('<7d', *range(7))
        with self.assertRaisesRegex(ValueError, 'including the tail'):
            options('61', {'segments':3, 'block_rows':5}, values)
        with self.assertRaisesRegex(ValueError, 'fixed segment count'):
            options('61', {'segments':3, 'keep_fraction':.5}, values)
        with self.assertRaisesRegex(ValueError, 'PAA option'):
            options('52', {'segments':3}, values)

    def test_full_window_beyond_65536_rows(self):
        codec = Codec(ROOT, '61')
        rows = 65541
        values = struct.pack('<d', 1.)*rows
        settings = options('61', {'segments':7}, values)
        self.assertEqual(settings['block_rows'], rows)
        frame = codec.encode(values, rows, settings).data
        self.assertEqual(len(frame), 140)
        self.assertEqual(codec.decode(frame, rows).data, values)

    def test_tsf2_accepts_large_finite_means_in_both_profiles(self):
        scale = 2. ** 800
        values = struct.pack('<4d', scale, scale, -scale, -scale)
        codec = Codec(ROOT, '61')
        for params in ({'segments': 2}, {'keep_fraction': .5, 'block_rows': 4}):
            with self.subTest(params=params):
                settings = series.inspect('61', values, 4, params, None)
                frame = codec.encode(values, 4, settings).data
                self.assertEqual(struct.unpack_from('<4I', frame, 40), (4, 4, 2, 2))
                self.assertEqual(list(struct.iter_unpack('<Id', frame[56:])), [(0, scale), (1, -scale)])
                self.assertEqual(codec.decode(frame, 4).data, values)

    def test_tsf2_rejects_segment_sums_that_overflow(self):
        values = struct.pack('<d', 2. ** 1023) * 2
        codec = Codec(ROOT, '61')
        for params in ({'segments': 1}, {'keep_fraction': .5, 'block_rows': 2}):
            with self.subTest(params=params):
                settings = series.inspect('61', values, 2, params, None)
                with self.assertRaisesRegex(RuntimeError, 'PAA encode'):
                    codec.encode(values, 2, settings)
