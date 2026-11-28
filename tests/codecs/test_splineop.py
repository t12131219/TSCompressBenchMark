import json
import struct
import tempfile
import unittest
from pathlib import Path

from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class SplineOPTests(unittest.TestCase):
    def test_joint_model_and_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            values = [[10 + 2 * t, 200 - 3 * t] for t in range(16)]
            (work / 'values.csv').write_text('a,b\n' + ''.join(f'{a},{b}\n' for a, b in values))
            doc = {'selection': '66', 'repetitions': 2,
                   'input': {'source': {'path': 'values.csv', 'format': 'csv', 'header': True, 'dtype': 'float64'}},
                   'params': {'nstates': 1, 'beta': 1e8, 'initial_speeds': [[2, -3]],
                              'candidates': [[pair] for pair in values]}}
            config = work / 'options.json'
            config.write_text(json.dumps(doc))
            self.assertEqual(check(config, ROOT)['shape'], (16, 2))
            result = run(ROOT, config, work / 'run')
            frame = work / 'run/frame.bin'
            self.assertEqual(struct.unpack('<4sBBHII', frame.read_bytes()[:16]), (b'SPO2', 0, 0, 2, 16, 1))
            self.assertEqual(result['quality']['compared_values'], 32)
            stages = {s['name']: s for s in result['performance']['stages']}
            for name, size in (('copy_candidates', 256), ('copy_initial_speeds', 16), ('model_storage', 66)):
                step = stages[f'splineop_{name}']
                self.assertEqual((step['scope'], step['direction'], step['allocated_bytes']), ('adapter', 'forward', size))
                self.assertEqual(len(step['samples']), 2)
                self.assertTrue(all(s['wall_ns'] > 0 and s['cpu_ns'] > 0 for s in step['samples']))
            (work / 'values.csv').unlink()
            recovered = recover(ROOT, work / 'run', work / 'restored.bin')
            native, copied = recovered['performance']['stages']
            self.assertEqual((native['name'], native['output_bytes']), ('codec_decode', 256))
            self.assertEqual((copied['name'], copied['copied_bytes']), ('copy_decoded_values', 256))
            self.assertEqual((work / 'restored.bin').read_bytes(), struct.pack('<32d', *(v for pair in values for v in pair)))

    def test_short_windows_use_the_same_budget_in_check_and_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / 'values.csv').write_text('a,b\n2,7\n3,5\n')
            config = work / 'options.json'
            doc = {'selection': '72', 'repetitions': 1,
                   'input': {'source': {'path': 'values.csv', 'format': 'csv', 'header': True, 'dtype': 'float64'}},
                   'params': {'work_bytes': 127}}
            config.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'work_bytes=127'):
                check(config, ROOT)
            doc['params']['work_bytes'] = 128
            config.write_text(json.dumps(doc))
            self.assertEqual(check(config, ROOT)['shape'], (2, 2))
            result = run(ROOT, config, work / 'run')
            self.assertTrue(result['quality']['bitwise_exact'])
            recover(ROOT, work / 'run', work / 'restored.bin')
            self.assertEqual((work / 'restored.bin').read_bytes(), struct.pack('<4d', 2, 7, 3, 5))
