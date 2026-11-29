import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from basebench.suite.progress import Progress


ROOT = Path(__file__).resolve().parents[2]
REGISTRY = [{'id': '1', 'algorithm': 'ELF'}, {'id': '28', 'algorithm': 'FSE'}]


class Terminal(io.StringIO):
    def isatty(self):
        return True


class ProgressTests(unittest.TestCase):
    def test_later_algorithm_finishes_before_first(self):
        stream = io.StringIO()
        progress = Progress(REGISTRY, [('fse', '28'), ('elf', '1'), ('missing', '1')], 'auto', 'case', stream)
        progress.start()
        progress.set('fse', 'independent recovery')
        progress.set('fse', 'finished', 'passed')
        self.assertNotIn('#28', stream.getvalue())
        progress.set('missing', 'finished', 'failed')
        progress.set('elf', 'finished', 'passed')
        progress.finish()
        text = stream.getvalue()
        self.assertLess(text.index('[1/2] #1 ELF'), text.index('[2/2] #28 FSE'))
        self.assertIn('cases 2/2; passed=1 expected-rejection=0 failed=1', text)
        self.assertIn('fse: independent recovery → passed', text)
        self.assertIn('Algorithms ended 2/2; required cases passed 1/2', text)
        self.assertNotIn('\x1b', text)

    def test_terminal_auto_refresh_and_interruption(self):
        stream = Terminal()
        progress = Progress(REGISTRY, [('fse', '28'), ('elf', '1')], 'auto', 'algorithm', stream)
        progress.start()
        progress.set('fse', 'encode and decode')
        progress.finish(interrupted=True)
        render = stream.getvalue().split('\x1b[J')[-1]
        self.assertIn('Interrupted', render)
        self.assertIn('Algorithms ended 0/2', render)
        self.assertLess(render.index('#1 ELF: pending'), render.index('#28 FSE: encode and decode'))

    def test_public_parallel_suite_preserves_frames(self):
        if len(os.sched_getaffinity(0)) < 2:
            self.skipTest('two CPU slots required')
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            cfg = work / 'suite.json'
            cfg.write_text(json.dumps({'workers': 2, 'cpu_budget': 2, 'cases': [
                {'name': 'fse', 'config': str(ROOT / 'examples/fse-u16-symbols.json')},
                {'name': 'elf', 'config': str(ROOT / 'examples/elf-f32.json')},
                {'name': 'wrong-backend', 'config': str(ROOT / 'examples/elf-f32.json'),
                 'execution': {'backend': 'unsupported'}}]}))
            results = []
            for mode in ('log', 'off'):
                out = work / mode
                process = subprocess.run([ROOT / 'bin/basebench', 'suite', '--config', cfg,
                                          '--output', out, '--verify-delivery', '--progress', mode,
                                          '--progress-detail', 'case'], capture_output=True, text=True)
                self.assertEqual(process.returncode, 1, process.stderr)
                result = json.loads(process.stdout)
                self.assertEqual(result['peak_external_tasks'], 2)
                self.assertEqual([case['status'] for case in result['cases']], ['passed', 'passed', 'failed'])
                results.append(result['cases'])
                if mode == 'log':
                    self.assertLess(process.stderr.index('[1/2] #1'), process.stderr.index('[2/2] #28'))
                    self.assertIn('input check → queued → encode and decode → independent recovery → generate report → passed', process.stderr)
                    self.assertNotIn('\x1b', process.stderr)
                else:
                    self.assertEqual(process.stderr, '')
            self.assertEqual(*results)
            for case in ('fse', 'elf'):
                for file in ('frame.bin', 'frame.json', 'restored.bin'):
                    self.assertEqual((work / 'log' / case / file).read_bytes(),
                                     (work / 'off' / case / file).read_bytes())
                self.assertTrue((work / 'log' / case / 'report.csv').is_file())
