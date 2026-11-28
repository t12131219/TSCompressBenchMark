import json
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from basebench.inputs.assessment import SourceInputReject
from basebench.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


class ElfTransportTests(unittest.TestCase):
    def test_native_fragments_and_independent_recovery(self):
        values = (0.0, -0.0, 1.0, -1.0, 0.25)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / 'values.csv'
            source.write_text('value\n' + ''.join(f'{x}\n' for x in values))
            config = work / 'config.json'
            document = {'repetitions': 1, 'input': {'source': {'path': source.name, 'format': 'csv',
                        'dtype': 'float64', 'header': True}}, 'params': {'operation': 'transport', 'block_values': 2}}
            for selection in (1, 2, 4):
                config.write_text(json.dumps({**document, 'selection': selection}))
                out = work / f'run-{selection}'
                self.assertEqual(check(config, ROOT)['first_output'], 'one-value slice')
                record = run(ROOT, config, out)
                self.assertTrue(record['recovery_exact'])
                layout = json.loads((out/'frame.json').read_text())
                native = (out/'frame.bin').read_bytes()
                lengths = layout['packet_lengths']
                self.assertEqual((len(lengths), sum(lengths)), (len(values), len(native)))
                self.assertEqual(record['native_payload_bytes'], len(native))
                start = 0
                for length in lengths:
                    self.assertGreater(length, 1)
                    self.assertEqual(native[start], 0)
                    start += length
            source.unlink()
            for selection in (1, 2, 4):
                raw = work / f'recovered-{selection}.bin'
                subprocess.run([ROOT/'bin/basebench', 'recover', '--run', work/f'run-{selection}', '--output', raw],
                               check=True, capture_output=True, cwd=work)
                self.assertEqual(raw.read_bytes(), struct.pack('<5d', *values))

    def test_check_and_run_select_only_native_operations(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'values.csv').write_text('value\n0.0\n-0.0\n')
            config = work/'config.json'
            base = {'selection': 1, 'input': {'source': {'path': 'values.csv', 'format': 'csv',
                    'dtype': 'float64', 'header': True}}}
            for change, error, message in (
                ({'profile': 'elf-transmit-v-f64'}, ValueError, r'params\.operation'),
                ({'selection': 3, 'params': {'operation': 'transport'}}, SourceInputReject, 'selection 1, 2 or 4'),
            ):
                config.write_text(json.dumps(base | change))
                with self.assertRaisesRegex(error, message):
                    check(config, ROOT)
                with self.assertRaisesRegex(error, message):
                    run(ROOT, config, work/'out')
