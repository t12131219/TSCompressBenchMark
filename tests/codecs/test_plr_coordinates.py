import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from tscb.runner.execute import check, prepare, run

ROOT = Path(__file__).resolve().parents[2]


class PlrCoordinateTests(unittest.TestCase):
    @staticmethod
    def config(work, selection, rows, version='unique-v1'):
        source = work/'input.csv'
        source.write_text('value,x\n'+''.join(f'{y!r},{x!r}\n' for x,y in rows))
        path = work/'config.json'
        path.write_text(json.dumps({'selection':selection,'version':version,'params':{'gamma':.125},'repetitions':2,
            'input':{'source':{'path':source.name,'format':'csv','dtype':'float64','header':True},'coordinate_column':'x'}}))
        return path, source

    def test_both_algorithms_keep_fractional_coordinates(self):
        points = [(-0.,1.),(.125,1.25),(.625,2.25),(1.375,3.75),(12.,25.)]
        coordinates = struct.pack('<5d',*(x for x,_ in points))
        for selection in (63,64):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                config, source = self.config(work, selection, points)
                self.assertEqual(check(config,ROOT)['format'], 'PLRXY2')
                output = work/'run'
                record = run(ROOT,config,output)
                frame = (output/'frame.bin').read_bytes()
                self.assertEqual(frame[:8], b'PLRXY2\0\0')
                self.assertEqual(frame[-len(coordinates):], coordinates)
                stages = {s['name']:s for s in record['performance']['stages']}
                self.assertEqual(stages['split_plr_columns']['temporary_peak_bytes'], 160)
                self.assertEqual(stages['copy_float64_coordinates']['calls'], 2)
                self.assertEqual(stages['copy_float64_coordinates']['scope'], 'adapter')
                self.assertEqual(stages['copy_float64_coordinates']['copied_bytes'], len(coordinates))
                self.assertNotIn('prepare_float64_coordinates', stages)
                self.assertEqual(record['input_bytes'], 80)
                source.unlink()
                restored = work/'values.bin'
                result = json.loads(subprocess.check_output([ROOT/'bin/tscb','recover','--run',output,
                                                              '--output',restored], cwd=work))
                self.assertEqual(Path(result['coordinate_axis_output']).read_bytes(),coordinates)
                self.assertNotIn('time_axis_output',result)
                self.assert_recovery_stages(result, len(frame), 80, [('copy_float64_coordinates', 40)])
                for actual, (_, expected) in zip(struct.unpack('<5d', restored.read_bytes()),points):
                    self.assertAlmostEqual(actual, expected)

    def assert_recovery_stages(self, report, frame_bytes, codec_output_bytes, conversions):
        codec, *stages = report['performance']['stages']
        self.assertEqual((codec['name'], codec['scope']), ('codec_decode', 'native_codec'))
        self.assertEqual((codec['input_bytes'], codec['output_bytes'], codec['allocated_bytes']),
                         (frame_bytes, codec_output_bytes, codec_output_bytes))
        axis_bytes = report['rows'] * 8
        conversions = [*conversions, ('copy_decoded_values', axis_bytes)]
        self.assertEqual([s['name'] for s in stages], [name for name, _ in conversions])
        for stage, (name, allocated) in zip(stages, conversions, strict=True):
            scope = "framework_layout" if name == "restore_int64_coordinates" else "adapter"
            self.assertEqual((stage['scope'], stage['direction'], stage['measurement'], stage['calls']),
                             (scope, 'reverse', 'once_per_recovery', 1))
            self.assertEqual((stage['input_bytes'], stage['output_bytes'], stage['copied_bytes']),
                             (axis_bytes, axis_bytes, axis_bytes))
            self.assertEqual((stage['allocated_bytes'], stage['temporary_peak_bytes']), (allocated, allocated))
            self.assertFalse(stage['in_place'])
            self.assertGreater(stage['wall_ns'], 0)
            self.assertGreaterEqual(stage['cpu_ns'], 0)

    def test_recovery_reports_only_executed_coordinate_operations(self):
        cases = {
            'plr-63-timestamp': ['restore_int64_coordinates'],
            'plr-64-timestamp': ['restore_int64_coordinates'],
            'piecewise-coordinates': ['extract_float64_coordinates'],
            'piecewise-73-unique-v1-timestamp': ['extract_float64_coordinates', 'restore_int64_coordinates'],
            **{f'selection-{selection}': [] for selection in (63, 64, 73)},
        }
        for name, operations in cases.items():
            with self.subTest(example=name), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                config = ROOT / 'examples' / f'{name}.json'
                window = prepare(config)[1]
                run(ROOT, config, work / 'run')
                out = work / 'restored.bin'
                result = json.loads(subprocess.check_output([ROOT/'bin/tscb', 'recover', '--run',
                                                              work/'run', '--output', out], cwd=work))
                axis_bytes = window.shape[0] * 8
                codec_output = axis_bytes * (2 if name.startswith('plr-') else 1)
                conversions = [(op, axis_bytes * (2 if op == 'restore_int64_coordinates' else 1))
                               for op in operations]
                self.assert_recovery_stages(result, (work/'run/frame.bin').stat().st_size,
                                            codec_output, conversions)
                self.assertEqual(len(out.read_bytes()), axis_bytes)
                for field, expected in (('time_axis_output', window.time_axis),
                                        ('coordinate_axis_output', window.coordinate_axis)):
                    if expected is None:
                        self.assertNotIn(field, result)
                    else:
                        self.assertEqual(Path(result[field]).read_bytes(), expected)

    def test_duplicate_coordinates_and_unavailable_version_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg, _ = self.config(work,63,[(1.,0.),(1.,1.)])
            with self.assertRaisesRegex(ValueError,'strictly increasing'):
                check(cfg,ROOT)
            cfg, _ = self.config(work,64,[(1.,0.),(2.,1.)],version='tscb-v1')
            with self.assertRaisesRegex(ValueError,"does not provide version 'tscb-v1'"):
                check(cfg,ROOT)

    def test_stream_records_process_and_finish_without_changing_frames(self):
        points = [(0., 0.), (1., 0.), (2., 10.), (3., 10.), (4., -10.)]
        for selection in (63, 64):
            with self.subTest(selection=selection), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                config, _ = self.config(work, selection, points)
                run(ROOT, config, work/'batch')
                doc = json.loads(config.read_text())
                doc['params']['operation'] = 'stream'
                config.write_text(json.dumps(doc))
                self.assertEqual(check(config, ROOT)['operation'], 'stream')
                record = run(ROOT, config, work/'stream')
                self.assertEqual(record['codec_options']['segment_emission_rows'], [2, 4, 5])
                self.assertEqual((work/'batch/frame.bin').read_bytes(), (work/'stream/frame.bin').read_bytes())
                doc['input'].pop('coordinate_column')
                doc['input']['value_column'] = 'value'
                doc['version'] = 'tscb-v1'
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "does not provide version 'tscb-v1'"):
                    check(config, ROOT)

    def test_large_explicit_coordinates_are_preserved(self):
        points = [(i/1000 * 2.**60, float(i)) for i in range(12)]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            config, _ = self.config(work, 64, points)
            doc = json.loads(config.read_text())
            doc['params'] = {'gamma': 0.00005, 'operation': 'stream'}
            config.write_text(json.dumps(doc))
            record = run(ROOT, config, work/'stream')
            self.assertEqual(record['codec_options']['segment_emission_rows'], [12])
            frame = (work/'stream/frame.bin').read_bytes()
            self.assertEqual(frame[-96:], struct.pack('<12d', *(x for x, _ in points)))
