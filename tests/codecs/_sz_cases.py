import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile

from tscb.inputs.assessment import SourceInputReject
from tscb.runner import sz
from tscb.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


class SzCases:
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.codec = self.module.Codec(ROOT)

    def config(self, dtype, rows, cols, values, params=None, *, time=False):
        names = [f'v{i}' for i in range(cols)]
        data = self.work / 'data.csv'
        data.write_text(','.join((['t'] if time else []) + names) + '\n' + ''.join(
            ','.join(map(str, ([i] if time else []) + values[i*cols:(i+1)*cols])) + '\n' for i in range(rows)))
        source = {'path': data.name, 'format': 'csv', 'header': True, 'dtype': dtype, 'columns': names}
        if time:
            source['time'] = {'column': 't', 'unit': 'unix_ms'}
        config = self.work / 'config.json'
        config.write_text(json.dumps({'selection': self.selection, 'repetitions': 2,
                                      'input': {'source': source}, 'params': params or {}}))
        return data, config

    def test_native_table_and_independent_recovery(self):
        rows, cols = 129, 3
        for dtype, bound in (('float32', 0.02), ('float64', 0.02), ('int32', 1.5)):
            with self.subTest(dtype=dtype):
                values = self.values(dtype, rows, cols)
                raw = self.pack(dtype, values)
                source, config = self.config(dtype, rows, cols, values, {'abs_error_bound': bound})
                out = self.work / dtype
                stats = run(ROOT, config, out)
                frame = (out / 'frame.bin').read_bytes()
                meta = json.loads((out / 'frame.json').read_text())
                self.assertEqual(len(meta['columns']), cols)
                self.assertEqual(stats['time_delivery'], 'V')
                self.assertEqual(stats['native_payload_bytes'], len(frame))
                stages = {s['name']: s for s in stats['performance']['stages']}
                self.assertTrue({'codec_encode', 'codec_decode', 'sz_copy_payload', 'copy_decoded_values'} <= stages.keys())
                self.assertEqual(stages['codec_encode']['calls'], 2)
                self.assertTrue(stats['sz_quality']['bound_met'])
                source.unlink()
                config.unlink()
                recovered = out.with_suffix('.bin')
                receipt = json.loads(subprocess.check_output([ROOT / 'bin/tscb', 'recover', '--run', out,
                                                              '--output', recovered]))
                self.assertEqual((receipt['rows'], receipt['dtype']), (rows, dtype))
                restored = recovered.read_bytes()
                self.assertEqual(restored, self.codec.decode(frame, dtype, rows, cols).data)
                self.assertEqual(len(restored), len(raw))
                self.assertLessEqual(max(abs(a-b) for a, b in zip(sz.unpack(dtype, raw), sz.unpack(dtype, restored))), bound)

    def test_3d_independent_recovery(self):
        rows, cols, shape = 35, 12, [5, 7, 12]
        dtype, bound = 'float64', .02
        values = self.values(dtype, rows, cols)
        source, config = self.config(dtype, rows, cols, values,
                                     {'abs_error_bound': bound, 'field_shape': shape})
        self.assertEqual(check(config, ROOT)['field_shape'], shape)
        output = self.work / 'field'
        record = run(ROOT, config, output)
        meta = json.loads((output / 'frame.json').read_text())
        self.assertEqual(record['codec_options']['field_shape'], shape)
        self.assertEqual(meta['codec_options']['field_shape'], shape)
        self.assertTrue(record['sz_quality']['bound_met'])
        source.unlink()
        config.unlink()
        target = output / 'recovered.bin'
        subprocess.run([ROOT / 'bin/tscb', 'recover', '--run', output, '--output', target], check=True, capture_output=True)
        restored = target.read_bytes()
        frame = (output / 'frame.bin').read_bytes()
        self.assertEqual(restored, self.codec.decode(frame, dtype, rows, cols, field_shape=shape).data)
        self.assertEqual(len(restored), rows * cols * 8)
        self.assertLessEqual(max(abs(a - b) for a, b in zip(values, sz.unpack(dtype, restored), strict=True)), bound)

    def test_invalid_field_shape(self):
        for shape in (None, [], '4', [1, 1, 1, 4], [True, 4], [0, 4], [2., 2], [2, 3]):
            with self.subTest(shape=shape):
                _, config = self.config('float64', 2, 2, [0., 1., 2., 3.], {'field_shape': shape})
                with self.assertRaisesRegex(ValueError, 'field_shape'):
                    check(config, ROOT)
                with self.assertRaisesRegex(ValueError, 'field_shape'):
                    run(ROOT, config, self.work / 'rejected')

    def test_modes(self):
        dtype = 'float64'
        rows, cols = 257, 3
        raw = self.pack(dtype, self.values(dtype, rows, cols))
        modes = {'ABS': {'abs_error_bound': .02}, 'REL': {'rel_error_bound': .01},
                 'ABS_AND_REL': {'abs_error_bound': .02, 'rel_error_bound': .01},
                 'ABS_OR_REL': {'abs_error_bound': .02, 'rel_error_bound': .01},
                 'PSNR': {'psnr': 35.}, **self.special}
        for mode, params in modes.items():
            with self.subTest(mode=mode):
                info = sz.options(self.codec.name, {'mode': mode, **params}, dtype, raw)
                frame = self.codec.encode(raw, dtype, rows, cols, info).data
                decoded = self.codec.decode(frame, dtype, rows, cols).data
                quality = sz.quality(raw, decoded, dtype, info)
                self.assertTrue(quality['bound_met'], quality)

    def test_integer_types_and_small_arrays(self):
        for dtype in sz.TYPE_CODES:
            for rows, cols in ((49, 7), (2, 2), (1, 1)):
                with self.subTest(dtype=dtype, rows=rows, cols=cols):
                    values = self.values(dtype, rows, cols)
                    raw = self.pack(dtype, values)
                    bound = .02 if dtype.startswith('float') else 1.5
                    info = sz.options(self.codec.name, {'abs_error_bound': bound}, dtype, raw)
                    frame = self.codec.encode(raw, dtype, rows, cols, info).data
                    result = self.codec.decode(frame, dtype, rows, cols).data
                    self.assertTrue(sz.quality(raw, result, dtype, info)['bound_met'])

    def test_invalid_input(self):
        _, config = self.config('float64', 2, 2, [0., 1., 2., 3.], time=True)
        with self.assertRaisesRegex(SourceInputReject, 'time axis'):
            check(config, ROOT)
        _, config = self.config('float16', 2, 1, [0., 1.])
        with self.assertRaisesRegex(SourceInputReject, 'requires homogeneous'):
            check(config, ROOT)
        for params in ({'mode': 'unsupported'}, {'abs_error_bound': 0}, {'mode': 'REL'},
                       {'mode': 'PSNR', 'psnr': float('inf')}, {'rel_error_bound': .1}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                sz.options(self.codec.name, params, 'float64', self.pack('float64', [0., 1.]))
        with self.assertRaisesRegex(SourceInputReject, 'finite'):
            sz.options(self.codec.name, {}, 'float64', self.pack('float64', [0., float('nan')]))
        with self.assertRaisesRegex(RuntimeError, 'encode failed'):
            self.codec.encode(b'\0' * 8, 'float64', 2, 2, {'mode': 'ABS', 'abs_error_bound': .01})

        with self.assertRaisesRegex(RuntimeError, 'decode failed'):
            self.codec.decode(b'not an SZ payload', 'float64', 257, 1)

    def test_native_payload_matches_upstream_api(self):
        archive_dir = Path(os.environ.get('BUILD_DIR', ROOT / 'build')) / 'native/codecs' / (self.codec.name.lower()+'-native')
        source_dir = ROOT / 'native/codecs' / (self.codec.name.lower()+'-native') / 'upstream'
        exe = self.work / 'reference'
        sources = ROOT / 'tests/codecs/native'
        if self.selection == 91:
            command = ['cc', '-I' + str(source_dir / 'include'), '-I' + str(archive_dir),
                       sources / 'sz2_reference.c', archive_dir / 'libtscb_sz2_core.a', '-lm']
        else:
            command = ['c++', '-std=c++17', '-O1', '-DSZ3_DEBUG_TIMINGS=0', '-I' + str(source_dir / 'include'),
                       '-I' + str(source_dir / 'zstd/lib'), '-I' + str(archive_dir / 'include'),
                       sources / 'sz3_reference.cpp', archive_dir / 'upstream/zstd/libsz3_zstd.a']
        subprocess.run([*command, '-o', exe], check=True, capture_output=True)
        for dtype in ('float32', 'float64', 'int32'):
            for rows, cols, shape in ((257, 1, None), (129, 3, None), (35, 12, [5, 7, 12]),
                                      (257, 1, [1, 1, 257])):
                with self.subTest(dtype=dtype, shape=shape, cols=cols):
                    values = self.values(dtype, rows, cols)
                    raw = self.pack(dtype, values)
                    bound = 1.5 if dtype == 'int32' else .02
                    info = sz.options(self.codec.name, {'abs_error_bound': bound}, dtype, raw)
                    data, frame, restored = (self.work / name for name in ('raw.bin', 'payload.bin', 'output.bin'))
                    data.write_bytes(raw)
                    dimensions = shape if shape is not None else [rows] if cols == 1 else [rows, cols]
                    args = list(map(str, (sz.TYPE_CODES[dtype], bound, *dimensions)))
                    if shape is not None:
                        info['field_shape'] = shape
                    subprocess.run([exe, 'encode', data, frame, *args], check=True)
                    upstream = frame.read_bytes()
                    native = self.codec.encode(raw, dtype, rows, cols, info).data
                    if self.selection == 92:
                        self.assertEqual(native, upstream)
                    native_decoded = self.codec.decode(upstream, dtype, rows, cols, field_shape=shape).data
                    frame.write_bytes(native)
                    subprocess.run([exe, 'decode', frame, restored, *args], check=True)
                    self.assertEqual(restored.read_bytes(), native_decoded)
                    self.assertTrue(sz.quality(raw, native_decoded, dtype, info)['bound_met'])

    @staticmethod
    def values(dtype, rows, cols):
        if dtype.startswith('float'):
            return [20 + math.sin(i/29) + (i % cols) * .25 for i in range(rows*cols)]
        return [i % 83 - (20 if dtype.startswith('int') else 0) for i in range(rows*cols)]

    @staticmethod
    def pack(dtype, values):
        return struct.pack(f'<{len(values)}{sz.PACK_CODES[dtype]}', *values)
