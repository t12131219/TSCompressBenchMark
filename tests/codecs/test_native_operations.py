from __future__ import annotations

import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import tsx
from basebench.runner.execute import check, prepare, run

ROOT = Path(__file__).resolve().parents[2]


def config_from_example(name, directory, **params):
    example = ROOT / 'examples' / f'{name}.json'
    doc = json.loads(example.read_text())
    inp = doc['input']
    if 'fixture' in inp:
        inp['fixture']['manifest'] = str((example.parent / inp['fixture']['manifest']).resolve())
    else:
        inp['source']['path'] = str((example.parent / inp['source']['path']).resolve())
    doc['repetitions'] = 1
    doc.setdefault('params', {}).update(params)
    path = directory / (name + '.json')
    path.write_text(json.dumps(doc))
    return path


class NativeOperations(unittest.TestCase):
    def test_chimp_one_value_at_a_time_and_two_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for example, window in (('chimp-f32', 1), ('chimpn-f64', 256)):
                with self.subTest(example=example):
                    cfg = config_from_example(example, root, operation='lifecycle', window=window)
                    doc = json.loads(cfg.read_text())
                    doc['input']['max_rows'] = 513
                    cfg.write_text(json.dumps(doc))
                    src = prepare(cfg)[1]
                    online = root / f'{example}-lifecycle'
                    result = run(ROOT, cfg, online)
                    self.assertEqual(result['codec_options']['operation'], 'lifecycle')
                    self.assertEqual(result['codec_options']['first_output'], 'block end')
                    self.assertTrue(result['recovery_exact'])
                    self.assertEqual(len(json.loads((online / 'frame.json').read_text())['chunk_sizes']), 2)
                    doc['params']['operation'] = 'batch'
                    cfg.write_text(json.dumps(doc))
                    batch = root / f'{example}-batch'
                    batch_result = run(ROOT, cfg, batch)
                    self.assertTrue(batch_result['recovery_exact'])
                    self.assertEqual((online / 'frame.bin').read_bytes(), (batch / 'frame.bin').read_bytes())
                    output = root / f'{example}.bin'
                    subprocess.run([ROOT / 'bin/basebench', 'recover', '--run', online, '--output', output],
                                   check=True, capture_output=True)
                    self.assertEqual(output.read_bytes(), src.column(0))

    def test_gorilla_resume_seek_and_start_axis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for example in ('gorilla-f64', 'gorilla-xor2-f64', 'gorilla-xor2-start-time-f64'):
                with self.subTest(example=example):
                    cfg = config_from_example(example, root, operation='resume-seek', split_row=17, seek_row=31)
                    inp = prepare(cfg)[1]
                    self.assertEqual(check(cfg)['split_row'], 17)
                    resumed = root / f'{example}-resume'
                    result = run(ROOT, cfg, resumed)
                    seek = result['performance']['seek'][0]
                    self.assertGreater(seek['prefix_bytes'], 0)
                    self.assertEqual(seek['target_unix_ms'], struct.unpack_from('<q', inp.time_axis, 31 * 8)[0])
                    self.assertEqual(seek['observed_row'], 31)
                    self.assertEqual(result['start_time_bytes'], len(inp.start_axis or b''))
                    output = root / f'{example}.bin'
                    subprocess.run([ROOT / 'bin/basebench', 'recover', '--run', resumed, '--output', output],
                                   check=True, capture_output=True)
                    self.assertEqual(output.read_bytes(), inp.column(0))
                    self.assertEqual(output.with_suffix('.bin.time.bin').read_bytes(), inp.time_axis)
                    st = output.with_suffix('.bin.start-time.bin')
                    if inp.start_axis is None:
                        self.assertFalse(st.exists())
                    else:
                        self.assertEqual(st.read_bytes(), inp.start_axis)
                    doc = json.loads(cfg.read_text())
                    doc['params'] = {'operation': 'batch'}
                    cfg.write_text(json.dumps(doc))
                    batch = root / f'{example}-batch'
                    run(ROOT, cfg, batch)
                    self.assertEqual((resumed / 'frame.bin').read_bytes(), (batch / 'frame.bin').read_bytes())

    def test_xor_append_requires_byte_aligned_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work/'samples.csv'
            source.write_text('t,v\n100,1.0\n101,1.0\n102,2.0\n')
            spec = dict(format='csv', path=str(source), header=True, columns=['v'], dtype='float64',
                        time=dict(column='t', unit='unix_ms'))
            cfg = work/'config.json'
            app = ROOT/'bin/basebench'
            for split in (1, 2):
                doc = dict(selection=7, repetitions=1, input=dict(source=spec, max_rows=split))
                cfg.write_text(json.dumps(doc))
                prefix, output = work/f'prefix-{split}', work/f'output-{split}'
                run(ROOT, cfg, prefix)
                before = (prefix/'frame.bin').read_bytes()
                doc['input'] = dict(source=spec, skip_rows=split)
                cfg.write_text(json.dumps(doc))
                result = subprocess.run([app, 'append', '--run', prefix, '--config', cfg, '--output', output],
                                        capture_output=True, text=True)
                self.assertEqual((prefix/'frame.bin').read_bytes(), before)
                if split == 1:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(result.stdout)['rows'], 3)
                    restored = work/'values.bin'
                    subprocess.check_call([app, 'recover', '--run', output, '--output', restored], stdout=subprocess.DEVNULL)
                    self.assertEqual(restored.read_bytes(), struct.pack('<3d', 1., 1., 2.))
                else:
                    self.assertEqual(result.returncode, 1)
                    self.assertIn('saved XORChunk ends inside a byte', result.stderr)
                    self.assertFalse(output.exists())

    def test_xor2_appends_to_saved_chunk_without_prefix_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work/'samples.csv'
            source.write_text('t,st,v\n100,0,-0.0\n101,0,1.0\n105,90,2.0\n105,90,3.0\n')
            config = work/'config.json'
            spec = dict(format='csv', path=str(source), header=True, columns=['v'], dtype='float64',
                        time=dict(column='t', unit='unix_ms'))
            doc = dict(selection=8, repetitions=1, input=dict(source=spec, max_rows=2))
            config.write_text(json.dumps(doc))
            prefix, output = work/'prefix', work/'joined'
            run(ROOT, config, prefix)
            before = (prefix/'frame.bin').read_bytes()
            source.write_text('t,st,v\n105,90,2.0\n105,90,3.0\n')
            spec['start_time'] = dict(column='st', unit='unix_ms')
            config.write_text(json.dumps(doc))
            app = ROOT/'bin/basebench'
            result = json.loads(subprocess.check_output([app, 'append', '--run', prefix, '--config', config, '--output', output]))
            self.assertEqual((result['rows'], result['appended_rows']), (4, 2))
            self.assertEqual((prefix/'frame.bin').read_bytes(), before)
            self.assertEqual([s['name'] for s in result['performance']['stages']],
                             ['native_sample_layout_encode', 'gorilla_copy_frame'])
            restored = work/'values.bin'
            recovered = json.loads(subprocess.check_output([app, 'recover', '--run', output, '--output', restored]))
            self.assertEqual(restored.read_bytes(), struct.pack('<4d', -0.0, 1.0, 2.0, 3.0))
            self.assertEqual(Path(recovered['start_time_output']).read_bytes(), struct.pack('<4q', 0, 0, 90, 90))

    def test_gorilla_empty_saved_chunk(self):
        app = ROOT / 'bin/basebench'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for selection, header in ((7, 'time,value'), (8, 'time,value'), (8, 'time,value,start')):
                with self.subTest(selection=selection, header=header):
                    csv = root / 'input.csv'
                    csv.write_text(header + '\n')
                    source = dict(path=str(csv), format='csv', header=True, columns=['value'],
                                  dtype='float64', time=dict(column='time', unit='unix_ms'))
                    if header.endswith('start'):
                        source['start_time'] = dict(column='start', unit='unix_ms')
                    cfg = root / 'config.json'
                    cfg.write_text(json.dumps(dict(selection=selection, input=dict(source=source), repetitions=1)))
                    out = root / f'{selection}-{len(header)}'
                    check(cfg)
                    run(ROOT, cfg, out)
                    self.assertEqual((out / 'frame.bin').read_bytes(), bytes(2 if selection == 7 else 3))
                    seek = json.loads(subprocess.check_output([app, 'seek', '--run', out, '--at-unix-ms=42']))
                    self.assertIsNone(seek['queries'][0]['sample'])
                    restored = out / 'restored.bin'
                    report = json.loads(subprocess.check_output([app, 'recover', '--run', out, '--output', restored]))
                    self.assertEqual(restored.read_bytes(), b'')
                    self.assertEqual(Path(report['time_axis_output']).read_bytes(), b'')
                    if 'start_time' in source:
                        self.assertEqual(Path(report['start_time_output']).read_bytes(), b'')
                    csv.write_text(header + ('\n42,-0.0,33\n' if 'start_time' in source else '\n42,-0.0\n'))
                    appended = out / 'appended'
                    subprocess.check_output([app, 'append', '--run', out, '--config', cfg, '--output', appended])
                    fresh = out / 'fresh'
                    run(ROOT, cfg, fresh)
                    self.assertEqual((appended / 'frame.bin').read_bytes(), (fresh / 'frame.bin').read_bytes())
                    csv.write_text(header + ('\n42,-0.0,33\n43,-0.0,33\n' if 'start_time' in source else
                                             '\n42,-0.0\n43,-0.0\n'))
                    populated = out / 'populated'
                    run(ROOT, cfg, populated)
                    csv.write_text(header + '\n')
                    unchanged = out / 'unchanged'
                    subprocess.check_output([app, 'append', '--run', populated, '--config', cfg, '--output', unchanged])
                    self.assertEqual((unchanged / 'frame.bin').read_bytes(), (populated / 'frame.bin').read_bytes())

    def test_gorilla_seek_from_saved_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for example in ('gorilla-f64', 'gorilla-xor2-start-time-f64'):
                with self.subTest(example=example):
                    cfg = config_from_example(example, root, operation='batch')
                    doc = json.loads(cfg.read_text())
                    doc['params'] = {'operation': 'batch'}
                    cfg.write_text(json.dumps(doc))
                    window = prepare(cfg)[1]
                    out = root/example
                    run(ROOT, cfg, out)
                    first, second = struct.unpack_from('<2q', window.time_axis)
                    last = struct.unpack_from('<q', window.time_axis, len(window.time_axis)-8)[0]
                    cfg.unlink()
                    app = ROOT/'bin/basebench'
                    args = [app, 'seek', '--run', out]
                    for target in (second, first, last+1):
                        args += ['--at-unix-ms', str(target)]
                    report = json.loads(subprocess.check_output(args))
                    expected = {'timestamp_unix_ms': second,
                                'value_bits': f"0x{struct.unpack_from('<Q', window.column(0), 8)[0]:016x}"}
                    if window.start_axis is not None:
                        expected['start_unix_ms'] = struct.unpack_from('<q', window.start_axis, 8)[0]
                    self.assertEqual([q['sample'] for q in report['queries']], [expected, expected, None])
                    for invalid in (-(1 << 63)-1, 1 << 63):
                        failure = subprocess.run([app, 'seek', '--run', out, f'--at-unix-ms={invalid}'],
                                                 capture_output=True, text=True)
                        self.assertEqual(failure.returncode, 1)
                        self.assertIn('at_unix_ms must be an integer', failure.stderr)

    def test_gorilla_forward_timestamp_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'input.csv').write_text('time,start,v\n100,92,1.0\n100,92,2.0\n104,101,3.0\n110,0,4.0\n')
            targets = [99, 100, 101, 100, 109, 111, 110, 112]
            for selection in (7, 8):
                with self.subTest(selection=selection):
                    source = {'path': 'input.csv', 'format': 'csv', 'header': True, 'columns': ['v'],
                              'dtype': 'float64', 'time': {'column': 'time', 'unit': 'unix_ms'}}
                    if selection == 8:
                        source['start_time'] = {'column': 'start', 'unit': 'unix_ms'}
                    params = {'operation': 'resume-seek', 'split_row': 2, 'seek_unix_ms': targets}
                    doc = {'selection': selection, 'input': {'source': source}, 'params': params, 'repetitions': 2}
                    cfg = root / f'{selection}.json'
                    cfg.write_text(json.dumps(doc))
                    self.assertEqual(check(cfg)['seek_unix_ms'], targets)
                    samples = run(ROOT, cfg, root / str(selection))['performance']['seek']
                    self.assertEqual([s['target_unix_ms'] for s in samples], targets * 2)
                    self.assertEqual([s['observed_row'] for s in samples], [0, 0, 2, 2, 3, None, 3, None] * 2)
                    self.assertEqual([s['observed_unix_ms'] for s in samples],
                                     [100, 100, 104, 104, 110, None, 110, None] * 2)
                    for extra in ({'seek_row': 1}, {'seek_unix_ms': []}, {'seek_unix_ms': [2**63]},
                                  {'operation': 'batch'}):
                        cfg.write_text(json.dumps(dict(doc, params=params | extra)))
                        with self.assertRaisesRegex(ValueError, 'seek_unix_ms'):
                            check(cfg)

    def test_gorilla_reacquires_appender_after_constant_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'input.csv'
            path.write_text('time,v\n100,1.0\n100,1.0\n104,2.0\n110,4.0\n')
            cfg = root / 'config.json'
            source = {'path': path.name, 'format': 'csv', 'header': True, 'columns': ['v'],
                      'dtype': 'float64', 'time': {'column': 'time', 'unit': 'unix_ms'}}
            doc = {'selection': 7, 'input': {'source': source}, 'repetitions': 1}
            cfg.write_text(json.dumps(doc))
            batch = root / 'batch'
            run(ROOT, cfg, batch)
            doc['params'] = {'operation': 'resume-seek', 'split_row': 2, 'seek_unix_ms': [104]}
            cfg.write_text(json.dumps(doc))
            reopened = root / 'reopened'
            result = run(ROOT, cfg, reopened)
            self.assertTrue(result['recovery_exact'])
            self.assertEqual(result['performance']['seek'][0]['observed_row'], 2)
            self.assertEqual((batch / 'frame.bin').stat().st_size, 22)
            self.assertEqual((reopened / 'frame.bin').stat().st_size, 34)

    def test_xor2_explicit_start_axis_in_csv_txt_and_npy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = [(7000, 1000, 1.5), (7100, 1000, 1.75), (7300, 7200, 2.0), (7600, 0, 2.25)]
            frame = None
            for fmt in ('csv', 'txt', 'npy'):
                with self.subTest(fmt=fmt):
                    path = root / f'input.{fmt}'
                    source = {'path': path.name, 'format': fmt, 'dtype': 'float64', 'columns': ['value'],
                              'time': {'column': 'time', 'unit': 'unix_ms'},
                              'start_time': {'column': 'start', 'unit': 'unix_ms'}}
                    if fmt == 'npy':
                        desc = [('time', '<i8'), ('start', '<i8'), ('value', '<f8')]
                        header = repr({'descr': desc, 'fortran_order': False, 'shape': (len(rows),)}).encode()
                        header += b' ' * (-(len(header) + 11) % 64) + b'\n'
                        path.write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header +
                                         b''.join(struct.pack('<qqd', *row) for row in rows))
                    else:
                        sep = ',' if fmt == 'csv' else ';'
                        source.update(header=True, delimiter=sep)
                        path.write_text(sep.join(('time', 'start', 'value')) + '\n' + '\n'.join(
                            sep.join(map(str, row)) for row in rows) + '\n')
                    cfg = root / f'{fmt}.json'
                    cfg.write_text(json.dumps({'selection': 8, 'input': {'source': source, 'skip_rows': 1},
                                               'repetitions': 1}))
                    inp = prepare(cfg)[1]
                    self.assertEqual(inp.time_axis, struct.pack('<3q', 7100, 7300, 7600))
                    self.assertEqual(inp.start_axis, struct.pack('<3q', 1000, 7200, 0))
                    self.assertEqual(inp.values, struct.pack('<3d', 1.75, 2.0, 2.25))
                    out = root / fmt
                    run(ROOT, cfg, out)
                    encoded = (out / 'frame.bin').read_bytes()
                    self.assertEqual(frame or encoded, encoded)
                    frame = encoded

    def test_tsx_online_and_conversion_time_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('tsx-timestamp-f64', root, operation='online')
            constructor = tsx.Tsx

            def execute(name, prepare_delay=0, recover_delay=0):
                now = 0

                def clock():
                    nonlocal now
                    now += 1
                    return now

                def add_delay(fn, delay):
                    def adapt(*args):
                        nonlocal now
                        status = fn(*args)
                        now += delay
                        return status
                    return adapt

                def create(path):
                    codec = constructor(path)
                    codec.seconds = add_delay(codec.seconds, prepare_delay)
                    codec.millis = add_delay(codec.millis, recover_delay)
                    return codec

                with patch.object(tsx, 'Tsx', create), patch('time.perf_counter_ns', clock):
                    return run(ROOT, cfg, root / name)

            def elapsed(result, name):
                return next(s['wall_ns'] for s in result['performance']['stages'] if s['name'] == name)

            normal = execute('normal')
            slow = execute('slow', 100, 200)
            for field in ('encode_ns_median', 'decode_ns_median', 'encode_bytes_per_second', 'decode_bytes_per_second'):
                self.assertEqual(normal[field], slow[field])
            for name, delay in (('unix_ms_to_unix_s', 100), ('unix_s_to_unix_ms', 200)):
                self.assertEqual(elapsed(slow, name) - elapsed(normal, name), delay)
            self.assertEqual(slow['performance']['end_to_end_ns'] - normal['performance']['end_to_end_ns'], 300)
            self.assertEqual(slow['performance']['repetitions'][0]['wall_ns'] -
                             normal['performance']['repetitions'][0]['wall_ns'], 300)
            self.assertGreater(slow['performance']['online'][0]['append_ns'], 0)
            self.assertGreater(slow['performance']['online'][0]['finish_ns'], 0)
            self.assertEqual((root / 'normal' / 'frame.bin').read_bytes(), (root / 'slow' / 'frame.bin').read_bytes())
            doc = json.loads(cfg.read_text())
            doc['params']['operation'] = 'batch'
            cfg.write_text(json.dumps(doc))
            run(ROOT, cfg, root / 'batch')
            self.assertEqual((root / 'normal' / 'frame.bin').read_bytes(), (root / 'batch' / 'frame.bin').read_bytes())

    def test_incompatible_script_exits_before_writing_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('elf-f32', root)
            doc = json.loads(cfg.read_text())
            doc['input']['fixture']['dataset'] = 'int32-1var-clean-05mb.csv'
            cfg.write_text(json.dumps(doc))
            output = root / 'failed'
            command = ROOT / 'scripts/experiments/univariate/values-v2/elf.sh'
            result = subprocess.run([command, output, cfg], cwd=root, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('float32 or float64', result.stderr)
            self.assertFalse(output.exists())
