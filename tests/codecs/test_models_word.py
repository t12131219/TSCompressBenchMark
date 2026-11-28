import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

from basebench.runner import apca, apca_payload
from basebench.runner.execute import check, prepare, recover, run
from basebench.runner.word import Codec

ROOT = Path(__file__).resolve().parents[2]


class ModelsAndWordTests(unittest.TestCase):
    def test_native_examples_and_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            for selection in (*range(63, 80), 85):
                with self.subTest(selection=selection):
                    example = ROOT / 'examples' / f'selection-{selection}.json'
                    original = prepare(example)[1].column(0)
                    self.assertEqual(check(example, ROOT)['shape'], (32, 1))
                    output = Path(temp) / str(selection)
                    result = run(ROOT, example, output)
                    recover(ROOT, output, output / 'restored.bin')
                    restored = (output / 'restored.bin').read_bytes()
                    frame = (output / 'frame.bin').read_bytes()
                    self.assertEqual(len(restored), len(original))
                    self.assertEqual(len(frame), result['payload_bytes'])
                    self.assertGreater(result['encode_ns_median'], 0)
                    self.assertGreater(result['decode_ns_median'], 0)
                    if selection in (79, 85):
                        self.assertEqual(restored, original)
                    else:
                        self.assertTrue(math.isfinite(result['quality']['max_abs_error']))
                    if selection in (63, 64):
                        stages = {stage['name']: stage for stage in result['performance']['stages']}
                        self.assertEqual(stages['model_storage']['scope'], 'adapter')
                        self.assertEqual(stages['gamma_prepare']['output_bytes'], 8)
                    if selection == 79:
                        self.assertEqual(len(frame) - result['native_payload_bytes'], 5 * 4)
                    if selection == 85:
                        self.assertEqual(Codec(ROOT, '85').range(frame, 32, 3, 7), original[24:80])

    def test_apca_uses_final_model_and_clips_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            data = root / 'column.csv'
            data.write_text('value\n2000000\n3000000\n')
            cfg = root / 'apca.json'
            cfg.write_text(json.dumps({'selection': 65, 'repetitions': 1,
                'params': {'window': 2, 'seed': 0},
                'input': {'source': {'path': str(data), 'format': 'csv', 'header': True,
                                     'dtype': 'float64', 'columns': ['value']}}}))
            saved = root / 'run'
            record = run(ROOT, cfg, saved)
            frame = (saved / 'frame.bin').read_bytes()
            self.assertEqual(record['native_payload_bytes'], len(frame))
            self.assertEqual(apca_payload.decode(frame, 2, 2), ([2e6, 1e6], (10., 10.), 10., True))
            self.assertFalse(record['recovery_exact'])
            recover(ROOT, saved, root / 'restored.bin')
            self.assertEqual((root / 'restored.bin').read_bytes(), struct.pack('<2d', 1e6, 1e6))

    def test_apca_prediction_reduction_across_blocks(self):
        expected = {31: ('0x1.a02ef016a1ef9p+0', '0x1.d3ef6f502883ep-1'),
                    32: ('0x1.a79a3117fa2b2p-2', '0x1.ad822b2f94481p+0'),
                    33: ('0x1.49fe4ef79a5e2p+0', '0x1.87e44894b375ep-2'),
                    65: ('0x1.a3be6fb4bbb40p-1', '0x1.916108fa3891ep+0')}
        codec = apca.Codec(ROOT)
        for width, residuals in expected.items():
            with self.subTest(window=width):
                rows = width + 2
                values = struct.pack(f'<{rows}d', *[((i * 83) % 199 - 99) / 128 for i in range(rows)])
                info = apca.options({'window': width, 'seed': 145})
                frame = codec.encode(values, rows, info).data
                deltas, _, _, _ = apca_payload.decode(frame, rows, width)
                self.assertEqual(tuple(x.hex() for x in deltas[-2:]), residuals)

    def test_apca_seeded_model_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            example = ROOT / 'examples/apca-seeded-f64.json'
            doc = json.loads(example.read_text())
            doc['input']['fixture']['manifest'] = str(ROOT / 'datasets/codec-input-fixtures-v2/manifest.json')
            doc['params']['window'] = 625
            doc['repetitions'] = 2
            config = work / 'apca.json'
            config.write_text(json.dumps(doc))
            record = run(ROOT, config, work / 'run')
            stage, = [s for s in record['performance']['stages'] if s['name'] == 'apca_initialize_weights']
            self.assertEqual((stage['calls'], stage['input_bytes'], stage['output_bytes'], stage['temporary_peak_bytes']),
                             (2, 4, 5000, 7496))
            self.assertEqual(record['codec_options']['seed'], 12345)
            frame = (work / 'run/frame.bin').read_bytes()
            _, weights, bias, scalar = apca_payload.decode(frame, 513, 625)
            self.assertEqual([weights[i].hex() for i in (0, 311, 312, 623, 624)],
                             ['0x1.dbf6a3f8f84b7p-1', '0x1.5d4657ebcf953p-1', '0x1.d7c0b0345de90p-1',
                              '0x1.98f43baec716fp-1', '0x1.16da93f15e345p-1'])
            self.assertEqual((bias, scalar), (0., False))
            original = prepare(config)[1].column(0)
            config.unlink()
            recover(ROOT, work / 'run', work / 'restored')
            self.assertEqual(list(struct.iter_unpack('<d', (work / 'restored').read_bytes())),
                             list(struct.iter_unpack('<d', original)))
            doc['params'] = {'window': 5}
            config.write_text(json.dumps(doc))
            self.assertIsNone(check(config)['seed'])
            record = run(ROOT, config, work / 'random')
            self.assertIn(record['codec_options']['seed'], range(2**32))
            self.assertEqual(record['codec_options']['seed'],
                             json.loads((work / 'random/frame.json').read_text())['seed'])
            for params, pattern in (({'seed': -1}, 'seed must be an integer'),
                                    ({'seed': 2**32}, 'seed must be an integer'),
                                    ({'initial_weights': [0.25]*3}, 'unsupported APCA parameter'),
                                    ({'zlib_level': 1}, 'unsupported APCA parameter')):
                doc['params'] = params
                config.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, pattern):
                    check(config)

    def test_titchy_stream_and_independent_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            source = work / 'samples.txt'
            values = [(i * 1879) % 8192 for i in range(513)]
            source.write_text('\n'.join(map(str, values)))
            doc = {'selection': 85, 'repetitions': 2, 'params': {'operation': 'stream', 'bits_per_sample': 13,
                   'samples_per_chunk': 3, 'chunks_per_split': 5, 'chunks_per_packet': 2},
                   'input': {'source': {'path': source.name, 'format': 'txt', 'header': False, 'dtype': 'uint64'}}}
            cfg = work / 'experiment.json'
            cfg.write_text(json.dumps(doc))
            self.assertEqual(check(cfg, ROOT)['format'], 'TSTR')
            rec = run(ROOT, cfg, work / 'run')
            sample = rec['performance']['stream']['samples'][0]
            self.assertEqual(sample['first_output_after_values'], 6)
            self.assertGreater(sample['packets'], 1)
            self.assertEqual(rec['payload_bytes'], rec['native_payload_bytes'] + 21 + 6 * sample['packets'])
            self.assertEqual((work / 'run/frame.bin').read_bytes()[:5], b'TSTR\x01')
            recover(ROOT, work / 'run', work / 'restored.bin')
            self.assertEqual((work / 'restored.bin').read_bytes(), struct.pack('<513Q', *values))
            doc['params']['bits_per_sample'] = 12
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'exceeds bits_per_sample'):
                check(cfg, ROOT)

    def test_titchy_stream_packet_target_defaults_and_split_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            values = list(range(13))
            source = work / 'samples.csv'
            source.write_text('value\n' + '\n'.join(map(str, values)) + '\n')
            cfg = work / 'experiment.json'
            params = {'operation': 'stream', 'bits_per_sample': 8,
                      'samples_per_chunk': 2, 'chunks_per_split': 3}
            doc = {'selection': 85, 'repetitions': 1, 'params': params,
                   'input': {'source': {'path': source.name, 'format': 'csv',
                                        'header': True, 'dtype': 'uint64'}}}
            frames = {}
            for name, target, packets in (('default', None, 7), ('one', 1, 7),
                                          ('split', 3, 3), ('large', 65536, 3)):
                with self.subTest(target=target):
                    if target is not None:
                        params['chunks_per_packet'] = target
                    cfg.write_text(json.dumps(doc))
                    self.assertEqual(check(cfg, ROOT)['chunks_per_packet'], target or 1)
                    output = work / name
                    result = run(ROOT, cfg, output)
                    self.assertEqual(result['performance']['stream']['samples'][0]['packets'], packets)
                    frames[name] = (output / 'frame.bin').read_bytes()
                    restored = output / 'restored.bin'
                    recover(ROOT, output, restored)
                    self.assertEqual(restored.read_bytes(), struct.pack('<13Q', *values))
            self.assertEqual(frames['default'], frames['one'])
            self.assertEqual(frames['split'], frames['large'])

    def test_titchy_collects_packets_for_indexed_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            for name in ("titchy-collect-u64", "titchy-raw-bytes"):
                with self.subTest(input=name):
                    example = ROOT / "examples" / f"{name}.json"
                    doc = json.loads(example.read_text())
                    entry = doc["input"]
                    if "fixture" in entry:
                        entry["fixture"]["manifest"] = str((example.parent / entry["fixture"]["manifest"]).resolve())
                    else:
                        entry["source"]["path"] = str((example.parent / entry["source"]["path"]).resolve())
                    doc["repetitions"] = 1
                    doc["params"].update(operation="collect", chunks_per_packet=3)
                    cfg = work / "config.json"
                    cfg.write_text(json.dumps(doc))
                    self.assertEqual(check(cfg, ROOT)["format"], "TCHY")
                    values = prepare(cfg)[1].values
                    case = work / name
                    result = run(ROOT, cfg, case)
                    frame = (case / "frame.bin").read_bytes()
                    self.assertEqual(frame[:5], b"TCHY\x02")
                    self.assertEqual(result["native_payload_bytes"], len(frame))
                    measurements = result["performance"]["stream"]["samples"][0]
                    self.assertGreater(measurements["packets"], 1)
                    self.assertGreater(measurements["first_packet_after_values"], 0)
                    stage = next(s for s in result["performance"]["stages"] if s["name"] == "titchy_collect_packets")
                    self.assertEqual(stage["scope"], "framing")
                    self.assertEqual(stage["input_bytes"], measurements["packet_payload_bytes"])
                    encoded = next(s for s in result["performance"]["stages"] if s["name"] == "codec_encode")
                    self.assertEqual(encoded["output_bytes"], stage["input_bytes"])
                    self.assertEqual(encoded["wall_ns"], result["encode_ns_median"])
                    self.assertEqual(stage["output_bytes"], len(frame))
                    self.assertGreater(stage["allocated_bytes"], len(frame))
                    self.assertGreater(stage["wall_ns"], 0)
                    self.assertIn("native_queries", result["performance"])
                    cfg.unlink()
                    out = work / (name + ".bin")
                    recover(ROOT, case, out)
                    self.assertEqual(out.read_bytes(), values)
