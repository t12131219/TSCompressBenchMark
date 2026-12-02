import csv
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner.delivery import Layout

ROOT = Path(__file__).resolve().parents[2]


class TableDeliveryTests(unittest.TestCase):
    def command(self, *args):
        process = subprocess.run([ROOT / 'bin/basebench', *args], text=True, capture_output=True)
        self.assertEqual(process.returncode, 0, process.stderr)
        return json.loads(process.stdout)

    def test_layout_selection_when_avx2_is_unavailable(self):
        from basebench.runner.delivery import bind

        def without_avx2(lib, name, args, result):
            return (lambda: 0) if name == 'bb_layout_avx2' else bind(lib, name, args, result)

        with patch('basebench.runner.delivery.bind', side_effect=without_avx2):
            with self.assertRaisesRegex(ValueError, 'unavailable on this CPU'):
                Layout(ROOT, 'avx2')
            payload = bytes(range(128))
            restored, stage = Layout(ROOT, 'auto').pack((payload,))
            self.assertEqual(restored, payload)
            self.assertEqual((stage['backend'], stage['vector_bytes'], stage['scalar_bytes']), ('scalar', 0, 128))

    def test_interleave_matches_scalar_values_and_counts(self):
        scalar = Layout(ROOT, 'scalar')
        automatic = Layout(ROOT, 'auto')
        rows = 35
        for widths in ((1, 1), (2, 2), (4, 4), (8, 8), (4, 4, 8), (8, 8, 8, 8)):
            with self.subTest(widths=widths):
                cols = tuple(bytes((i * 71 + j * 13) % 256 for j in range(rows * width))
                             for i, width in enumerate(widths))
                expected = b''.join(data[i * width:(i + 1) * width] for i in range(rows)
                                    for data, width in zip(cols, widths, strict=True))
                self.assertEqual(scalar.join(cols, rows, widths)[0], expected)
                actual, stage = automatic.join(cols, rows, widths)
                self.assertEqual(actual, expected)
                recovered, split = automatic.split(actual, rows, widths)
                self.assertEqual(recovered, cols)
                if automatic.simd:
                    self.assertGreater(split['vector_bytes'], 0)
                self.assertEqual(stage['vector_bytes'] + stage['scalar_bytes'], len(expected))
                if automatic.simd:
                    self.assertGreater(stage['vector_bytes'], 0)
                    self.assertGreater(stage['scalar_bytes'], 0)

    def test_public_elf_table_and_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'table.csv'
            source.write_text('x,y,z\n' + ''.join(f'{i},{-i},{i // 4}\n' for i in range(65)))
            expected = b''.join(struct.pack('<3f', i, -i, i // 4) for i in range(65))
            modes = ('scalar', 'auto', 'avx2') if Layout(ROOT, 'auto').simd else ('scalar', 'auto')
            for mode in modes:
                case = work / mode
                spec = work / f'{mode}.json'
                spec.write_text(json.dumps({
                    'selection': 4, 'repetitions': 1, 'params': {'operation': 'lifecycle', 'block_values': 32},
                    'input': {'source': {'path': str(source), 'format': 'csv', 'dtype': 'float32', 'header': True}},
                    'delivery': {'columns': 'separate'}, 'execution': {'layout_simd': mode},
                }))
                self.assertEqual(self.command('check', '--config', spec)['column_delivery']['groups'], [[0], [1], [2]])
                run = self.command('run', '--config', spec, '--output', case)
                saved = work / f'{mode}-saved'
                saved.mkdir()
                frame = (case / 'frame.bin').read_bytes()
                metadata = (case / 'frame.json').read_bytes()
                if mode == 'scalar':
                    scalar_wire = (frame, metadata)
                else:
                    self.assertEqual((frame, metadata), scalar_wire)
                self.assertEqual(run['complete_delivery_bytes'], len(frame) + len(metadata))
                (saved / 'frame.bin').write_bytes(frame)
                (saved / 'frame.json').write_bytes(metadata)
                out = work / f'{mode}.bin'
                receipt = self.command('recover', '--run', saved, '--layout-simd', mode, '--output', out)
                self.assertEqual(out.read_bytes(), expected)
                self.assertEqual(receipt['columns'], ['x', 'y', 'z'])
                for execution in (run['execution'], receipt['execution']):
                    if mode == 'scalar':
                        self.assertEqual(execution['layout_vector_bytes'], 0)
                    elif mode == 'avx2':
                        self.assertGreater(execution['layout_vector_bytes'], 0)
                report = work / f'{mode}.csv'
                self.command('report', '--run', case, '--stage-samples', '--output', report)
                with report.open() as stream:
                    stages = list(csv.DictReader(stream))
                self.assertTrue(any(stage['column_group'] == '2' for stage in stages))
                self.assertTrue(any(stage['name'] == 'table_pack_frames' and stage['vector_bytes'] != ''
                                    for stage in stages))

    def test_independent_row_blocks_with_time_and_short_tail(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'samples.csv'
            rows = 69
            axis = [1700000000000 + i * 1000 for i in range(rows)]
            source.write_text('t,st,x\n' + ''.join(f'{t},1699999999000,{i // 3}\n' for i, t in enumerate(axis)))
            doc = {
                'selection': 8, 'repetitions': 1,
                'input': {'source': {'path': str(source), 'format': 'csv', 'dtype': 'float64',
                                     'header': True, 'columns': ['x'], 'time': {'column': 't', 'unit': 'unix_ms'},
                                     'start_time': {'column': 'st', 'unit': 'unix_ms'}}},
                'delivery': {'independent_rows': 32},
                'execution': {'layout_simd': 'auto'},
            }
            workers = min(3, len(os.sched_getaffinity(0)))
            doc['execution'].update(cpu_budget=workers, external_workers=workers)
            config = work / 'config.json'
            config.write_text(json.dumps(doc))
            self.assertEqual(self.command('check', '--config', config)['execution']['external_tasks'], 3)
            run = work / 'run'
            receipt = self.command('run', '--config', config, '--output', run)
            self.assertEqual([(g['row_start'], g['rows']) for g in receipt['column_groups']],
                             [(0, 32), (32, 32), (64, 5)])
            saved = work / 'saved'
            saved.mkdir()
            for name in ('frame.bin', 'frame.json'):
                (run / name).rename(saved / name)
            values = work / 'values.bin'
            restored = self.command('recover', '--run', saved, '--external-workers', str(workers),
                                    '--cpu-budget', str(workers), '--output', values)
            self.assertEqual(restored['execution']['external_workers'], workers)
            if workers > 1:
                self.assertGreater(restored['execution']['external_workers_observed'], 0)
            self.assertEqual(values.read_bytes(), struct.pack(f'<{rows}d', *(i // 3 for i in range(rows))))
            self.assertEqual(Path(restored['time_axis_output']).read_bytes(), struct.pack(f'<{rows}q', *axis))
            self.assertEqual(Path(restored['start_time_output']).read_bytes(), struct.pack('<q', 1699999999000) * rows)
            self.assertGreater(restored['performance']['table_recovery_bytes_per_second'], 0)
            report = work / 'stages.csv'
            self.command('report', '--run', run, '--stages', '--output', report)
            with report.open() as stream:
                self.assertIn('64', {row['row_start'] for row in csv.DictReader(stream)})
            self.assertEqual(self.command('report', '--run', run, '--time-delivery', 'V',
                                          '--output', work / 'v.csv')['rows'], 0)
            self.assertEqual(self.command('report', '--run', run, '--time-delivery', 'T+ST+V',
                                          '--output', work / 'tv.csv')['rows'], 1)

    def test_actsd_missing_policy_applies_before_pairing(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'table.csv'
            source.write_text('t,x,y,z\n10,1,2,3\n11,4,,6\n12,7,8,9\n13,10,11,\n')
            for mode, words, ticks in (
                ('drop', struct.pack('<6f', 1, 2, 3, 7, 8, 9), [10, 12]),
                ('nan', struct.pack('<4fIf5fI', 1, 2, 3, 4, 0x7fc00000, 6, 7, 8, 9, 10, 11, 0x7fc00000), [10, 11, 12, 13]),
            ):
                config = work / f'{mode}.json'
                config.write_text(json.dumps({
                    'selection': 88, 'params': {'missing': mode}, 'repetitions': 1,
                    'input': {'source': {'path': str(source), 'format': 'csv', 'dtype': 'float32', 'header': True,
                                         'time': {'column': 't', 'unit': 'unix_ms'}}},
                    'delivery': {'columns': 'auto', 'time_mode': 'tv', 'independent_rows': 2},
                }))
                self.assertEqual(self.command('check', '--config', config)['shape'], [len(ticks), 3])
                run = work / mode
                self.command('run', '--config', config, '--output', run)
                out = work / f'{mode}.bin'
                result = self.command('recover', '--run', run, '--output', out)
                self.assertEqual(out.read_bytes(), words)
                self.assertEqual(Path(result['time_axis_output']).read_bytes(), struct.pack(f'<{len(ticks)}q', *ticks))

    def test_default_auto_partitions_and_recovers(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            for selection, dtype, fmt, cols, width, params in (
                (1, 'float32', 'f', 3, 1, {}),
                (88, 'float32', 'f', 1, 2, {}),
                (88, 'float32', 'f', 3, 2, {}),
                (79, 'float32', 'f', 1, 2, {'pair_layout': 'morton'}),
                (79, 'float32', 'f', 3, 2, {'pair_layout': 'concat'}),
                (79, 'int64', 'q', 3, 2, {'pair_layout': 'concat-int'}),
                *((n, 'uint8', 'B', 129, 128, {}) for n in range(18, 22)),
                (18, 'uint16', 'H', 5, 2, {'path': 'lowdim'}),
                (19, 'uint8', 'B', 6, 4, {'path': 'lowdim'}),
                (18, 'uint8', 'B', 130, 125, {'native_query': True}),
            ):
                with self.subTest(selection=selection, columns=cols, params=params):
                    tag = f'{selection}-{dtype}-{cols}'
                    source = work / f'{tag}.csv'
                    names = [f'c{i}' for i in range(cols)]
                    rows = [[(r * 7 + c * 3) % 251 for c in range(cols)] for r in range(17)]
                    source.write_text(','.join(names) + '\n' + ''.join(','.join(map(str, row)) + '\n' for row in rows))
                    expected = b''.join(struct.pack(f'<{cols}{fmt}', *row) for row in rows)
                    config = work / f'{tag}.json'
                    doc = {'selection': selection, 'params': params, 'repetitions': 1,
                           'input': {'source': {'path': str(source), 'format': 'csv', 'dtype': dtype, 'header': True}}}
                    config.write_text(json.dumps(doc))
                    groups = [list(range(i, min(i + width, cols))) for i in range(0, cols, width)]
                    self.assertEqual(self.command('check', '--config', config)['column_delivery']['groups'], groups)
                    run = work / tag
                    record = self.command('run', '--config', config, '--output', run)
                    self.assertEqual(record['input_bytes'], len(expected))
                    self.assertEqual(sum(group['input_bytes'] for group in record['column_groups']), len(expected))
                    self.assertEqual(record['column_delivery']['groups'], groups)
                    if params.get('native_query'):
                        self.assertTrue(all(group['native_queries']['samples'] for group in record['column_groups']))
                    source.unlink()
                    out = work / f'{tag}.bin'
                    recovered = self.command('recover', '--run', run, '--output', out)
                    self.assertEqual(recovered['columns'], names)
                    self.assertEqual(out.read_bytes(), expected)
                    doc['delivery'] = {'columns': 'joint'}
                    source.write_text(','.join(names) + '\n' + ','.join(map(str, rows[0])) + '\n')
                    config.write_text(json.dumps(doc))
                    failure = subprocess.run([ROOT / 'bin/basebench', 'check', '--config', config],
                                             text=True, capture_output=True)
                    self.assertNotEqual(failure.returncode, 0)
                    self.assertIn('does not have a joint codec entry', failure.stderr)

    def test_acd_separate_uses_word_entry_and_padding_rejects_discarded_lane(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'values.csv'
            source.write_text('x,y\n-100,33\n200,-44\n')
            config = work / 'config.json'
            doc = {'selection': 79, 'repetitions': 1, 'params': {'pair_layout': 'concat-int', 'pair_bits': 64},
                   'input': {'source': {'path': str(source), 'format': 'csv', 'header': True, 'dtype': 'int64', 'columns': ['x']}}}
            config.write_text(json.dumps(doc))
            failure = subprocess.run([ROOT / 'bin/basebench', 'check', '--config', config], text=True, capture_output=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn('discards the first lane', failure.stderr)
            doc['delivery'] = {'columns': 'separate'}
            doc['input']['source']['columns'].append('y')
            config.write_text(json.dumps(doc))
            run = work / 'run'
            record = self.command('run', '--config', config, '--output', run)
            self.assertEqual(record['column_delivery']['groups'], [[0], [1]])
            out = work / 'values.bin'
            self.command('recover', '--run', run, '--output', out)
            self.assertEqual(out.read_bytes(), struct.pack('<4q', -100, 33, 200, -44))
