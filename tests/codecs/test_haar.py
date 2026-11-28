from pathlib import Path
import struct
import tempfile
import unittest

from basebench.runner import series
from basebench.runner.execute import check, recover, run
from basebench.runner.transforms import BOUNDARIES, Codec, options

ROOT = Path(__file__).resolve().parents[2]


class HaarTests(unittest.TestCase):
    def test_odd_dwt_tail_and_boundary(self):
        codec = Codec(ROOT, '54')
        values = struct.pack('<3d', 1, 2, 7)
        for boundary, pair in {'symmetric': (14, 0), 'periodic': (8, 6),
                               'zero': (7, 7), 'reflect': (9, 5),
                               'antireflect': (19, -5), 'antisymmetric': (0, 14)}.items():
            with self.subTest(boundary=boundary):
                info = options('54', {'boundary': boundary, 'keep_fraction': 1}, values)
                frame = codec.encode(values, 3, info).data
                self.assertEqual(struct.unpack_from('<I', frame, 12)[0], 2 + BOUNDARIES[boundary])
                self.assertEqual(struct.unpack_from('<4I', frame, 40), (3, 3, 4, 4))
                coeff = [v for _, v in struct.iter_unpack('<Id', frame[56:])]
                for actual, expected in zip(coeff, (3, pair[0], -1, pair[1]), strict=True):
                    self.assertAlmostEqual(actual * 2**.5, expected)
                for actual, expected in zip(struct.unpack('<3d', codec.decode(frame, 3).data), (1, 2, 7)):
                    self.assertAlmostEqual(actual, expected)

    def test_multilevel_shapes_and_threshold(self):
        values = struct.pack('<5d', 1, 2, 3, 4, 5)
        for selection, count, expected_indices, expected_coarse_detail in (
            ('54', 7, range(7), -2), ('55', 8, range(8), -2),
            ('56', 7, (0, 1, 2, 4, 5), -2), ('57', 7, (0, 1, 2, 4, 5), -1.5),
        ):
            with self.subTest(selection=selection):
                codec = Codec(ROOT, selection)
                settings = options(selection, {'block_rows': 5, 'keep_fraction': 1, 'epsilon': .5}, values)
                frame = codec.encode(values, 5, settings).data
                self.assertEqual(struct.unpack_from('<4I', frame, 40), (5, 5, count, len(expected_indices)))
                pairs = dict(struct.iter_unpack('<Id', frame[56:]))
                self.assertEqual(list(pairs), list(expected_indices))
                self.assertAlmostEqual(pairs[2], expected_coarse_detail)
                restored = struct.unpack('<5d', codec.decode(frame, 5).data)
                if selection != '57':
                    for actual, expected in zip(restored, range(1, 6)):
                        self.assertAlmostEqual(actual, expected)
                else:
                    self.assertAlmostEqual(restored[0], 1.603553390593274)
                    self.assertAlmostEqual(restored[-1], 5)

    def test_soft_zero_threshold(self):
        codec = Codec(ROOT, '57')
        values = struct.pack('<3d', 1, 2, 7)
        config = {'epsilon': 0, 'boundary': 'periodic'}
        frame = codec.encode(values, 3, options('57', config, values)).data
        restored = struct.unpack('<3d', codec.decode(frame, 3).data)
        for actual, expected in zip(restored, (1, 2, 7)):
            self.assertAlmostEqual(actual, expected)
        config['boundary'] = 'symmetric'
        with self.assertRaisesRegex(RuntimeError, 'zero threshold requires nonzero detail'):
            codec.encode(values, 3, options('57', config, values))

    def test_reflect_rejects_singleton_at_explicit_depth(self):
        values = struct.pack('<5d', 1, 2, 3, 4, 5)
        with self.assertRaisesRegex(ValueError, 'at least two values'):
            options('55', {'boundary': 'reflect', 'block_rows': 4, 'level': 1}, values)
        with self.assertRaisesRegex(ValueError, 'Haar mode'):
            options('58', {'boundary': 'reflect'}, values)

    def test_rejects_zero_padded_tsf2(self):
        frame = bytes.fromhex(
            '54534632050000000500000001000000050000000300000001000000000000000000e03f40000000'
            '05000000080000000800000004000000000000000100000000001440010000000100000000000440'
            '0200000002000000000000c0030000000100000000000440'
        )
        with self.assertRaisesRegex(RuntimeError, 'DWT decode'):
            Codec(ROOT, '54').decode(frame, 5)

    def test_float32_frame_and_recovery_preserve_precision(self):
        for selection, name, boundary in (
            ('54', 'dwt', 'symmetric'), ('55', 'waveletpacket', 'periodic'),
            ('56', 'dwt-hard', 'reflect'), ('57', 'dwt-soft', 'antireflect'),
        ):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as directory:
                config = ROOT / f'examples/{name}-f32.json'
                output, dest = Path(directory) / 'run', Path(directory) / 'restored.bin'
                self.assertEqual(check(config, ROOT)['dtype'], 'float32')
                record = run(ROOT, config, output)
                frame = (output / 'frame.bin').read_bytes()
                self.assertEqual(struct.unpack_from('<3I', frame, 8), (513, 16 + BOUNDARIES[boundary], 175))
                at = 40
                for rows in (175, 175, 163):
                    count, transform_rows, _, kept = struct.unpack_from('<4I', frame, at)
                    self.assertEqual((count, transform_rows), (rows, rows))
                    at += 16 + 8 * kept
                self.assertEqual(at, record['payload_bytes'])
                self.assertEqual(at, len(frame))
                result = recover(ROOT, output, dest)
                self.assertEqual((result['dtype'], result['bytes']), ('float32', 513 * 4))
                self.assertEqual(dest.read_bytes(), Codec(ROOT, selection, 'float32').decode(frame, 513).data)
                with self.assertRaisesRegex(RuntimeError, 'decode'):
                    Codec(ROOT, selection).decode(frame, 513)

    def test_float32_reflection_uses_four_byte_rows(self):
        values = struct.pack('<3f', 1, 2, 7)
        settings = options('54', {'boundary': 'reflect', 'level': 1, 'keep_fraction': 1}, values, 'float32')
        codec = Codec(ROOT, '54', 'float32')
        frame = codec.encode(values, 3, settings).data
        self.assertEqual(struct.unpack_from('<4I', frame, 40), (3, 3, 4, 4))
        self.assertEqual(len(codec.decode(frame, 3).data), len(values))
        with self.assertRaisesRegex(ValueError, 'at least two values'):
            options('54', {'boundary': 'reflect', 'block_rows': 2, 'level': 1}, values, 'float32')

    def test_large_values_and_thresholds_use_the_input_precision(self):
        for dtype, spec, exponent in (('float32', 'f', 100), ('float64', 'd', 800)):
            for selection in ('54', '55', '56', '57'):
                with self.subTest(dtype=dtype, selection=selection):
                    scale = 2. ** exponent
                    raw = struct.pack('<2' + spec, scale, -scale)
                    params = {'keep_fraction': 1, 'level': 1}
                    if selection in ('56', '57'):
                        params['epsilon'] = 2 * scale
                    settings = series.inspect(selection, raw, 2, params, None, dtype)
                    codec = Codec(ROOT, selection, dtype)
                    frame = codec.encode(raw, 2, settings).data
                    restored = struct.unpack('<2' + spec, codec.decode(frame, 2).data)
                    if selection in ('56', '57'):
                        self.assertEqual(restored, (0., 0.))
                    else:
                        self.assertAlmostEqual(restored[0] / scale, 1., delta=2. ** -23)
                        self.assertAlmostEqual(restored[1] / scale, -1., delta=2. ** -23)

    def test_large_finite_inputs_can_overflow_a_retained_coefficient(self):
        for dtype, fmt, exponent in (('float32', '<f', 127), ('float64', '<d', 1023)):
            raw = struct.pack(fmt, 1.5 * 2. ** exponent) * 4
            for selection in ('54', '55', '56', '57'):
                with self.subTest(dtype=dtype, selection=selection):
                    settings = series.inspect(selection, raw, 4, {'keep_fraction': 1, 'level': 2}, None, dtype)
                    codec = Codec(ROOT, selection, dtype)
                    with self.assertRaisesRegex(RuntimeError, 'encode'):
                        codec.encode(raw, 4, settings)
