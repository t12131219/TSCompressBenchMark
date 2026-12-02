import csv
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner.gorilla import ValueChunk
from basebench.runner.tsx import HEADER

ROOT = Path(__file__).resolve().parents[2]


class TimeDeliveryTests(unittest.TestCase):
    def command(self, *args, ok=True):
        p = subprocess.run([ROOT / 'bin/basebench', *args], text=True, capture_output=True)
        if not ok:
            self.assertNotEqual(p.returncode, 0)
            return p.stderr
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def test_public_time_modes_with_same_csv_values(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'paired.csv'
            source.write_text('t,st,x,y\n1700000000000,1699999999000,0,2\n1700000001000,1699999999000,-0,3\n'
                              '1700000003000,1700000001000,1.5,3\n1700000005000,1700000001000,1.5,-6.25\n')
            for selection, magic in [(7, b'GOV1'), (8, b'X2V1'), (17, b'TSV1')]:
                expected = struct.pack('<8d', 0., 2., -0., 3., 1.5, 3., 1.5, -6.25) if selection == 17 else struct.pack('<4d', 0., -0., 1.5, 1.5)
                timed_wire = None
                for mode, declaration, has_st in [('auto', True, selection == 8), ('auto', False, False),
                                                    ('tv', True, False), ('only-v', True, selection == 8)]:
                    tag = f'{selection}-{mode}-{declaration}'
                    doc = {'selection': selection, 'delivery': {'time_mode': mode}, 'repetitions': 1,
                           'input': {'source': {'path': str(source), 'format': 'csv', 'header': True,
                                                'dtype': 'float64', 'columns': ['x', 'y'] if selection == 17 else ['x']}}}
                    if declaration:
                        doc['input']['source']['time'] = {'column': 't', 'unit': 'unix_ms'}
                    if has_st:
                        doc['input']['source']['start_time'] = {'column': 'st', 'unit': 'unix_ms'}
                    config = work / f'{tag}.json'
                    config.write_text(json.dumps(doc))
                    out = work / tag
                    group = ('T+ST+V' if has_st else 'T+V') if declaration and mode != 'only-v' else 'V'
                    self.assertEqual(self.command('check', '--config', config)['time_delivery'], group)
                    receipt = self.command('run', '--config', config, '--output', out)
                    self.assertEqual(receipt['input_bytes'], len(expected) + {'V': 0, 'T+V': 32, 'T+ST+V': 64}[group])
                    moved = out.rename(work / (tag + '-saved'))
                    values_path = work / (tag + '.bin')
                    result = self.command('recover', '--run', moved, '--output', values_path)
                    self.assertEqual(values_path.read_bytes(), expected)
                    self.assertEqual('time_axis_output' in result, group != 'V')
                    self.assertEqual('start_time_output' in result, group == 'T+ST+V')
                    wire = (moved / 'frame.bin').read_bytes()
                    if group == 'V':
                        self.assertEqual(wire[:4], magic)
                        self.assertEqual(receipt['time_mode_origin'], 'derived-value-stream')
                        if selection in (7, 8):
                            self.assertIn('T+V frame', self.command('seek', '--run', moved, '--at-unix-ms', '0', ok=False))
                    if selection == 17:
                        if group == 'T+V':
                            timed_wire = wire[HEADER.size:]
                        else:
                            count = struct.unpack_from('<Q', timed_wire, 16)[0]
                            self.assertEqual(wire[HEADER.size:], timed_wire[40 + 8 * count:])
                    report = work / f'{tag}.csv'
                    self.command('report', '--run', moved, '--output', report)
                    with report.open() as handle:
                        self.assertEqual(next(csv.DictReader(handle))['time_delivery'], group)

    def test_invalid_axis_is_not_silently_dropped(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            config = work / 'bad.json'
            data = work / 'bad.csv'
            data.write_text('t,x\ninvalid,2\n')
            for selection in (7, 8, 17):
                doc = {'selection': selection, 'delivery': {'time_mode': 'tv'}, 'input': {
                    'source': {'path': str(data), 'format': 'csv', 'header': True, 'columns': ['x'], 'dtype': 'float64'}}}
                config.write_text(json.dumps(doc))
                self.assertIn('requires a time axis', self.command('check', '--config', config, ok=False))
                doc['input']['source']['time'] = {'column': 't', 'unit': 'unix_ms'}
                for mode in ('auto', 'only-v'):
                    doc['delivery']['time_mode'] = mode
                    config.write_text(json.dumps(doc))
                    self.assertIn('read-error', self.command('check', '--config', config, ok=False))

    def test_xor_value_bits_and_stale_baseline(self):
        stale = 0x7ff0000000000002
        values = struct.pack('<8Q', stale, 0, 1, stale, 1, (1 << 64) - 1, 0, 0)
        for selection in ('7', '8'):
            codec = ValueChunk(ROOT, selection)
            for payload in (b'', values[:8], values):
                rows = len(payload) // 8
                frame, _ = codec.encode(payload, rows, [])
                decoded, _ = codec.decode(frame, rows, [])
                self.assertEqual(decoded, payload)
                with self.assertRaises(RuntimeError):
                    codec.decode(frame[:-1], rows, [])

    def test_native_time_modes_and_coordinate_recovery(self):
        selections = (60, 62, 63, 64, *range(73, 79), 83, 84, 88)
        coordinate_selections = {63, 64, *range(73, 79)}
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            for selection in selections:
                params = {'epsilon': .01} if selection in (60, 62, 83, 84) else {}
                step = 1 if selection in (83, 84) else 1000
                ticks = [1000 + i * step for i in range(17)]
                coordinates = [i + .25 * (i % 2) for i in range(17)]
                values = [2 + i / 2 for i in range(17)]
                for mode, has_time, has_coordinate in [('auto', False, False), ('auto', True, False),
                                                        ('only-v', True, selection in coordinate_selections)]:
                    with self.subTest(selection=selection, mode=mode, has_time=has_time):
                        tag = f'{selection}-{mode}-{has_time}'
                        source = work / f'{tag}.csv'
                        source.write_text('t,x,v\n' + ''.join(f'{t},{x},{v}\n' for t, x, v in zip(ticks, coordinates, values)))
                        names = ['x', 'v'] if has_coordinate or selection == 88 else ['v']
                        spec = {'path': str(source), 'format': 'csv', 'header': True, 'columns': names,
                                'dtype': 'float32' if selection == 88 else 'float64'}
                        if has_time:
                            spec['time'] = {'column': 't', 'unit': 'unix_ms'}
                        doc = {'selection': selection, 'repetitions': 1, 'params': params, 'input': {'source': spec}}
                        if mode != 'auto':
                            doc['delivery'] = {'time_mode': mode}
                        if has_coordinate:
                            doc['input']['coordinate_column'] = 'x'
                        config = work / f'{tag}.json'
                        config.write_text(json.dumps(doc))
                        timed = mode == 'auto' and has_time
                        self.assertEqual(self.command('check', '--config', config)['time_mode'], 'tv' if timed else 'only-v')
                        run = work / tag
                        record = self.command('run', '--config', config, '--output', run)
                        self.assertEqual(record['time_delivery'], 'T+V' if timed else 'V')
                        if not has_time:
                            doc['delivery'] = {'time_mode': 'tv'}
                            config.write_text(json.dumps(doc))
                            self.assertIn('requires a time axis', self.command('check', '--config', config, ok=False))
                        source.unlink()
                        out = work / f'{tag}.bin'
                        result = self.command('recover', '--run', run, '--output', out)
                        self.assertEqual(result['rows'], len(values))
                        self.assertEqual('time_axis_output' in result, timed)
                        self.assertEqual('coordinate_axis_output' in result, has_coordinate)
                        if timed:
                            self.assertEqual(Path(result['time_axis_output']).read_bytes(), struct.pack('<17q', *ticks))
                        if has_coordinate:
                            self.assertEqual(Path(result['coordinate_axis_output']).read_bytes(), struct.pack('<17d', *coordinates))
                        if selection == 88:
                            self.assertEqual(out.read_bytes(), b''.join(struct.pack('<2f', x, v) for x, v in zip(coordinates, values)))
                        else:
                            recovered = struct.unpack('<17d', out.read_bytes())
                            for actual, expected in zip(recovered, values):
                                self.assertAlmostEqual(actual, expected, delta=record['max_abs_error'] + 1e-10)

    def test_layout_backends_on_direct_frames(self):
        from basebench.runner.delivery import Layout

        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'values.csv'
            source.write_text('x,y\n' + ''.join(f'{i},{2 * i}\n' for i in range(35)))
            available = Layout(ROOT, 'auto').simd
            for selection, name in ((73, 'split_piecewise_columns'), (88, 'pair_lane_layout')):
                frames = []
                for mode in ('scalar', 'avx2'):
                    with self.subTest(selection=selection, mode=mode):
                        tag = f'{selection}-{mode}'
                        config = work / f'{tag}.json'
                        doc = {'selection': selection, 'repetitions': 1, 'execution': {'layout_simd': mode},
                               'input': {'source': {'path': str(source), 'format': 'csv', 'header': True,
                                                    'dtype': 'float64' if selection == 73 else 'float32'}}}
                        if selection == 73:
                            doc['input']['coordinate_column'] = 'x'
                        config.write_text(json.dumps(doc))
                        if mode == 'avx2' and not available:
                            self.assertIn('unavailable on this CPU', self.command('check', '--config', config, ok=False))
                            continue
                        run = work / tag
                        rec = self.command('run', '--config', config, '--output', run)
                        self.assertEqual(rec['column_delivery']['origin'], 'direct')
                        frames.append((run / 'frame.bin').read_bytes())
                        stage, = [s for s in rec['performance']['stages'] if s['name'] == name]
                        out = work / f'{tag}.bin'
                        recovery = self.command('recover', '--run', run, '--output', out, '--layout-simd', mode)
                        stages = [stage]
                        if selection == 88:
                            stages.extend(s for s in recovery['performance']['stages'] if s['name'] == 'restore_pair_lane_layout')
                            self.assertEqual(len(stages), 2)
                        for stage in stages:
                            self.assertEqual((stage['scope'], stage['backend']), ('framework_layout', mode))
                            self.assertEqual(stage['vector_bytes'] + stage['scalar_bytes'], stage['output_bytes'])
                            self.assertGreater(stage['scalar_bytes'], 0)
                            self.assertEqual(stage['vector_bytes'] > 0, mode == 'avx2')
                self.assertTrue(all(frame == frames[0] for frame in frames))

    def test_list_discloses_only_value_entries(self):
        listing = self.command('list')
        grouped = self.command('list', '--group-by-family')['families']
        entries = {member['id']: member['column_and_execution_modes'] for group in grouped.values()
                   for members in group.values() for member in members}
        expected = {'7', '8', '17', '60', '62', '63', '64', *(str(n) for n in range(73, 79)), '83', '84', '88'}
        flat = {row['id']: row['column_and_execution_modes'] for row in listing['implemented']}
        value_only = {'89': 'CML1', '90': 'fpzip', '91': 'SZ2', '92': 'SZ3', '93': 'MGARD', '94': 'MDR1'}
        self.assertEqual({key for key, modes in flat.items() if 'time_modes' in modes}, expected | value_only.keys())
        for key in expected:
            self.assertEqual(flat[key], entries[key])
            self.assertEqual(set(flat[key]['time_modes']), {'auto', 'tv', 'only-v'})
            self.assertTrue(flat[key]['only_v']['entry'])
            self.assertTrue(flat[key]['only_v']['limitations'])
        self.assertIn('coordinate_column', flat['73']['only_v']['limitations'])
        for key, entry in value_only.items():
            with self.subTest(selection=key):
                self.assertEqual(flat[key], entries[key])
                self.assertEqual(flat[key]['time_modes'], ['auto', 'only-v'])
                self.assertEqual(flat[key]['only_v']['entry'], entry)
