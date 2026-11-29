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
