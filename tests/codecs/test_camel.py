import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.inputs.assessment import SourceInputReject
from basebench.runner.camel import Codec, HEADER
from basebench.runner.execute import check, run


ROOT = Path(__file__).resolve().parents[2]


class CamelTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)

    def config(self, name, dtype, csv, **options):
        source = self.work / f'{name}.csv'
        source.write_text(csv)
        path = self.work / f'{name}.json'
        path.write_text(json.dumps({'selection': 89, 'repetitions': 2,
            'input': {'source': {'path': source.name, 'format': 'csv', 'header': True, 'dtype': dtype}},
            **options}))
        return path, source

    def recover(self, output):
        target = self.work / 'restored.bin'
        subprocess.run([ROOT / 'bin/basebench', 'recover', '--run', output, '--output', target],
                       check=True, capture_output=True, text=True)
        return target.read_bytes()

    def test_java_payload_and_reconstruction(self):
        # Camel.java and CamelDecompressor.java at c4b55c2226163b0bfb6c330aa78b7c0a97d872b3.
        values = (-0.0004, -0.001, 0.002, -0.008, 0.032, 0.125, 0.5, 0.99,
                  0.25, 1.23456, 2.9999, -5.9999, 3., 65538., 3.)
        expected = (-0.0, -0.001, 0.002, -0.008, 0.032, 0.125, 0.5, 0.99,
                    0.25, 1.235, 2., -5., 3., 65538., 3.)
        payload = bytes.fromhex('800000000000000030d8a32459a0b48a62bf8ad0d4fbb40cf07c00200fffff81dffff000')
        codec = Codec(ROOT)
        rows = len(values)
        frame = HEADER.pack(b'CML1', rows, rows) + payload
        self.assertEqual(codec.encode(struct.pack(f'<{rows}d', *values), rows, rows).data, frame)
        self.assertEqual(codec.decode(frame, rows).data, struct.pack(f'<{rows}d', *expected))
        with self.assertRaisesRegex(ValueError, 'payload'):
            codec.decode(frame[:-1], rows)
        with self.assertRaisesRegex(ValueError, 'header'):
            codec.decode(frame, rows + 1)

    def test_run_and_independent_recovery_with_short_final_block(self):
        config, source = self.config('series', 'float64', 'v\n1.23456\n2.9999\n100000.125\n',
                                     params={'block_values': 2})
        self.assertEqual(check(config, ROOT)['time_delivery'], 'V')
        output = self.work / 'run'
        record = run(ROOT, config, output)
        frame = (output / 'frame.bin').read_bytes()
        self.assertEqual(HEADER.unpack_from(frame), (b'CML1', 3, 2))
        self.assertFalse(record['recovery_exact'])
        self.assertAlmostEqual(record['quality']['max_abs_error'], 0.9999)
        stages = {s['name']: s for s in record['performance']['stages']}
        native = len(frame) - HEADER.size
        self.assertEqual(stages['codec_encode']['output_bytes'], native)
        self.assertEqual(stages['codec_decode']['input_bytes'], native)
        self.assertEqual(stages['codec_decode']['blocks'], 2)
        for name in ('camel_frame_pack', 'camel_frame_unpack'):
            self.assertEqual(stages[name]['scope'], 'framing')
            self.assertEqual(stages[name]['calls'], 2)
        source.unlink()
        self.assertEqual(self.recover(output), struct.pack('<3d', 1.235, 2., 100000.125))

    def test_framework_delivers_columns_in_source_order(self):
        config, source = self.config('table', 'float64', 'a,b\n1.23456,100000.125\n2.5,100001.25\n')
        self.assertEqual(tuple(check(config, ROOT)['shape']), (2, 2))
        output = self.work / 'run'
        run(ROOT, config, output)
        source.unlink()
        self.assertEqual(self.recover(output), struct.pack('<4d', 1.235, 100000.125, 2.5, 100001.25))

    def test_timestamped_input_requires_explicit_value_only_delivery(self):
        config, _ = self.config('timed', 'float64', 't,a,b\n1700000000000,1.25,2.5\n')
        doc = json.loads(config.read_text())
        doc['input']['source']['time'] = {'column': 't', 'unit': 'unix_ms'}
        config.write_text(json.dumps(doc))
        with self.assertRaisesRegex(SourceInputReject, 'only value delivery'):
            check(config, ROOT)
        with self.assertRaisesRegex(SourceInputReject, 'only value delivery'):
            run(ROOT, config, self.work / 'run')
        doc['delivery'] = {'time_mode': 'only-v'}
        config.write_text(json.dumps(doc))
        self.assertEqual(check(config, ROOT)['time_delivery'], 'V')

    def test_check_and_run_reject_unsupported_input(self):
        cases = [('float32', 'v\n1.5\n', 'requires float64'),
                 ('int64', 'v\n1\n', 'requires float64'),
                 ('float64', 'v\n0\n65536\n', 'integer delta'),
                 ('float64', 'v\n0\n-65536\n', 'integer delta'),
                 ('float64', 'v\n2147483647.25\n', 'INT32_MAX')]
        output = self.work / 'run'
        for i, (dtype, csv, message) in enumerate(cases):
            with self.subTest(dtype=dtype, csv=csv):
                config, _ = self.config(str(i), dtype, csv)
                with self.assertRaisesRegex(SourceInputReject, message):
                    check(config, ROOT)
                with self.assertRaisesRegex(SourceInputReject, message):
                    run(ROOT, config, output)
                self.assertFalse(output.exists())

    def test_check_and_run_reject_nonfinite_binary64(self):
        source = self.work / 'values.npy'
        config = self.work / 'input.json'
        config.write_text(json.dumps({'selection': 89, 'input': {'source': {
            'path': source.name, 'format': 'npy'}}}))
        header = b"{'descr': '<f8', 'fortran_order': False, 'shape': (2,)}"
        header += b' ' * (-(len(header) + 11) % 64) + b'\n'
        prefix = b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header
        output = self.work / 'run'
        for value in (float('nan'), float('inf'), -float('inf')):
            with self.subTest(value=value):
                source.write_bytes(prefix + struct.pack('<2d', 0., value))
                with self.assertRaisesRegex(SourceInputReject, 'finite value'):
                    check(config, ROOT)
                with self.assertRaisesRegex(SourceInputReject, 'finite value'):
                    run(ROOT, config, output)
                self.assertFalse(output.exists())

    def test_native_encoder_rejects_invalid_values(self):
        codec = Codec(ROOT)
        for value in (float('nan'), float('inf'), -float('inf'), 2147483647.25):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'finite values'):
                codec.encode(struct.pack('<2d', 0., value), 2, 1000)
        with self.assertRaisesRegex(ValueError, 'integer delta'):
            codec.encode(struct.pack('<2d', -2147483647., 2147483647.), 2, 1000)
