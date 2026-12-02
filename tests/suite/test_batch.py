import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench import catalog

ROOT = Path(__file__).resolve().parents[2]


class BatchTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.env = {key: value for key, value in os.environ.items() if not key.startswith('BASEBENCH_')}

    def cli(self, *args, env=None, success=True):
        result = subprocess.run([ROOT / 'bin/basebench', 'suite', *map(str, args)], cwd=self.work,
                                env={**self.env, **(env or {})}, text=True, capture_output=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return json.loads(result.stdout) if success else result.stderr

    def preview(self, *args, **kwargs):
        return self.cli(*args, '--preview', **kwargs)

    def manifest(self, *datasets):
        path = self.work / 'datasets.json'
        path.write_text(json.dumps({'datasets': datasets}))
        return path

    def test_catalog_selectors(self):
        zfp = self.preview('--selection', '31', '--all-variants')['cases']
        variants = catalog.registry(ROOT)['31']['variants']
        self.assertEqual({case['name'] for case in zfp}, {'selection-31', *(f'31-{name}' for name in variants)})
        by_family = self.preview('--family', 'elf', '--family', 'chimp', '--family-group', 'predictive')['cases']
        self.assertEqual({case['selection'] for case in by_family}, {'1', '2', '3', '4', '5', '6'})
        for options, expected in [
            (('--mechanism', 'lz-match', '--domain', 'bytes', '--domain', 'time-series'),
             {'32', '34', '35', '36', '37', '38', '39', '40', '43'}),
            (('--processing-input', 'stream', '--first-output', 'sample'), {'1', '2', '4'}),
            (('--processing-input', 'stream', '--first-output', 'block', '--type', 'lossless'),
             {'1', '2', '3', '4', '6', '35'}),
            (('--type', 'lossy', '--type-subgroup', 'bounded-error', '--error-bound-at-most', '0.000001',
              '--error-bound-at-most', '0.1'), {'31', '91', '92', '93'}),
            (('--type', 'lossy', '--control', 'acf', '--metric', 'acf'), {'44', '45', '46', '47'}),
        ]:
            with self.subTest(options=options):
                cases = self.preview(*options)['cases']
                self.assertEqual({case['selection'] for case in cases}, expected)
        exact = self.preview('--type', 'lossless', '--type-subgroup', 'byte-exact', '--input-format', 'bytes')['cases']
        self.assertTrue(all(c['tags']['input'] == {'dtype': [], 'format': 'bytes'} for c in exact))
        numeric = self.preview('--dtype', 'float32', '--dtype', 'float64', '--dtype', 'int64', '--dtype', 'uint16')['cases']
        self.assertTrue(all(set(c['tags']['input']['dtype']) & {'float32', 'float64', 'int64', 'uint16'} for c in numeric))
        self.assertTrue({'float32', 'float64', 'int64', 'uint16'} <= {dt for c in numeric for dt in c['tags']['input']['dtype']})

    def test_directory_and_manifest_cartesian_product(self):
        directory = self.work / 'data'
        nested = directory / 'nested'
        nested.mkdir(parents=True)
        (directory / 'a.csv').write_text('value\n1.25\n2.5\n')
        (nested / 'b.txt').write_text('value\n2.5\n1.25\n')
        header = b"{'descr': '<f4', 'fortran_order': False, 'shape': (2,), }"
        header += b' ' * (-(len(header) + 11) % 16) + b'\n'
        (nested / 'c.npy').write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + struct.pack('<2f', 2.5, 1.25))
        (nested / 'ignored.json').write_text('{}')
        args = ('--selection', 1, '--selection', 5, '--data-dir', 'data')
        shallow = self.preview(*args)['cases']
        self.assertEqual([case['dataset'] for case in shallow], ['a.csv', 'a.csv'])
        recursive = self.preview(*args, '--recursive')['cases']
        self.assertEqual({(case['selection'], case['dataset']) for case in recursive},
                         {(selection, name) for selection in ('1', '5') for name in ('a.csv', 'nested/b.txt', 'nested/c.npy')})
        self.assertTrue(all(case['input']['rows'] == 2 for case in recursive))
        manifest = self.manifest({'name': 'csv', 'path': 'data/a.csv', 'format': 'csv', 'dtype': 'float32'},
                                 {'name': 'npy', 'path': 'data/nested/c.npy', 'format': 'npy'})
        cases = self.preview('--selection', 1, '--selection', 5, '--data-manifest', manifest.name)['cases']
        self.assertEqual(len(cases), 4)
        self.assertEqual(len({case['name'] for case in cases}), 4)
        self.assertTrue(all(case['configuration_sources']['manifest'] == str(manifest) for case in cases))
        self.assertTrue(all(Path(case['input']['source']['path']).is_file() for case in cases))

    def test_effective_options_match_preview_and_run(self):
        (self.work / 'data.csv').write_text('t,x,y\n1000,1.25,10.25\n1001,2.5,11.5\n1002,3.75,12.75\n1003,4.5,13.5\n')
        manifest = self.manifest({'name': 'timed', 'path': 'data.csv', 'format': 'csv', 'dtype': 'float32',
                                  'max_rows': 4, 'value_column': 'x', 'time_column': 't', 'repetitions': 7,
                                  'params': {'block_values': 64}})
        env = {'BASEBENCH_MAX_ROWS': '3', 'BASEBENCH_VALUE_COLUMN': 'y', 'BASEBENCH_CPU_BUDGET': '1',
               'BASEBENCH_REPETITIONS': '2', 'BASEBENCH_PARAMS_JSON': '{"block_values":32}'}
        args = ('--selection', 1, '--selection', 16, '--data-manifest', manifest, '--incompatible', 'record',
                '--time-mode', 'only-v', '--max-rows', 2, '--native-threads', 1, '--external-workers', 1,
                '--delivery-columns', 'joint', '--layout-simd', 'scalar', '--min-encode-ms', 0.01, '--min-decode-ms', 0.01)
        planned = self.preview(*args, env=env)
        run = self.work / 'run'
        result = self.cli(*args, '--output', run, '--progress', 'off', env=env)
        self.assertEqual((result['candidate_count'], result['success_count'], result['incompatible_count'], result['failure_count']), (2, 1, 1, 0))
        for before, after in zip(planned['cases'], result['cases'], strict=True):
            for key in ('name', 'selection', 'input', 'tags', 'delivery', 'configuration_sources'):
                self.assertEqual(before[key], after[key])
        accepted, rejected = result['cases']
        self.assertEqual(accepted['input']['columns'], ['y'])
        self.assertEqual(accepted['input']['rows'], 2)
        self.assertEqual(accepted['input']['source']['time'], {'column': 't', 'unit': 'unix_ms'})
        self.assertEqual(accepted['params']['block_values'], 32)
        self.assertEqual(accepted['configuration_sources']['overrides']['input.max_rows'], 'cli')
        self.assertEqual(accepted['configuration_sources']['overrides']['input.value_column'], 'BASEBENCH_VALUE_COLUMN')
        record = json.loads((run / accepted['record']).read_text())
        self.assertGreaterEqual(record['repetitions'], 2)
        self.assertEqual(record['repetitions'], len(record['performance']['repetitions']))
        self.assertGreaterEqual(record['performance']['encode_ns_total'], 10_000)
        self.assertGreaterEqual(record['performance']['decode_ns_total'], 10_000)
        self.assertEqual(rejected['status'], 'incompatible')
        self.assertIn('requires float64', rejected['reason'])
        self.assertEqual(rejected['reason'], planned['cases'][1]['reason'])
        self.assertFalse((run / rejected['name']).exists())
        denied = self.work / 'denied'
        error = self.cli(*args, '--incompatible', 'fail', '--output', denied, env=env, success=False)
        self.assertIn(rejected['reason'], error)
        self.assertFalse(denied.exists())

    def test_cli_native_threads_override_environment_params(self):
        cases = self.preview('--selection', '40', '--all-variants', '--native-threads', '1',
                             env={'BASEBENCH_PARAMS_JSON': '{"workers":1}'})['cases']
        worker_config = next(case for case in cases if Path(case['config']).name == 'zstd-f64.json')
        self.assertEqual(worker_config['execution']['native_threads'], 1)
        self.assertEqual(worker_config['params']['workers'], 0)

    def test_all_counts_and_environment_incompatibility(self):
        ids = set(catalog.registry(ROOT))
        plan = self.preview('--all')
        self.assertEqual(plan['configuration_count'], 88)
        self.assertEqual({case['selection'] for case in plan['cases']}, ids)
        result = self.cli('--all', '--data', 'missing.csv', '--output', self.work / 'all', '--progress', 'off')
        self.assertEqual({case['selection'] for case in result['cases']}, ids)
        self.assertEqual((result['candidate_count'], result['success_count'], result['incompatible_count'], result['failure_count']), (88, 0, 88, 0))
        (self.work / 'value.csv').write_text('value\n1.25\n')
        manifest = self.manifest({'name': 'float', 'path': 'value.csv', 'format': 'csv', 'dtype': 'float32'})
        row = self.preview('--selection', 1, '--data-manifest', manifest,
                           env={'BUILD_DIR': str(self.work / 'missing-build')})['cases'][0]
        threads = self.preview('--selection', 1, '--type', 'lossless', '--data-manifest', manifest,
                               '--native-threads', 2)['cases'][0]
        self.assertEqual(threads['status'], 'incompatible')
        self.assertIn('does not expose native threading', threads['reason'])
        if not (ROOT / 'runtime/lib/libbasebench_elf.so').is_file():
            self.assertEqual(row['status'], 'incompatible')
            self.assertIn('libbasebench_elf.so', row['reason'])
