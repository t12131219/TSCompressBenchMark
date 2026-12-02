import json
from pathlib import Path
import subprocess
import tempfile
import unittest



ROOT = Path(__file__).resolve().parents[2]


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)

    def cli(self, *args, success=True):
        result = subprocess.run([ROOT / 'bin/basebench', *args], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr or result.stdout)
        return json.loads(result.stdout) if success else result.stderr

    def suite(self, config, *args, success=True):
        path = self.work / 'suite.json'
        path.write_text(json.dumps(config))
        return self.cli('suite', '--config', path, *args, success=success)

    @staticmethod
    def case(name, example, **kwargs):
        return {'name': name, 'config': str(ROOT / 'examples' / (example + '.json')), **kwargs}

    def test_registry_family_differences(self):
        path = ROOT / 'configs/codecs/registry.json'
        registry = json.loads(path.read_text(encoding='utf-8'))
        rows = registry['selections']
        self.assertEqual(len(rows), registry['selection_count'])
        self.assertEqual(len({row['project'] for row in rows}), registry['project_count'])
        self.assertEqual((registry['selection_count'], registry['project_count']), (88, 34))
        for row in rows:
            with self.subTest(selection=row['id']):
                self.assertIsInstance(row['family_diff'], str)
                self.assertTrue(row['family_diff'].strip())

    def test_list_selection_and_family_filters(self):
        result = self.cli('list', '--selection', '1')
        self.assertEqual(set(result), {'implemented', 'pending'})
        self.assertEqual(result['pending'], [])
        elf, = result['implemented']
        self.assertEqual(elf['id'], '1')
        self.assertEqual(elf['algorithm'], 'ELF')
        self.assertEqual(elf['family'], {'group': 'predictive', 'subgroup': 'elf'})
        self.assertIn('XOR', elf['family_diff'])
        self.assertIn('column_and_execution_modes', elf)
        self.assertTrue(elf['configurations'])

        rows = self.cli('list', '--family', 'elf')['implemented']
        self.assertEqual([row['id'] for row in rows], ['1', '2', '3', '4'])
        self.assertEqual(rows[0], elf)
        rows = self.cli('list', '--family-group', 'predictive')['implemented']
        self.assertEqual({row['id'] for row in rows}, {*map(str, range(1, 9)), *map(str, range(16, 22)), '65', '86', '89', '91', '92'})
        self.assertTrue(all(row['family']['group'] == 'predictive' for row in rows))

        rows = self.cli('list', '--family', 'elf', '--family', 'zfp', '--family', 'alp',
                        '--family-group', 'predictive', '--family-group', 'transform')['implemented']
        self.assertEqual([row['id'] for row in rows], ['1', '2', '3', '4', '31'])
        result = self.cli('list', '--selection', '1', '--family', 'chimp')
        self.assertEqual(result, {'implemented': [], 'pending': []})

    def test_list_group_by_family(self):
        grouped = self.cli('list', '--group-by-family')['families']
        self.assertEqual(len(grouped), 7)
        self.assertEqual([row['id'] for row in grouped['numeric-coding']['fpzip']], ['90'])
        self.assertEqual([row['id'] for row in grouped['predictive']['elf']], ['1', '2', '3', '4'])
        flat = self.cli('list')
        listed = {row['id']: row for row in flat['implemented'] + flat['pending']}
        seen = []
        for group, subgroups in grouped.items():
            for subgroup, rows in subgroups.items():
                for row in rows:
                    seen.append(row['id'])
                    self.assertEqual(row['family'], {'group': group, 'subgroup': subgroup})
                    source = listed[row['id']]
                    for key in ('algorithm', 'family_diff', 'domain', 'mechanism'):
                        self.assertEqual(row[key], source[key])
                    self.assertEqual(row['variants'], source.get('variants', {}))
                    self.assertEqual(len(row['configurations']), len(source['configurations']))
                    for summary, config in zip(row['configurations'], source['configurations']):
                        self.assertEqual(summary, {key: config[key] for key in
                                                   ('name', 'config', 'operation', 'tags', 'input_error') if key in config})
        self.assertCountEqual(seen, listed.keys())
        elf = grouped['predictive']['elf'][0]
        transport = next(config for config in elf['configurations'] if config['name'] == '1-elf-transport-f64')
        self.assertEqual(transport['tags']['processing'], {'input': 'stream', 'first_output': 'sample'})
        result = self.cli('list', '--family', 'elf', '--group-by-family')
        self.assertEqual(result, {'families': {'predictive': {'elf': grouped['predictive']['elf']}}})

    def test_family_catalog_and_select_only(self):
        rows = self.cli('list')['implemented']
        self.assertEqual(len(rows), 88)
        self.assertEqual({row['id'] for row in rows}, {str(n) for n in (*range(1, 22), *range(28, 95))})
        self.assertEqual({row['id']: row['algorithm'] for row in rows if int(row['id']) >= 89},
                         {'89': 'Camel', '90': 'FPZIP', '91': 'SZ2', '92': 'SZ3', '93': 'MGARD-X', '94': 'MDR-X'})
        self.assertTrue(all(row['family']['group'] and row['family']['subgroup'] and row['domain']
                            and row['mechanism'] and row['configurations'] for row in rows))
        for family, ids in [('chimp', {'5', '6'}), ('sprintz', {'18', '19', '20', '21'}), ('camel', {'89'})]:
            plan = self.suite({'select': {'family': {'subgroup': [family]}}}, '--preview')
            self.assertEqual({row['selection'] for row in plan['cases']}, ids)
        camel, = self.suite({'select': {'family': {'subgroup': ['camel']}, 'type': {'group': ['lossy']},
                                       'input': {'dtype': ['float64']}}}, '--preview')['cases']
        self.assertEqual(camel['tags']['type'], {'group': 'lossy', 'subgroup': 'observed-error'})
        self.assertEqual(camel['tags']['processing'], {'input': 'batch', 'first_output': 'block'})
        plan = self.suite({'select': {'family': {'group': ['byte-general']}, 'mechanism': ['lz-match']}}, '--preview')
        self.assertEqual({row['selection'] for row in plan['cases']}, {'32', *map(str, range(34, 41))})

    def test_zfp_parameters_are_resolved_before_selection_and_delivery(self):
        cases = [self.case('exact', 'zfp-reversible-f64'), self.case('rate', 'zfp-reversible-f64',
                 params={'mode': 'rate', 'parameter': 8.0})]
        select = {'family': {'subgroup': ['zfp']}}
        suite = {'cases': cases, 'select': select}
        plan = self.suite(suite, '--preview')
        self.assertEqual((plan['selection_count'], plan['configuration_count']), (1, 2))
        for group, name in [('lossless', 'exact'), ('lossy', 'rate')]:
            select['type'] = {'group': [group]}
            plan = self.suite(suite, '--preview')
            self.assertEqual([row['name'] for row in plan['cases']], [name])
            output = self.work / group
            result = self.suite(suite, '--output', output, '--verify-delivery')
            row = result['cases'][0]
            self.assertEqual(row['tags'], plan['cases'][0]['tags'])
            self.assertEqual(row['input']['dtype'], ['float64'])
            self.assertTrue((output / name / 'restored.bin').is_file())
            self.assertTrue((output / name / 'recovery.json').is_file())

    def test_sz_quality_tags(self):
        for codec in ('sz2', 'sz3'):
            row, = self.cli('list', '--family', codec)['implemented']
            self.assertEqual(row['family'], {'group': 'predictive', 'subgroup': codec})
            self.assertEqual(row['column_and_execution_modes']['joint_columns'], 'native')
            for case in row['configurations']:
                self.assertEqual(case['tags']['type'], {'group': 'lossy', 'subgroup': 'bounded-error'})
                self.assertEqual(case['tags']['error_bound']['maximum'], .001)
                self.assertEqual(case['delivery']['time_fields'], 'V')

    def test_stream_output_and_actual_value_type(self):
        cases = [self.case('transport', 'elf-transport-f64'), self.case('elf-lifecycle', 'elf-lifecycle'),
                 self.case('chimp-lifecycle', 'chimpn-lifecycle'), self.case('chimp-batch', 'chimpn-f64'),
                 self.case('pbepla', 'pbepla-stream')]
        select = {'processing': {'input': ['stream']}, 'input': {'dtype': ['float32', 'float64']}}
        suite = {'cases': cases, 'select': select}
        plan = self.suite(suite, '--preview')
        self.assertEqual([row['name'] for row in plan['cases']], ['transport', 'elf-lifecycle', 'chimp-lifecycle'])
        select['input']['dtype'] = ['float32']
        self.assertEqual([r['name'] for r in self.suite(suite, '--preview')['cases']], ['elf-lifecycle'])
        select['input']['dtype'] = ['float64']
        select['processing']['first_output'] = ['sample']
        self.assertEqual([r['name'] for r in self.suite(suite, '--preview')['cases']], ['transport'])
        select['processing'] = {'input': ['replay']}
        result = self.suite(suite, '--preview')['cases']
        self.assertEqual([r['name'] for r in result], ['pbepla'])
        self.assertEqual(result[0]['tags']['error_bound']['maximum'], 1.)
        cases[-1]['params'] = {'target_epsilon': 0.25}
        result = self.suite(suite, '--preview')['cases']
        self.assertFalse(result[0]['tags']['error_bound']['bound_met'])
        select['error_bound'] = {'at_most': 0.25}
        self.assertIn('no configurations match select', self.suite(suite, '--preview', success=False))

    def test_partial_precision_and_explicit_cases(self):
        cases = [self.case('raw', 'zstd-bytes'), self.case('values', 'zstd-f64'),
                 self.case('acd-exact', 'acd-float64'), self.case('acd-pair', 'acd-f32-pair', params={'pair_layout': 'packed'})]
        plan = self.suite({'cases': cases, 'select': {'type': {'group': ['lossless']},
                           'input': {'dtype': ['float64']}}}, '--preview')
        self.assertEqual([row['name'] for row in plan['cases']], ['values', 'acd-exact'])
        plan = self.suite({'cases': cases, 'select': {'type': {'subgroup': ['observed-error']}}}, '--preview')
        self.assertEqual([row['name'] for row in plan['cases']], ['acd-pair'])
        original = self.cli('suite', '--config', ROOT / 'configs/suites/zstd-levels.json', '--preview')
        self.assertEqual([r['name'] for r in original['cases']], ['zstd-1', 'zstd-3', 'zstd-9'])
        self.assertEqual([r['params']['level'] for r in original['cases']], [1, 3, 9])

    def test_invalid_and_empty_choices_do_not_start_execution(self):
        output = self.work / 'output'
        cases = [self.case('raw', 'zstd-bytes')]
        for selection, message in [({'family': {'subgroup': ['zzz']}}, 'unknown label'),
                                   ({'family': {'subgroup': ['chimp']}}, 'no configurations match')]:
            err = self.suite({'cases': cases, 'select': selection}, '--output', output, success=False)
            self.assertIn(message, err)
            self.assertFalse(output.exists())
