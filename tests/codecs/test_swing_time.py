import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


class SwingTimeTests(unittest.TestCase):
    @staticmethod
    def config(directory, dtype, ticks=(1000, 1002, 1009, 1020)):
        source = directory/'values.csv'
        source.write_text('tick,value\n' + ''.join(f'{tick},{value}\n'
                          for tick, value in zip(ticks, (0, 4, 18, 40), strict=True)))
        cfg = directory/'config.json'
        cfg.write_text(json.dumps({'selection': 62, 'params': {'epsilon': 0}, 'repetitions': 2,
            'input': {'source': {'path': source.name, 'format': 'csv', 'header': True, 'dtype': dtype,
                                 'columns': ['value'], 'time': {'column': 'tick', 'unit': 'unix_ms'}}}}))
        return cfg, source

    def test_irregular_axis_and_conversion_accounting(self):
        for dtype, fmt in (('float32', 'f'), ('float64', 'd')):
            with self.subTest(dtype=dtype), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                cfg, source = self.config(work, dtype)
                dest = work/'run'
                record = run(ROOT, cfg, dest)
                payload = (dest/'frame.bin').read_bytes()
                self.assertEqual(payload[:5], b'SWT1\x04')
                self.assertEqual(payload[37:], struct.pack('<Bdd', 4, 2, -2000))
                self.assertEqual(record['native_input_bytes'], 48)
                self.assertTrue(record['quality']['bitwise_exact'])
                stages = {s['name']: s for s in record['performance']['stages']}
                self.assertEqual(stages['codec_encode']['input_bytes'], 48)
                self.assertEqual(stages['codec_decode']['output_bytes'], 16)
                for name, before, after in (('swing_float32_input', 32, 16), ('swing_float64_result', 16, 32)):
                    if dtype == 'float64':
                        stage = stages[name]
                        self.assertEqual(stage['scope'], 'adapter')
                        self.assertEqual((stage['calls'], stage['input_bytes'], stage['output_bytes'],
                                          stage['temporary_peak_bytes']), (2, before, after, after))
                        self.assertGreater(stage['wall_ns'], 0)
                        self.assertGreater(stage['cpu_ns'], 0)
                    else:
                        self.assertNotIn(name, stages)
                source.unlink()
                restored = work/'restored.bin'
                result = json.loads(subprocess.check_output([ROOT/'bin/basebench', 'recover',
                                    '--run', dest, '--output', restored], cwd=work))
                self.assertEqual(result['dtype'], dtype)
                self.assertEqual(restored.read_bytes(), struct.pack('<4'+fmt, 0, 4, 18, 40))
                self.assertEqual(Path(result['time_axis_output']).read_bytes(), struct.pack('<4q', 1000, 1002, 1009, 1020))

    def test_axis_must_increase(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, _ = self.config(Path(tmp), 'float64', (1000, 1002, 1002, 1020))
            with self.assertRaisesRegex(ValueError, 'strictly increasing'):
                check(cfg, ROOT)

    def test_large_tolerance_is_applied_to_measured_points(self):
        from basebench.runner.timed_models import Codec, options
        anchor = 1.5 * 2. ** 127
        epsilon = 2. ** 127
        ticks = struct.pack('<2q', 0, 1)
        codec = Codec(ROOT, '62')
        values = struct.pack('<2f', anchor, 0.)
        settings = options('62', values, 2, 'float32', ticks, {'epsilon': epsilon})
        frame = codec.encode(values, 2, 'float32', ticks, settings).data
        result, restored_axis = codec.decode(frame, 2, 'float32')
        self.assertEqual((result.data, restored_axis), (values, ticks))
        with self.assertRaisesRegex(RuntimeError, 'Swing encode'):
            codec.encode(struct.pack('<2f', 0., anchor), 2, 'float32', ticks, settings)
