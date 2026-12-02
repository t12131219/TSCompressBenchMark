import csv
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]


class BatchReportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('BASEBENCH_')}

    def command(self, program, *args, env=None, success=True):
        result = subprocess.run([ROOT / program, *map(str, args)], cwd=self.work, text=True, capture_output=True,
                                env={**self.env, **(env or {})})
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result

    def test_comparison_sort_group_and_missing_metrics(self):
        cases = []
        for name, speed, delivery, quality_type in [('slow', 3e6, 'V', 'bit-exact'), ('fast', 12e6, 'V', 'bit-exact'),
                                                      ('timed', 5e6, 'T+V', 'bit-exact'), ('lossy', 8e6, 'V', 'bounded-error'),
                                                      ('unavailable', None, 'V', 'bit-exact')]:
            status = 'passed' if speed is not None else 'incompatible'
            case = {'name': name, 'algorithm': 'Codec | Example', 'config': name + '.json', 'dataset': 'example',
                    'tags': {'type': {'subgroup': quality_type}}, 'status': status,
                    'dtype': ['float64', 'float32'] if name == 'timed' else 'float64', 'time_delivery': delivery}
            if speed is None:
                case['reason'] = 'No compatible input'
            else:
                record = {**case, 'compression_ratio_complete_delivery': 2.5, 'encode_bytes_per_second': speed,
                          'complete_delivery_bytes': 40, 'payload_bytes': 20, 'quality': {'rmse': 0.125},
                          'performance': {'stages': [
                              {'name': 'table_row_split', 'scope': 'framework_layout', 'direction': 'forward', 'wall_ns': 2_000_000},
                              {'name': 'restore_row_major_layout', 'scope': 'adapter', 'direction': 'reverse', 'wall_ns': 1_000_000},
                              {'name': 'compress', 'scope': 'native', 'direction': 'forward', 'wall_ns': 3_000_000}]}}
                case['record'] = f'{name}.json'
                (self.work / case['record']).write_text(json.dumps(record))
            cases.append(case)
        (self.work / 'records.json').write_text(json.dumps({'status': 'passed', 'cases': cases}))
        args = ('report', '--run', self.work, '--metrics', 'cr,encode_mb_s,payload_bytes,delivery_bytes,rmse,mae,acf_mae,stage_layout_ms',
                '--sort-by', 'encode_mb_s:desc', '--group-by', 'dataset,dtype')
        self.command('bin/basebench', *args, '--output', 'compare.csv')
        with (self.work / 'compare.csv').open(newline='') as file:
            rows = list(csv.DictReader(file))
        self.assertEqual([row['case'] for row in rows], ['fast', 'slow', 'unavailable', 'timed', 'lossy'])
        self.assertEqual([rows[0][key] for key in ('cr', 'encode_mb_s', 'payload_bytes', 'delivery_bytes', 'rmse', 'mae', 'acf_mae',
                                                  'stage_layout_ms', 'stage_layout_encode_ms', 'stage_layout_decode_ms')],
                         ['2.5', '12.0', '20', '40', '0.125', '', '', '3.0', '2.0', '1.0'])
        self.assertEqual((rows[2]['cr'], rows[2]['reason']), ('', 'No compatible input'))
        self.command('bin/basebench', *args, '--output', 'compare.md', '--format', 'md')
        markdown = (self.work / 'compare.md').read_text()
        self.assertEqual(markdown.count('### dataset: example, dtype: float64'), 3)
        self.assertIn(r'Codec \| Example', markdown)
        self.assertLess(markdown.index('| fast |'), markdown.index('| slow |'))
        self.assertIn('dtype: float64;float32, time_delivery: T+V', markdown)
        self.assertIn('quality_type: bounded-error', markdown)
        for key, value in [('--metrics', 'cr,missing'), ('--sort-by', 'missing'), ('--sort-by', 'cr:up'), ('--group-by', 'dataset,missing')]:
            failed = self.command('bin/basebench', 'report', '--run', self.work, '--output', 'invalid', key, value, success=False)
            self.assertIn('basebench:', failed.stderr)
            self.assertFalse((self.work / 'invalid').exists())

    def test_scripts_use_environment_and_write_report_after_run(self):
        directory = 'scripts/experiments/batch/'
        for script, args, case in [
            ('by-tag', ('--family', 'elf'), 'family'), ('by-dataset', ('--selection', '1'), 'dataset'),
            ('all', (), 'dataset'), ('by-dtype', ('--dtype', 'uint16'), 'input'), ('lossy', (), 'tags'),
            ('lossless', (), 'tags'), ('stream', (), 'tags'),
        ]:
            with self.subTest(script=script):
                result = self.command(directory + script + '.sh', *args, '--preview')
                self.assertIn(case, result.stdout)
        result = self.command(directory + 'by-dataset.sh', '--selection', '1', '--max-rows', '8',
                              '--format=md', '--progress', 'off',
                              env={'BASEBENCH_MAX_ROWS': '6', 'BASEBENCH_OUTPUT': 'result',
                                   'BASEBENCH_FORMAT': 'csv', 'BASEBENCH_METRICS': 'cr,rmse'})
        self.assertIn('"rows": 8', result.stdout)
        report = (self.work / 'result/compare.md').read_text()
        self.assertIn('| cr | rmse |', report)
        self.assertIn('| passed |', report)
        self.assertFalse((self.work / 'result/compare.csv').exists())

    def test_table_metrics_include_independent_recovery(self):
        from basebench.report import TABLE_METRICS

        (self.work / 'values.csv').write_text('a,b,c\n' + ''.join(f'{i},{-i},{2*i}\n' for i in range(35)))
        config = {'selection': 1, 'repetitions': 1, 'input': {'source': {
            'path': 'values.csv', 'format': 'csv', 'header': True, 'dtype': 'float32'}}}
        (self.work / 'config.json').write_text(json.dumps(config))
        (self.work / 'suite.json').write_text(json.dumps({'cases': [{'name': 'table', 'config': 'config.json'}]}))
        self.command('bin/basebench', 'suite', '--config', 'suite.json', '--output', 'run', '--verify-delivery', '--progress', 'off')
        record = json.loads((self.work / 'run/table/records.json').read_text())
        recovery = json.loads((self.work / 'run/table/recovery.json').read_text())
        expected = {field: record['performance'][field] for field in TABLE_METRICS[:3]}
        expected.update({field: recovery['performance'][field] for field in TABLE_METRICS[3:5]})
        for direction in ('encode', 'decode'):
            expected[f'table_child_{direction}_median_ns_sum'] = sum(
                group[f'{direction}_ns_median'] for group in record['column_groups'])
        stages = {stage['name']: stage for stage in record['performance']['stages']}
        expected['table_framework_forward_ns_sum'] = sum(stages[name]['wall_ns'] for name in
                                                         ('table_split_columns', 'table_pack_frames'))
        reverse = {stage['name']: stage for stage in recovery['performance']['stages']}
        expected['table_framework_recovery_reverse_ns_sum'] = sum(reverse[name]['wall_ns'] for name in
                                                                  ('table_unpack_frames', 'table_interleave_columns'))
        self.assertGreater(expected['table_recovery_bytes_per_second'], 0)
        self.assertEqual(expected['table_run_bytes_per_second'],
                         record['input_bytes'] * 1e9 / expected['table_run_wall_ns'])

        def report(name, *options):
            self.command('bin/basebench', 'report', '--run', 'run', '--output', name, *options)
            with (self.work / name).open(newline='') as stream:
                return next(csv.DictReader(stream))

        for row in (report('standard.csv'), report('selected.csv', '--metrics', ','.join(TABLE_METRICS))):
            self.assertEqual({field: row[field] for field in expected},
                             {field: str(value) for field, value in expected.items()})
            self.assertEqual(row['table_framework_validation_reverse_ns_sum'], '')
        (self.work / 'run/table/recovery.json').unlink()
        row = report('without-recovery.csv', '--metrics', ','.join(TABLE_METRICS))
        for field in (*TABLE_METRICS[3:5], 'table_framework_recovery_reverse_ns_sum'):
            self.assertEqual(row[field], '')

    def test_table_framework_metrics_count_included_stage_once_per_group(self):
        def stage(name, ns, group, **fields):
            return {'name': name, 'scope': 'framework_layout', 'direction': 'forward', 'wall_ns': ns,
                    'column_group': [group], **fields}

        record = {'status': 'passed', 'column_groups': [{'encode_ns_median': 1, 'decode_ns_median': 2}],
                  'performance': {'stages': [stage('rearrange', 11, 0, includes=['split']), stage('split', 5, 0),
                                             stage('split', 3, 1), stage('execute', 40, 0, scope='framework_execution')]}}
        (self.work / 'records.json').write_text(json.dumps(record))
        field = 'table_framework_forward_ns_sum'
        self.command('bin/basebench', 'report', '--run', '.', '--output', 'overhead.csv', '--metrics', field)
        with (self.work / 'overhead.csv').open(newline='') as stream:
            self.assertEqual(next(csv.DictReader(stream))[field], '14')
