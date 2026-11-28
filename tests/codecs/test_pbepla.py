import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / 'examples/pbepla-explicit-grid.json'


class PbeplaTests(unittest.TestCase):
    def test_percent_bounds_use_declared_range_and_are_measured_separately(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = json.loads(EXAMPLE.read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            for mode in ('batch', 'stream'):
                relative = {"mode": mode, "percent": [2.5, 0.25], "source_range": [-256, 256]}
                absolute = {"mode": mode, "epsilons": [12.8, 1.28], "source_range": [-256, 256]}
                for name, params in (('relative', relative), ('absolute', absolute)):
                    cfg.write_text(json.dumps({**doc, 'params': params}))
                    output = work / f'{mode}-{name}'
                    result = run(ROOT, cfg, output)
                    stages = {stage['name']: stage for stage in result['performance']['stages']}
                    self.assertEqual(result['codec_options']['epsilons'], absolute['epsilons'])
                    if name == 'relative':
                        self.assertEqual(stages['epsilon_prepare']['input_bytes'], 32)
                        self.assertEqual(stages['epsilon_prepare']['output_bytes'], 16)
                    else:
                        self.assertNotIn('epsilon_prepare', stages)
                self.assertEqual((work / f'{mode}-relative/frame.bin').read_bytes(),
                                 (work / f'{mode}-absolute/frame.bin').read_bytes())
            cfg.write_text(json.dumps({**doc, 'params': {**relative, 'epsilons': [1.0]}}))
            with self.assertRaisesRegex(ValueError, 'either epsilons or percent'):
                check(cfg, ROOT)
            cfg.write_text(json.dumps({**doc, 'params': {'symmetric_band': 1}}))
            self.assertEqual(check(cfg, ROOT)['percent'], [5.0])

    def test_recover_can_select_layers_again_from_saved_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = json.loads(EXAMPLE.read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            for mode in ('batch', 'stream'):
                cfg.write_text(json.dumps({**doc, 'params': {**doc['params'], 'mode': mode, 'stored_layers': 2}}))
                dest = work / mode
                run(ROOT, cfg, dest)
                cfg.unlink()
                frame = (dest/'frame.bin').read_bytes()
                metadata = (dest/'frame.json').read_bytes()
                default, first, bound = (work / name for name in ('default', 'first', 'by-bound'))
                recover(ROOT, dest, default)
                self.assertEqual(recover(ROOT, dest, first, layers=1)['layers_used'], 1)
                chosen = recover(ROOT, dest, bound, target_epsilon=5.0)
                self.assertEqual((chosen['layers_used'], chosen['bound_met']), (1, True))
                self.assertEqual(first.read_bytes(), bound.read_bytes())
                self.assertNotEqual(first.read_bytes(), default.read_bytes())
                tight = recover(ROOT, dest, bound, target_epsilon=0.1)
                self.assertEqual((tight['layers_used'], tight['bound_met']), (2, False))
                self.assertEqual(bound.read_bytes(), default.read_bytes())
                with self.assertRaisesRegex(RuntimeError, 'stored layers'):
                    recover(ROOT, dest, work/'unwritten', layers=3)
                self.assertFalse((work/'unwritten').exists())
                self.assertEqual((dest/'frame.bin').read_bytes(), frame)
                self.assertEqual((dest/'frame.json').read_bytes(), metadata)

    def test_inspect_and_extract_saved_native_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            out = work / 'run'
            run(ROOT, EXAMPLE, out)
            frame = out / 'frame.bin'
            original = frame.read_bytes()
            prefix = work / 'prefix.pbep'
            app = ROOT / 'bin/basebench'

            def command(*args):
                return json.loads(subprocess.check_output([app, *args]))

            header = command('inspect', '--frame', frame)
            info = command('inspect', '--frame', frame, '--segments')
            layers = info.pop('layer_segments')
            self.assertEqual(info, header)
            self.assertEqual(info['header_bytes'] + info['payload_bytes'], len(original))
            self.assertGreater(info['layer_present'], 1)
            self.assertEqual(len(layers), info['layer_present'])
            for segments in layers:
                self.assertEqual(segments[0][0], 0)
                self.assertEqual(segments[-1][1], info['value_count'] - 1)
            result = command('prefix', '--frame', frame, '--layers', '1', '--output', prefix)
            self.assertEqual(result['frame_bytes'], prefix.stat().st_size)
            self.assertEqual(frame.read_bytes(), original)
            short = command('inspect', '--frame', prefix, '--segments')
            self.assertEqual(short['layer_present'], 1)
            self.assertEqual(short['error_bounds'], info['error_bounds'])
            self.assertEqual(short['payload_bits'], info['payload_bits'][:1])
            self.assertEqual(short['layer_segments'], layers[:1])
            unwritten = work / 'unwritten.pbep'
            failed = subprocess.run([app, 'prefix', '--frame', prefix, '--layers', '2',
                                     '--output', unwritten], capture_output=True, text=True)
            self.assertEqual(failed.returncode, 1)
            self.assertIn('stored layers', failed.stderr)
            self.assertFalse(unwritten.exists())

    def test_native_grid_and_partial_layer_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = json.loads(EXAMPLE.read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            cfg.write_text(json.dumps(doc))
            self.assertEqual(check(cfg, ROOT)['layers'], 2)
            rec = run(ROOT, cfg, work/'run')
            frame = (work/'run/frame.bin').read_bytes()
            self.assertEqual(frame[:4], b'PBEP')
            self.assertEqual(frame[6:8], bytes([3, 3]))
            self.assertEqual(struct.unpack_from('<Idd', frame, 16), (32, -264.0, 256.0))
            self.assertEqual(list(frame[60:63]), [10, 12, 14])
            stats = rec['codec_options']['pbepla_layers']
            self.assertEqual([x['resolution'] for x in stats], [10, 12, 14])
            self.assertEqual([x['payload_bits'] for x in stats], list(struct.unpack_from('<3Q', frame, 63)))
            self.assertLessEqual(rec['quality']['max_abs_error'], stats[1]['epsilon'])
            cfg.unlink()
            recover(ROOT, work/'run', work/'restored.bin')
            self.assertEqual((work/'restored.bin').stat().st_size, 513*8)

    def test_prefix_and_target_epsilon(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = json.loads((ROOT/'examples/pbepla-prefix-approximate.json').read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            for target, layers, met in [(5.0, 1, True), (1.5, 2, True), (0.1, 2, False)]:
                with self.subTest(target=target):
                    doc['params']['target_epsilon'] = target
                    cfg.write_text(json.dumps(doc))
                    dest = work / str(target)
                    rec = run(ROOT, cfg, dest)
                    frame = (dest/'frame.bin').read_bytes()
                    self.assertEqual(frame[6:8], bytes([3, 2]))
                    stages = {s['name']: s for s in rec['performance']['stages']}
                    full = rec['codec_options']['full_frame_bytes']
                    self.assertEqual(stages['codec_encode']['output_bytes'], full)
                    self.assertEqual(stages['pbepla_frame_prefix']['input_bytes'], full)
                    self.assertEqual(stages['pbepla_frame_prefix']['output_bytes'], len(frame))
                    self.assertEqual(rec['payload_bytes'], len(frame))
                    self.assertLess(len(frame), full)
                    self.assertEqual(stages['codec_decode']['input_bytes'], len(frame))
                    self.assertEqual(rec['codec_options']['layers_used'], layers)
                    self.assertIs(rec['codec_options']['bound_met'], met)
                    cfg.unlink()
                    recovered = recover(ROOT, dest, work/'out.bin')
                    self.assertEqual(recovered['layers_used'], layers)
                    self.assertIs(recovered['bound_met'], met)
            doc['params']['layers'] = 2
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'either layers or target_epsilon'):
                check(cfg, ROOT)

    def test_public_grid_constraints(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / 'config.json'
            doc = json.loads(EXAMPLE.read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            params = doc['params']
            for key, value, message in [('max_delay', 0, 'max_delay'), ('max_delay', 65537, 'max_delay'),
                                        ('resolutions', [10, 12], 'resolutions'), ('resolutions', [10, 12, 31], 'resolutions'),
                                        ('source_range', [-1, 1], 'leave the declared'),
                                        ('symmetric_band', 1, 'exactly one')]:
                with self.subTest(key=key, value=value):
                    cfg.write_text(json.dumps({**doc, 'params': {**params, key: value}}))
                    with self.assertRaisesRegex(ValueError, message):
                        check(cfg, ROOT)

    def test_replay_stream_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = json.loads((ROOT/'examples/pbepla-stream.json').read_text())
            fixture = doc['input']['fixture']
            fixture['manifest'] = str((EXAMPLE.parent / fixture['manifest']).resolve())
            for index, decode in enumerate(({'layers': 1}, {'target_epsilon': 1.5}, {'target_epsilon': 0.1})):
                with self.subTest(decode=decode):
                    dest = work / str(index)
                    dest.mkdir()
                    params = {key: value for key, value in doc['params'].items() if key != 'target_epsilon'}
                    for mode in ('batch', 'stream'):
                        cfg.write_text(json.dumps({**doc, 'params': {**params, **decode, 'mode': mode}}))
                        self.assertEqual(check(cfg, ROOT)['mode'], mode)
                        rec = run(ROOT, cfg, dest/mode)
                        cfg.unlink()
                        recovered = recover(ROOT, dest/mode, dest/f'{mode}.bin')
                        if 'target_epsilon' in decode:
                            self.assertEqual(recovered['layers_used'], 2)
                            self.assertIs(recovered['bound_met'], decode['target_epsilon'] == 1.5)
                    self.assertEqual(rec['codec_options']['replay'],
                                     {'source_passes': 3, 'numerical_retries': 0, 'buffer_slots': 102})
                    self.assertEqual((dest/'batch/frame.bin').read_bytes(), (dest/'stream/frame.bin').read_bytes())
                    self.assertEqual((dest/'batch.bin').read_bytes(), (dest/'stream.bin').read_bytes())
