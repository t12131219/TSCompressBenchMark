import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from tscb.inputs.assessment import SourceInputReject
from tscb.runner import mgardx
from tscb.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


def values(rows, cols):
    return [math.sin(r/43) + c*.2 for r in range(rows) for c in range(cols)]


def pack(dtype, data):
    return struct.pack(f'<{len(data)}{mgardx.PACK_CODES[dtype][-1]}', *data)


def peak(dtype, a, b):
    fmt = mgardx.PACK_CODES[dtype]
    return max(abs(x-y) for (x,), (y,) in zip(struct.iter_unpack(fmt, a), struct.iter_unpack(fmt, b), strict=True))


def component_sizes(metadata):
    domains, = struct.unpack_from('<Q', metadata)
    offset = 8
    for d in range(domains):
        length, levels, bitplanes = struct.unpack_from('<QQQ', metadata, offset)
        at = offset + 24 + 8 * levels * (bitplanes + 2)
        for l in range(levels):
            for b in range(bitplanes):
                size, = struct.unpack_from('<Q', metadata, at)
                at += 8
                if size:
                    yield f'component_{d}_{l}_{b}', size
        offset += 8 + length


def unpack_mdr(frame):
    magic, _, _, h, m = mgardx.MDR_PREFIX.unpack_from(frame)
    assert magic == b'MDR1'
    start = mgardx.MDR_PREFIX.size
    header = frame[start:start+h]
    metadata = frame[start+h:start+h+m]
    offset = start+h+m
    files = {'header': header, 'metadata': metadata}
    for name, size in component_sizes(metadata):
        files[name] = frame[offset:offset+size]
        offset += size
    assert offset == len(frame)
    return files


class MgardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def config(self, selection, dtype, rows, cols, params=None, *, timestamp=False):
        names = [f'v{i}' for i in range(cols)]
        table = self.work / 'data.csv'
        data = list(range(rows * cols)) if dtype == 'int32' else values(rows, cols)
        table.write_text(','.join((['t'] if timestamp else []) + names) + '\n' + ''.join(
            ','.join(map(str, ([r] if timestamp else []) + data[r*cols:(r+1)*cols])) + '\n' for r in range(rows)))
        source = {'path': table.name, 'format': 'csv', 'header': True, 'dtype': dtype, 'columns': names}
        if timestamp:
            source['time'] = {'column': 't', 'unit': 'unix_ms'}
        conf = self.work / 'config.json'
        conf.write_text(json.dumps({'selection': selection, 'repetitions': 1,
                                    'input': {'source': source}, 'params': params or {}}))
        return conf, table

    def test_native_grids_and_independent_recovery(self):
        for selection in mgardx.CODECS:
            for dtype in mgardx.TYPE_CODES:
                for rows, cols in ((16385, 1), (101, 5)):
                    with self.subTest(selection=selection, dtype=dtype, cols=cols):
                        params = {'tol': 0.01, 'mode': 'rel'}
                        if selection == '93' and cols > 1:
                            params['dev_type'] = 'openmp'
                        conf, table = self.config(selection, dtype, rows, cols, params)
                        info = check(conf, ROOT)
                        self.assertEqual(tuple(info['shape']), (rows, cols))
                        self.assertEqual(info['time_delivery'], 'V')
                        output = self.work / f'{selection}-{dtype}-{cols}'
                        result = run(ROOT, conf, output)
                        self.assertTrue(result['mgard_quality']['bound_met'], result['mgard_quality'])
                        self.assertIn('mgardx_copy_payload', {s['name'] for s in result['performance']['stages']})
                        conf.unlink()
                        table.unlink()
                        saved = output / 'values.bin'
                        subprocess.run([ROOT / 'bin/tscb', 'recover',
                                        '--run', output, '--output', saved], cwd=ROOT, check=True, capture_output=True)
                        raw = pack(dtype, values(rows, cols))
                        wire = (output / 'frame.bin').read_bytes()
                        expected = mgardx.Codec(ROOT, selection).decode(wire, dtype, rows, cols).data
                        self.assertEqual(saved.read_bytes(), expected)
                        self.assertLessEqual(peak(dtype, raw, expected), info['target'])

    def test_3d_grid_and_independent_recovery(self):
        rows, cols, shape = 210, 2, [5, 7, 12]
        for selection in mgardx.CODECS:
            for dtype in mgardx.TYPE_CODES:
                with self.subTest(selection=selection, dtype=dtype):
                    tol = .01
                    config, source = self.config(selection, dtype, rows, cols, {'tol': tol, 'field_shape': shape})
                    self.assertEqual(check(config, ROOT)['field_shape'], shape)
                    output = self.work / f'{selection}-{dtype}'
                    record = run(ROOT, config, output)
                    meta = json.loads((output / 'frame.json').read_text())
                    self.assertEqual(record['codec_options']['field_shape'], shape)
                    self.assertEqual(meta['codec_options']['field_shape'], shape)
                    self.assertTrue(record['mgard_quality']['bound_met'], record['mgard_quality'])
                    source.unlink()
                    config.unlink()
                    raw = pack(dtype, values(rows, cols))
                    frame = (output / 'frame.bin').read_bytes()
                    codec = mgardx.Codec(ROOT, selection)
                    loose_error = None
                    for epsilon in ((None, .0001) if selection == '94' else (None,)):
                        target = output / 'recovered.bin'
                        command = [ROOT / 'bin/tscb', 'recover', '--run', output, '--output', target]
                        if epsilon is not None:
                            command.extend(['--target-epsilon', str(epsilon)])
                        subprocess.run(command, check=True, capture_output=True)
                        restored = target.read_bytes()
                        target.unlink()
                        self.assertEqual(restored, codec.decode(frame, dtype, rows, cols,
                                                                field_shape=shape, target=epsilon or 0).data)
                        self.assertEqual(len(restored), len(raw))
                        error = peak(dtype, raw, restored)
                        self.assertLessEqual(error, epsilon or tol)
                        if epsilon is None:
                            loose_error = error
                        else:
                            self.assertLess(error, loose_error)

    def test_invalid_field_shape(self):
        for selection in mgardx.CODECS:
            for shape in (None, [], '60', [3, 3, 3, 3], [True, 60], [2, 5, 6], [3., 4, 5], [3, 4, 6]):
                with self.subTest(selection=selection, shape=shape):
                    config, _ = self.config(selection, 'float64', 20, 3, {'field_shape': shape})
                    with self.assertRaisesRegex(ValueError, 'field_shape'):
                        check(config, ROOT)
                    with self.assertRaisesRegex(ValueError, 'field_shape'):
                        run(ROOT, config, self.work / 'rejected')

    def test_progressive_request_and_lossless_modes(self):
        dtype, rows = 'float64', 513
        raw = pack(dtype, values(rows, 1))
        codec = mgardx.Codec(ROOT, '94')
        results = []
        for lossless in mgardx.LOSSLESS:
            info = mgardx.options('94', {'tol': .05, 'lossless': lossless}, dtype, raw, rows, 1)
            wire = codec.encode(raw, dtype, rows, 1, info).data
            loose = codec.decode(wire, dtype, rows, 1).data
            tight = codec.decode(wire, dtype, rows, 1, target=.0001).data
            self.assertLess(peak(dtype, raw, tight), peak(dtype, raw, loose))
            self.assertLessEqual(peak(dtype, raw, tight), .0001)
            results.append(tight)
        self.assertEqual(results, [results[0]] * 3)
        l2 = mgardx.options('93', {'s': 0, 'tol': .01}, dtype, raw, rows, 1)
        codec = mgardx.Codec(ROOT, '93')
        wire = codec.encode(raw, dtype, rows, 1, l2).data
        quality = mgardx.quality('93', raw, codec.decode(wire, dtype, rows, 1).data, dtype, l2)
        self.assertTrue(quality['bound_met'])
        self.assertEqual(quality['error_bound_metric'], 'rmse')

    def test_mdr_zstd_compresses_large_bitplane_groups(self):
        dtype, rows = 'float32', 2097153
        raw = struct.pack('<ff', 1, -1) * (rows // 2) + struct.pack('<f', 1)
        codec = mgardx.Codec(ROOT, '94')
        options = mgardx.options('94', {'lossless': 'huffman_zstd'}, dtype, raw, rows, 1)
        wire = codec.encode(raw, dtype, rows, 1, options).data
        self.assertTrue(any(data.startswith(b'MGXZSTD') for data in unpack_mdr(wire).values()))
        self.assertEqual(codec.decode(wire, dtype, rows, 1).data, raw)

    def test_input_and_frame_rejections(self):
        for selection in mgardx.CODECS:
            for dtype, timestamp, cols, error in [('int32', False, 1, 'float32 or float64'),
                                                   ('float64', True, 1, 'time axis'),
                                                   ('float64', False, 2, 'three samples')]:
                conf, _ = self.config(selection, dtype, 5, cols, timestamp=timestamp)
                with self.subTest(selection=selection, error=error):
                    with self.assertRaisesRegex(SourceInputReject, error):
                        check(conf, ROOT)
                    with self.assertRaisesRegex(SourceInputReject, error):
                        run(ROOT, conf, self.work / 'rejected')
            raw = pack('float32', values(5, 1))
            opts = mgardx.options(selection, {}, 'float32', raw, 5, 1)
            codec = mgardx.Codec(ROOT, selection)
            wire = codec.encode(raw, 'float32', 5, 1, opts).data
            for frame, rows in ((wire[:16], 5), (wire, 6), (wire[:-1], 5)):
                with self.assertRaisesRegex(RuntimeError, 'decode failed'):
                    codec.decode(frame, 'float32', rows, 1)

    def test_payload_matches_independently_built_upstream(self):
        build = os.environ.get('MGARD_REFERENCE_BUILD')
        if not build:
            self.skipTest('set MGARD_REFERENCE_BUILD to an independent MGARD 1.7 build')
        build = Path(build).resolve()
        source = Path(os.environ.get('MGARD_REFERENCE_SOURCE', ROOT.parent / 'Source/MGARD')).resolve()
        exe = self.work / 'mdrx-reference'
        self.command('c++', '-std=c++17', '-I'+str(source / 'include'), '-I'+str(build / 'include'),
                     ROOT / 'tests/codecs/native/mdrx_reference.cpp', '-L'+str(build / 'lib'), '-lmgard',
                     '-Wl,-rpath,'+str(build / 'lib'), '-lz', '-o', exe)
        for dtype, shape in (('float32', (16385, 5)), ('float64', (16385,))):
            rows, *other = shape
            cols = other[0] if other else 1
            grid = ['-dt', 's' if dtype == 'float32' else 'd', '-dim', str(len(shape)), *map(str, shape)]
            raw = pack(dtype, values(rows, cols))
            data, payload, decoded = [self.work / (dtype + '-' + n) for n in ('raw', 'payload', 'decoded')]
            data.write_bytes(raw)
            for selection, upstream, lossless in (('93', 'mgard-x', 'huffman'), ('94', 'mdr-x', 'huffman'),
                                                   ('94', 'mdr-x', 'huffman_zstd')):
                with self.subTest(dtype=dtype, selection=selection, lossless=lossless):
                    out = self.work / (dtype + upstream + lossless)
                    args = ['-e', '.001', '-s', 'inf', '-em', 'abs'] if selection == '93' else []
                    self.command(build / 'bin' / upstream, '-z', '-i', data, '-o', out, *grid,
                                 '-l', lossless.replace('_', '-'), '-d', 'serial', *args)
                    codec = mgardx.Codec(ROOT, selection)
                    params = {'lossless': lossless} if selection == '94' else {}
                    opts = mgardx.options(selection, params, dtype, raw, rows, cols)
                    wire = codec.encode(raw, dtype, rows, cols, opts).data
                    if selection == '93':
                        original = out.read_bytes()
                        self.assertEqual(wire, original)
                        payload.write_bytes(wire)
                        self.command(build / 'bin' / upstream, '-x', '-i', payload, '-o', decoded, '-d', 'serial')
                    else:
                        sections = unpack_mdr(wire)
                        upstream_sections = {p.name: p.read_bytes() for p in out.iterdir()}
                        self.assertEqual(sections.keys(), upstream_sections.keys())
                        for name in sections.keys() - {'header', 'metadata'}:
                            self.assertEqual(sections[name], upstream_sections[name], name)
                        self.assertEqual(list(component_sizes(sections['metadata'])),
                                         list(component_sizes(upstream_sections['metadata'])))
                        own = self.work / (out.name + '-single')
                        own.mkdir()
                        for name, content in sections.items():
                            (own / name).write_bytes(content)
                        self.command(exe, own, decoded, '.001', 'inf')
                        header, metadata = (upstream_sections[k] for k in ('header', 'metadata'))
                        original = mgardx.MDR_PREFIX.pack(b'MDR1', .001, math.inf, len(header), len(metadata))
                        original += header + metadata + b''.join(upstream_sections[name]
                                                                 for name, _ in component_sizes(metadata))
                    restored = codec.decode(original, dtype, rows, cols).data
                    self.assertEqual(decoded.read_bytes(), restored)
                    self.assertLessEqual(peak(dtype, raw, restored), .001)

    def command(self, *args):
        result = subprocess.run(args, cwd=self.work, capture_output=True)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr).decode(errors='replace'))
