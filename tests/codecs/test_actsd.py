import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner.execute import check, prepare, recover, run

ROOT = Path(__file__).resolve().parents[2]


class ActsdTests(unittest.TestCase):
    def test_inspect_native_frame_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            run(ROOT, ROOT/'examples/actsd-parameters.json', work/'run')
            frame = work/'run/frame.bin'
            original = frame.read_bytes()
            app = ROOT/'bin/basebench'
            info = json.loads(subprocess.check_output([app, 'inspect', '--frame', frame]))
            self.assertEqual(len(info['containers']), 5)
            self.assertEqual(info['rows'], sum(s['count'] for c in info['containers'] for s in c))
            for container in info['containers']:
                self.assertEqual(container[0]['offset'], 0)
                for first, second in zip(container, container[1:]):
                    self.assertLessEqual(first['offset'] + first['len'], second['offset'])
            self.assertEqual(frame.read_bytes(), original)
            invalid = work/'truncated.acts'
            invalid.write_bytes(original[:-1])
            result = subprocess.run([app, 'inspect', '--frame', invalid], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn('CRC-32 mismatch', result.stderr)

    def test_decode_one_native_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            run(ROOT, ROOT/'examples/actsd-parameters.json', work/'run')
            frame = work/'run/frame.bin'
            app = ROOT/'bin/basebench'
            info = json.loads(subprocess.check_output([app, 'inspect', '--frame', frame]))
            container = info['containers'][-1]
            output = work/'segment.bin'
            args = [app, 'decode-segment', '--frame', frame, '--container', str(len(info['containers']) - 1)]
            result = json.loads(subprocess.check_output([*args, '--segment', str(len(container) - 1), '--output', output]))
            self.assertEqual(result['rows'], container[-1]['count'])
            self.assertEqual(len(output.read_bytes()), 8 * result['rows'])
            self.assertEqual(struct.unpack_from('<Q', output.read_bytes())[0], container[-1]['first'])
            for index in (-1, len(container)):
                missing = work/'invalid.bin'
                failed = subprocess.run([*args, '--segment', str(index), '--output', missing],
                                        capture_output=True, text=True)
                self.assertEqual(failed.returncode, 1)
                self.assertFalse(missing.exists())

    def test_empty_native_frame_with_declared_time_axis(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'empty.csv').write_text('t,x,y\n')
            config = work/'config.json'
            source = dict(path='empty.csv', format='csv', header=True, time={'column': 't', 'unit': 'unix_ms'})
            config.write_text(json.dumps(dict(selection=88, input={'source': source}, repetitions=1)))
            out = work/'run'
            run(ROOT, config, out)
            info = json.loads(subprocess.check_output([ROOT/'bin/basebench', 'inspect', '--frame', out/'frame.bin']))
            self.assertEqual(info, {'rows': 0, 'containers': []})
            values = work/'values.bin'
            result = recover(ROOT, out, values)
            self.assertEqual(values.read_bytes(), b'')
            self.assertEqual(Path(result['time_axis_output']).read_bytes(), b'')

    def test_csv_reimports_native_hexadecimal_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'source.csv').write_text('t,x,y,x_bits,y_bits\n5,0,nan,0x80000000,0x7fc01234\n'
                                          '-7,nan,0,0x7f801234,0x00000001\n')
            cfg = work/'config.json'
            source = {'path': 'source.csv', 'format': 'csv', 'header': True,
                      'time': {'column': 't', 'unit': 'unix_ms'}}
            cfg.write_text(json.dumps({'selection': 88, 'repetitions': 1, 'input': {'source': source}}))
            out = work/'run'
            run(ROOT, cfg, out)
            destination = work/'output.bin'
            recover(ROOT, out, destination)
            self.assertEqual(destination.read_bytes(), struct.pack('<4I', 0x80000000, 0x7fc01234, 0x7f801234, 1))
            self.assertEqual((work/'output.bin.time.bin').read_bytes(), struct.pack('<2q', 5, -7))
            (work/'source.csv').write_text('t,x,y,x_bits,y_bits\n5,1,2,0x100000000,0\n')
            with self.assertRaisesRegex(ValueError, 'hex bits exceed 32 bits'):
                check(cfg, ROOT)

    def test_csv_empty_coordinates_follow_selected_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'input.csv').write_text('t,x,y\n10,1,2\n20,,3\n30,4,\n40,-0,5\n')
            cfg = work/'config.json'
            doc = {'selection': 88, 'repetitions': 1, 'input': {'source': {
                'path': 'input.csv', 'format': 'csv', 'header': True, 'dtype': 'float32',
                'time': {'column': 't', 'unit': 'unix_ms'}}}}
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'empty coordinate'):
                check(cfg, ROOT)
            for policy, ticks, words in (
                ('drop', (10, 40), (0x3f800000, 0x40000000, 0x80000000, 0x40a00000)),
                ('nan', (10, 20, 30, 40), (0x3f800000, 0x40000000, 0x7fc00000, 0x40400000,
                                          0x40800000, 0x7fc00000, 0x80000000, 0x40a00000)),
            ):
                with self.subTest(policy=policy):
                    doc['params'] = {'missing': policy}
                    cfg.write_text(json.dumps(doc))
                    output = work/policy
                    record = run(ROOT, cfg, output)
                    prepared = prepare(cfg)[1]
                    self.assertEqual(prepared.missing['before'], (1, 1))
                    self.assertEqual(prepared.shape, (len(ticks), 2))
                    restored = work/f'{policy}.bin'
                    recover(ROOT, output, restored)
                    self.assertEqual(restored.read_bytes(), struct.pack(f'<{len(words)}I', *words))
                    self.assertEqual((work/f'{policy}.bin.time.bin').read_bytes(), struct.pack(f'<{len(ticks)}q', *ticks))
                    stage = next(s for s in record['performance']['stages'] if s['name'] == f'actsd_missing_{policy}')
                    self.assertEqual(stage['measurement'], 'once_per_window')
                    self.assertGreater(stage['temporary_peak_bytes'], 0)

    def test_native_parameters_and_pair_delivery(self):
        example = ROOT / 'examples/actsd-parameters.json'
        doc = json.loads(example.read_text())
        source = doc['input']['source']
        source['path'] = str((example.parent / source['path']).resolve())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            cfg.write_text(json.dumps(doc))
            self.assertEqual(check(cfg, ROOT)['native_parameters']['profile'], 'author2023')
            rec = run(ROOT, cfg, work/'pair')
            stats = rec['codec_options']['actsd_stats']
            self.assertEqual((stats['phi'], stats['theta'], stats['containers']), (25, 20, 5))
            self.assertGreater(stats['timestamp_bytes'], 0)
            self.assertEqual((work/'pair/frame.bin').read_bytes()[:4], b'ACTS')
            cfg.write_text(json.dumps({**doc, 'version': 'basebench-v1'}))
            with self.assertRaisesRegex(ValueError, "does not provide version 'basebench-v1'"):
                check(cfg, ROOT)
            cfg.write_text(json.dumps(doc))
            for invalid in ({'sfc': 'linear'}, {'theta': -1}, {'block_rows': -1}, {'seg_fallback': 2}, {'pair_order': [1, 0]}, {'time_unit': 'unix_milliseconds'}):
                cfg.write_text(json.dumps({**doc, 'params': {**doc['params'], **invalid}}))
                with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                    check(cfg, ROOT)

    def test_recovery_reports_axis_split_and_layout_only_when_executed(self):
        for name, timed, rows in (('actsd-f32', False, 32), ('actsd-timestamp-f32', True, 32),
                                  ('actsd-timestamp-f32', True, 1)):
            layout = 'restore_pair_lane_layout' if rows > 1 else None
            with self.subTest(example=name, rows=rows), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                example = ROOT / 'examples' / f'{name}.json'
                doc = json.loads(example.read_text())
                source = doc['input']['source']
                source['path'] = str((example.parent / source['path']).resolve())
                doc['input']['max_rows'] = rows
                cfg = work / 'config.json'
                cfg.write_text(json.dumps(doc))
                window = prepare(cfg)[1]
                record = run(ROOT, cfg, work / 'run')
                out = work / 'restored.bin'
                restored = json.loads(subprocess.check_output([ROOT/'bin/basebench', 'recover', '--run', work/'run',
                                                                 '--output', out], cwd=work))
                expected = ['codec_decode', 'copy_decoded_values']
                if timed:
                    expected.append('actsd_split_values_and_time_axis')
                    self.assertEqual(Path(restored['time_axis_output']).read_bytes(), window.time_axis)
                else:
                    self.assertNotIn('time_axis_output', restored)
                if layout is not None:
                    expected.extend([layout, 'actsd_copy_row_major_values'])
                self.assertEqual(out.read_bytes(), window.values)
                total = len(window.values) + len(window.time_axis or b'')
                stages = {stage['name']: stage for stage in restored['performance']['stages']}
                self.assertEqual(list(stages), expected)
                self.assertEqual(stages['codec_decode']['output_bytes'], total)
                if timed:
                    split = stages['actsd_split_values_and_time_axis']
                    self.assertEqual((split['input_bytes'], split['copied_bytes']), (total, total))
                forward = {stage['name']: stage for stage in record['performance']['stages'] if stage['direction'] == 'forward'}
                encode_layout = 'pair_lane_layout'
                if layout is not None:
                    conversion = forward[encode_layout]
                    self.assertEqual(conversion['copied_bytes'], len(window.values))
                    self.assertEqual(conversion['temporary_peak_bytes'], len(window.values))
                    self.assertFalse(conversion['in_place'])
                else:
                    self.assertNotIn(encode_layout, forward)
                reverse = {stage['name']: stage for stage in record['performance']['stages'] if stage['direction'] == 'reverse'}
                for name in expected[1:]:
                    self.assertEqual(stages[name]['copied_bytes'], reverse[name]['copied_bytes'])
                    self.assertFalse(stages[name]['in_place'])
                if layout is not None:
                    self.assertEqual(stages[layout]['allocated_bytes'], len(window.values))

    def test_npy_binary32_special_values(self):
        words = struct.pack('<8I', 0x80000000, 0, 0x00000001, 0x80000001,
                            0x7f800000, 0xff800000, 0x7fc01234, 0x7f801234)
        header = b"{'descr': '<f4', 'fortran_order': False, 'shape': (4, 2), }"
        header += b' ' * (-(len(header) + 11) % 64) + b'\n'
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'bits.npy').write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + words)
            cfg = work/'config.json'
            for sfc in ('z', 'c', 'num'):
                with self.subTest(sfc=sfc):
                    cfg.write_text(json.dumps({'selection': 88, 'input': {'source': {'path': 'bits.npy', 'format': 'npy'}},
                                               'params': {'sfc': sfc}, 'repetitions': 1}))
                    check(cfg, ROOT)
                    run(ROOT, cfg, work/sfc)
                    cfg.unlink()
                    recover(ROOT, work/sfc, work/'restored.bin')
                    self.assertEqual((work/'restored.bin').read_bytes(), words)
