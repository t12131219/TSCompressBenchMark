import ctypes as C
import gzip
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zlib

from basebench.runner import native
from basebench.runner.execute import check, run, recover
from basebench.runner.lzbench_extended import Codec, options
from basebench.runner.series import train

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT/'datasets/codec-input-fixtures-v2/float64-1var-clean-05mb.csv'


class NativeByteOptionsTests(unittest.TestCase):
    def test_output_copies_are_measured_outside_codec_calls(self):
        raw = DATA.read_bytes()[:131089]
        for selection, params in (('34', {'variant': 'gzip', 'block_bytes': 65536}),
                                  ('40', {'operation': 'stream'})):
            with self.subTest(selection=selection):
                settings = options(selection, params, len(raw))
                codec = Codec(ROOT, selection)
                read = C.string_at

                def process(delay):
                    clock = 0

                    def tick():
                        nonlocal clock
                        clock += 10
                        return clock

                    def copy(pointer, size):
                        nonlocal clock
                        clock += delay
                        return read(pointer, size)

                    with patch.object(native.time, 'perf_counter_ns', tick), \
                         patch.object(native.time, 'thread_time_ns', tick), \
                         patch.object(C, 'string_at', copy):
                        forward, reverse = [], []
                        frame, lengths, enc, _, _ = codec.apply(raw, settings, b'', True, stages=forward)
                        restored, _, dec, _, _ = codec.apply(frame, settings, b'', False, lengths, len(raw),
                                                              stages=reverse)
                    return (frame, restored, enc, dec, forward, reverse)

                zero, delayed = process(0), process(2000)
                self.assertEqual(zero[:4], delayed[:4])
                self.assertEqual(delayed[1], raw)
                for i, size in ((4, len(delayed[0])), (5, len(raw))):
                    first, second = [next(s for s in result[i] if s.name == 'byte_extended_copy_output')
                                     for result in (zero, delayed)]
                    self.assertEqual(second.copied, size)
                    self.assertEqual(second.timing.wall_ns - first.timing.wall_ns, 2000 * second.calls)
                    self.assertEqual(second.timing.cpu_ns - first.timing.cpu_ns, 2000 * second.calls)
                self.assertEqual({s.name for s in delayed[5]},
                                 {'byte_extended_copy_output', 'byte_extended_join'} |
                                 ({'byte_stream_output_buffer'} if selection == '40' else set()))

    def test_native_parameterized_blocks_and_streams(self):
        raw = DATA.read_bytes()[:64001]
        cases = [('32', {'window': 20, 'mode': 1, 'lgblock': 16, 'dictionary_prefix_bytes': 4096, 'operation': 'stream'}),
                 ('33', {'work_factor': 25, 'small': 1}), ('34', {'level': 0, 'block_bytes': 16000}),
                 ('35', {'variant': 'hc', 'level': 8}), ('35', {'variant': 'fast', 'acceleration': 4}),
                 ('35', {'variant': 'frame', 'operation': 'stream', 'block_mode': 1}),
                 ('36', {'block_bytes': 16384}), ('37', {'variant': 'fast'}), ('38', {'block_bytes': 32768}),
                 ('39', {'operation': 'stream', 'level': 3, 'threads': 2, 'dict_size': 1 << 20,
                         'filter0': 3, 'filter0_distance': 1, 'check': 1}),
                 ('40', {'operation': 'stream', 'workers': 1, 'strategy': 2, 'level': -1})]
        for selection, params in cases:
            with self.subTest(selection=selection, params=params):
                settings = options(selection, params, len(raw))
                codec = Codec(ROOT, selection)
                dictionary = raw[:settings['dictionary_prefix_bytes']]
                codec.validate(settings, dictionary)
                frame, lengths, *_ = codec.apply(raw, settings, dictionary, True)
                decoded, *_ = codec.apply(frame, settings, dictionary, False, lengths, len(raw))
                self.assertEqual(decoded, raw)

    def test_trained_dictionary_is_part_of_the_saved_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cfg = tmp/'config.json'
            doc = {'selection': 40, 'input': {'source': {'format': 'bytes', 'path': str(DATA)},
                    'max_rows': 196608}, 'params': {'operation': 'stream'},
                   'training': {'capacity': 2048, 'sample_bytes': 256}, 'repetitions': 1}
            cfg.write_text(json.dumps(doc))
            model = train(ROOT, cfg, tmp/'training')
            doc['input']['skip_rows'] = 196608
            cfg.write_text(json.dumps(doc))
            rec = run(ROOT, cfg, tmp/'run', model=Path(model['model']))
            Path(model['model']).unlink()
            recover(ROOT, tmp/'run', tmp/'restored.bin')
            self.assertEqual((tmp/'restored.bin').read_bytes(), DATA.read_bytes()[196608:393216])
            self.assertEqual(rec['dictionary_bytes'], model['model_bytes'])
            self.assertEqual(rec['payload_bytes'], rec['native_payload_bytes'] + rec['dictionary_bytes'])
            self.assertIn('dictionary_load', [s['name'] for s in rec['performance']['stages']])

    def test_lz4_frame_dictionary_delivery_and_measurements(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            raw = DATA.read_bytes()[137:137 + 198721]
            for mode in (0, 1):
                with self.subTest(block_mode=mode):
                    work = tmp / str(mode)
                    work.mkdir()
                    cfg = work / 'config.json'
                    dictionary = raw[:16384]
                    params = {'operation': 'stream', 'variant': 'frame', 'block_mode': mode}
                    if mode:
                        params['dictionary_prefix_bytes'] = len(dictionary)
                    else:
                        params['model'] = 'dictionary.bin'
                        (work / 'dictionary.bin').write_bytes(dictionary)
                    cfg.write_text(json.dumps({'selection': 35,
                        'input': {'source': {'format': 'bytes', 'path': str(DATA)},
                                  'skip_rows': 137, 'max_rows': len(raw)},
                        'params': params, 'repetitions': 2}))
                    check(cfg, ROOT)
                    rec = run(ROOT, cfg, work / 'run')
                    if not mode:
                        (work / 'dictionary.bin').unlink()
                    cfg.unlink()
                    recover(ROOT, work / 'run', work / 'restored.bin')
                    self.assertEqual((work / 'restored.bin').read_bytes(), raw)
                    frame = (work / 'run/frame.bin').read_bytes()
                    self.assertEqual(frame[:len(dictionary)], dictionary)
                    self.assertEqual(frame[len(dictionary):][:4], bytes.fromhex('04224d18'))
                    self.assertEqual(rec['native_payload_bytes'] + len(dictionary), len(frame))
                    stages = {(x['name'], x['direction']): x for x in rec['performance']['stages']}
                    load = stages['dictionary_extract' if mode else 'dictionary_load', 'forward']
                    self.assertEqual(load['calls'], 1)
                    for name, direction in (('dictionary_frame_pack', 'forward'),
                                            ('dictionary_frame_unpack', 'reverse')):
                        self.assertEqual(stages[name, direction]['allocated_bytes'], len(frame))
                        self.assertEqual(stages[name, direction]['calls'], 2)
                    forward = stages['native_context_initialize', 'forward']
                    reverse = stages['native_context_initialize', 'reverse']
                    self.assertEqual(forward['copied_bytes'], 2 * len(dictionary))
                    self.assertGreater(forward['allocated_bytes'], 2 * len(dictionary))
                    self.assertEqual(reverse['allocated_bytes'], len(dictionary))

    def test_libdeflate_native_members(self):
        raw = DATA.read_bytes()[137:137+65537]
        for variant, decoder in (('zlib', zlib.decompress), ('gzip', gzip.decompress)):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                source = work / 'input.bin'
                source.write_bytes(raw)
                cfg = work / 'config.json'
                cfg.write_text(json.dumps({'selection': 34, 'repetitions': 1,
                                           'input': {'source': {'format': 'bytes', 'path': str(source)}},
                                           'params': {'variant': variant, 'block_bytes': 32768}}))
                dest = work / 'run'
                rec = run(ROOT, cfg, dest)
                self.assertEqual(rec['codec_options']['variant'], variant)
                wire = (dest / 'frame.bin').read_bytes()
                chunks = json.loads((dest / 'frame.json').read_text())['chunk_sizes']
                self.assertEqual(len(chunks), 3)
                offset = 0
                for start, count in zip(range(0, len(raw), 32768), chunks, strict=True):
                    self.assertEqual(decoder(wire[offset:offset+count]), raw[start:start+32768])
                    offset += count
                self.assertEqual(offset, len(wire))
                if variant == 'gzip':
                    self.assertEqual(gzip.decompress(wire), raw)
                source.unlink()
                recover(ROOT, dest, work / 'restored.bin')
                self.assertEqual((work / 'restored.bin').read_bytes(), raw)

    def test_snappy_explicit_levels(self):
        count = 98305
        raw = DATA.read_bytes()[137:137+count]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / 'input.bin'
            source.write_bytes(raw)
            cfg = work / 'config.json'
            doc = {'selection': 38, 'repetitions': 1,
                   'input': {'source': {'format': 'bytes', 'path': str(source)}}}
            frames = {}
            for level in (0, 1, 2):
                doc['params'] = {'level': level}
                cfg.write_text(json.dumps(doc))
                dest = work / str(level)
                rec = run(ROOT, cfg, dest)
                frames[level] = (dest / 'frame.bin').read_bytes()
                if level:
                    self.assertEqual(rec['codec_options']['level'], level)
            self.assertEqual(frames[0], frames[1])
            self.assertNotEqual(frames[1], frames[2])
            doc['params']['level'] = 3
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'Snappy block level'):
                check(cfg, ROOT)
            source.unlink()
            for level in (1, 2):
                restored = work / f'restored-{level}.bin'
                recover(ROOT, work / str(level), restored)
                self.assertEqual(restored.read_bytes(), raw)

    def test_lz4_frame_content_size_matches_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            doc = {'selection': 35, 'repetitions': 1, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 129},
                'params': {'operation': 'stream', 'variant': 'frame', 'content_size': 130}}
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'content_size.*match the input window'):
                check(cfg, ROOT)
            with self.assertRaisesRegex(ValueError, 'content_size.*match the input window'):
                run(ROOT, cfg, work/'run')
            self.assertFalse((work/'run').exists())
            doc['params']['content_size'] = 129
            cfg.write_text(json.dumps(doc))
            self.assertEqual(run(ROOT, cfg, work/'run')['status'], 'passed')

    def test_lz4_block_dictionary(self):
        raw = DATA.read_bytes()[:8192]
        values = raw * 2 + raw[:513]
        for variant in ('fast', 'hc'):
            for origin in ('prefix', 'model'):
                with self.subTest(variant=variant, origin=origin), tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp)
                    model = work / 'dictionary.bin'
                    source = work / 'input.bin'
                    source.write_bytes(values)
                    dictionary = values[:4096] if origin == 'prefix' else b'Z'*65536 + raw
                    params = {'variant': variant, 'block_bytes': 8192}
                    if origin == 'prefix':
                        params['dictionary_prefix_bytes'] = len(dictionary)
                    else:
                        model.write_bytes(dictionary)
                        params['model'] = model.name
                    cfg = work / 'config.json'
                    cfg.write_text(json.dumps({'selection': 35, 'params': params, 'repetitions': 1,
                                              'input': {'source': {'format': 'bytes', 'path': str(source)}}}))
                    self.assertEqual(check(cfg, ROOT)['native_format'], 'LBE1')
                    rec = run(ROOT, cfg, work / 'run')
                    frame = (work / 'run/frame.bin').read_bytes()
                    meta = json.loads((work / 'run/frame.json').read_text())
                    self.assertEqual(frame[:len(dictionary)], dictionary)
                    self.assertEqual(rec['native_payload_bytes'], len(frame) - len(dictionary))
                    n, m, _ = meta['chunk_sizes']
                    self.assertEqual(n, m)
                    offset = len(dictionary)
                    self.assertEqual(frame[offset:offset+n], frame[offset+n:offset+n+m])
                    for stage in rec['performance']['stages']:
                        if stage['name'] == 'native_context_initialize':
                            self.assertEqual(stage['copied_bytes'], len(dictionary))
                            self.assertEqual(stage['temporary_peak_bytes'], len(dictionary))
                    model.unlink(missing_ok=True)
                    source.unlink()
                    recover(ROOT, work / 'run', work / 'restored.bin')
                    self.assertEqual((work / 'restored.bin').read_bytes(), values)

    def test_lz4_dictionary_options(self):
        with self.assertRaisesRegex(ValueError, 'either a prefix dictionary or a supplied model'):
            options('35', {'operation': 'stream', 'variant': 'frame', 'model': 'dictionary.bin',
                           'dictionary_prefix_bytes': 4096}, 65536)

    def test_execution_budget_and_native_parameter_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp)/'config.json'
            doc = {'selection': 40, 'input': {'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 65536},
                   'execution': {'cpu_budget': 1, 'native_threads': 2}}
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'CPU budget'):
                check(cfg, ROOT)
            doc.pop('execution'); doc['params'] = {'strategy': 99}
            cfg.write_text(json.dumps(doc))
            with self.assertRaises(ValueError):
                check(cfg, ROOT)

    def test_zstd_native_worker_parameter_obeys_cpu_budget(self):
        self.assertEqual(options('40', {'param.400': 2}, 131072)['native_threads'], 3)
        with self.assertRaisesRegex(ValueError, 'conflicting values for workers'):
            options('40', {'workers': 1, 'param.400': 2}, 131072)
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            cfg.write_text(json.dumps({'selection': 40, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 65536},
                'params': {'operation': 'stream', 'param.400': 1}, 'execution': {'cpu_budget': 1}}))
            with self.assertRaisesRegex(ValueError, 'requests 2 native threads'):
                check(cfg, ROOT)
            with self.assertRaisesRegex(ValueError, 'requests 2 native threads'):
                run(ROOT, cfg, work/'run')
            self.assertFalse((work/'run').exists())

    def test_zstd_magicless_frames_and_native_format_parameter(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work / 'input.bin'
            raw = DATA.read_bytes()[137:137+65537]
            source.write_bytes(raw)
            cfg = work / 'config.json'
            doc = {'selection': 40, 'repetitions': 1,
                   'input': {'source': {'format': 'bytes', 'path': str(source)}}}
            for op in ('block', 'stream'):
                frames = {}
                for name, variant, params in [('standard', 'frame', {}), ('native', 'frame', {'param.10': 1}),
                                               ('named', 'magicless', {})]:
                    doc['params'] = dict(operation=op, variant=variant, checksum=1, **params)
                    if op == 'block':
                        doc['params']['block_bytes'] = 32768
                    cfg.write_text(json.dumps(doc))
                    dest = work / f'{op}-{name}'
                    check(cfg, ROOT)
                    run(ROOT, cfg, dest)
                    frames[name] = (dest / 'frame.bin').read_bytes()
                    restored = work / f'{op}-{name}.bin'
                    recover(ROOT, dest, restored)
                    self.assertEqual(restored.read_bytes(), raw)
                self.assertTrue(frames['standard'].startswith(bytes.fromhex('28b52ffd')))
                self.assertFalse(frames['named'].startswith(bytes.fromhex('28b52ffd')))
                self.assertEqual(frames['named'], frames['native'])
                if op == 'stream':
                    self.assertEqual(frames['named'], frames['standard'][4:])
            doc['params'] = {'variant': 'magicless', 'param.10': 0}
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'conflicts with the magicless variant'):
                check(cfg, ROOT)

    def test_zstd_dictionary_content_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            doc = {'selection': 40, 'repetitions': 1, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 196608},
                'params': {'operation': 'stream'}, 'training': {'capacity': 2048, 'sample_bytes': 256}}
            cfg.write_text(json.dumps(doc))
            model = Path(train(ROOT, cfg, work / 'training')['model'])
            doc['input'].update(skip_rows=196608, max_rows=65537)
            raw = DATA.read_bytes()[196608:196608+65537]
            runs = []
            for operation in ('block', 'stream'):
                frames = {}
                for kind in (0, 1, 2):
                    doc['params'] = dict(operation=operation, dictionary_type=kind)
                    if operation == 'block':
                        doc['params']['block_bytes'] = 32768
                    cfg.write_text(json.dumps(doc))
                    dest = work / f'{operation}-{kind}'
                    run(ROOT, cfg, dest, model=model)
                    runs.append(dest)
                    frames[kind] = (dest / 'frame.bin').read_bytes()
                self.assertEqual(frames[0], frames[2])
                self.assertNotEqual(frames[1], frames[2])
            model.unlink()
            for dest in runs:
                recovered = work / f'{dest.name}.bin'
                recover(ROOT, dest, recovered)
                self.assertEqual(recovered.read_bytes(), raw)
            for params, message in [({'dictionary_type': 3}, 'dictionary type'),
                                    ({'dictionary_type': 1}, 'requires dictionary bytes'),
                                    ({'operation': 'stream', 'dictionary_type': 2,
                                      'dictionary_prefix_bytes': 2048}, 'Zstd dictionary load')]:
                doc['params'] = params
                cfg.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, message):
                    check(cfg, ROOT)

    def test_zstd_native_prefix_is_attached_to_each_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            prefix = DATA.read_bytes()[196608:196608+4096]
            model = work / 'prefix.bin'
            model.write_bytes(prefix)
            raw = prefix * 2 + prefix[:257]
            source = work / 'input.bin'
            source.write_bytes(raw)
            cfg = work / 'config.json'
            doc = {'selection': 40, 'repetitions': 1,
                   'input': {'source': {'format': 'bytes', 'path': str(source)}}}
            runs = []
            for operation, variant in [('block', 'frame'), ('stream', 'magicless')]:
                doc['params'] = dict(operation=operation, variant=variant, reference_prefix=1)
                if operation == 'block':
                    doc['params']['block_bytes'] = len(prefix)
                cfg.write_text(json.dumps(doc))
                dest = work / operation
                run(ROOT, cfg, dest, model=model)
                runs.append(dest)
                metadata = json.loads((dest / 'frame.json').read_text())
                self.assertEqual(metadata['byte_options']['native_parameters']['reference_prefix'], 1)
                self.assertEqual(metadata['dictionary_bytes'], len(prefix))
                if operation == 'block':
                    a, b, tail = metadata['chunk_sizes']
                    self.assertEqual(a, b)
                    self.assertLess(a, len(prefix) // 4)
                    frame = (dest / 'frame.bin').read_bytes()[len(prefix):]
                    self.assertEqual(frame[:a], frame[a:a+b])
                    self.assertLess(tail, 257)
            model.unlink()
            for dest in runs:
                output = work / f'{dest.name}.bin'
                recover(ROOT, dest, output)
                self.assertEqual(output.read_bytes(), raw)
            with self.assertRaisesRegex(ValueError, 'requires prefix bytes'):
                check(cfg, ROOT)
            doc['params']['reference_prefix'] = 2
            cfg.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'must be 0 or 1'):
                check(cfg, ROOT)

    def test_zstd_pledge_tracks_native_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            doc = {'selection': 40, 'repetitions': 1, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 65536}}
            for params, valid in (({'operation': 'stream', 'pledged_size': 65536}, True),
                                  ({'operation': 'stream', 'pledged_size': 65535}, False),
                                  ({'operation': 'block', 'block_bytes': 16384, 'pledged_size': 16384}, True),
                                  ({'operation': 'block', 'block_bytes': 16383, 'pledged_size': 16383}, False),
                                  ({'operation': 'block', 'block_bytes': 16383, 'pledged_size': -1}, True)):
                with self.subTest(params=params):
                    cfg.write_text(json.dumps({**doc, 'params': params}))
                    dest = work / f"run-{params['operation']}-{params['pledged_size']}"
                    if valid:
                        check(cfg, ROOT)
                        self.assertTrue(run(ROOT, cfg, dest)['recovery_exact'])
                    else:
                        for action in (lambda: check(cfg, ROOT), lambda: run(ROOT, cfg, dest)):
                            with self.assertRaisesRegex(ValueError, 'pledged_size.*every frame'):
                                action()
                        self.assertFalse(dest.exists())

    def test_xz_timed_workers_and_truncated_stream(self):
        raw = DATA.read_bytes()[137:137 + 524289]
        settings = options('39', {'operation': 'stream', 'level': 3, 'filter0': 3, 'filter0_distance': 4,
                                  'dict_size': 1048576, 'threads': 2, 'block_size': 131072, 'timeout_ms': 1}, len(raw))
        codec = Codec(ROOT, '39')
        payload, lengths, _, _, encode = codec.apply(raw, settings, b'', True)
        self.assertEqual(encode['jobs'], 5)
        restored, _, _, _, decode = codec.apply(payload, settings, b'', False, lengths, len(raw))
        self.assertEqual(restored, raw)
        self.assertEqual(decode['jobs'], 5)
        with self.assertRaisesRegex(ValueError, 'XZ code: 10'):
            codec.apply(payload[:-1], settings, b'', False, (len(payload)-1,), len(raw))

    def test_brotli_nonzero_stream_offset_requires_predecessor(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            doc = {'selection': 32, 'repetitions': 1, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'max_rows': 32768},
                'params': {'operation': 'stream', 'param.9': 32768}}
            cfg.write_text(json.dumps(doc))
            for execute in (lambda: check(cfg, ROOT), lambda: run(ROOT, cfg, work/'run')):
                with self.assertRaisesRegex(ValueError, 'requires a predecessor fragment'):
                    execute()
            self.assertFalse((work/'run').exists())
            doc['params']['param.9'] = 0
            cfg.write_text(json.dumps(doc))
            self.assertEqual(run(ROOT, cfg, work/'run')['status'], 'passed')

    def test_brotli_fragments_form_one_native_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'config.json'
            raw = DATA.read_bytes()[137:137 + 65537]
            params = {'operation': 'stream', 'level': 6, 'fragment_bytes': 32768}
            doc = {'selection': 32, 'repetitions': 1, 'params': params, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'skip_rows': 137, 'max_rows': len(raw)}}
            cfg.write_text(json.dumps(doc))
            output = work / 'run'
            result = run(ROOT, cfg, output)
            payload = (output / 'frame.bin').read_bytes()
            self.assertEqual(result['codec_options']['fragment_bytes'], 32768)
            self.assertEqual(result['native_payload_bytes'], len(payload))
            codec = Codec(ROOT, '32')
            full_stream = options('32', {'operation': 'stream', 'level': 6}, len(raw))
            unfragmented, _, _, _, _ = codec.apply(raw, full_stream, b'', True)
            self.assertNotEqual(payload, unfragmented)
            restored, _, _, _, _ = codec.apply(payload, full_stream, b'', False, (len(payload),), len(raw))
            self.assertEqual(restored, raw)
            cfg.unlink()
            recovered = work / 'recovered.bin'
            self.assertEqual(recover(ROOT, output, recovered)['bytes'], len(raw))
            self.assertEqual(recovered.read_bytes(), raw)
            for selection, operation in (('32', 'block'), ('33', 'stream')):
                with self.assertRaisesRegex(ValueError, 'fragment_bytes requires Brotli'):
                    options(selection, {**params, 'operation': operation}, len(raw))

    def test_brotli_raw_dictionary_initialization(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            raw = DATA.read_bytes()[137:137 + 198721]
            cfg = work/'config.json'
            dictionary = work/'dictionary.bin'
            dictionary.write_bytes(raw[:4096])
            cfg.write_text(json.dumps({'selection': 32, 'repetitions': 1, 'input': {
                'source': {'format': 'bytes', 'path': str(DATA)}, 'skip_rows': 137, 'max_rows': len(raw)},
                'params': {'operation': 'stream', 'model': dictionary.name, 'level': 6}}))
            record = run(ROOT, cfg, work/'run')
            stages = {s['direction']: s for s in record['performance']['stages'] if s['name'] == 'native_context_initialize'}
            for stage in stages.values():
                self.assertEqual(stage['copied_bytes'], 4096)
                self.assertGreater(stage['allocated_bytes'], 4096)
            self.assertEqual(set(stages), {'forward', 'reverse'})
            cfg.unlink()
            dictionary.unlink()
            recover(ROOT, work/'run', work/'restored.bin')
            self.assertEqual((work/'restored.bin').read_bytes(), raw)

    def test_bzip2_decode_modes_and_block_tail(self):
        raw = DATA.read_bytes()[137:137 + 196609]
        codec = Codec(ROOT, '33')
        for operation in ('stream', 'block'):
            with self.subTest(operation=operation):
                params = {'operation': operation, 'level': 1, 'work_factor': 1}
                settings = options('33', params, len(raw))
                payload, lengths, _, _, _ = codec.apply(raw, settings, b'', True)
                self.assertEqual(len(lengths), 1 if operation == 'stream' else 4)
                self.assertEqual(payload[:4], b'BZh1')
                for small in (0, 1):
                    decode_settings = options('33', {**params, 'small': small}, len(raw))
                    restored, _, _, _, _ = codec.apply(payload, decode_settings, b'', False, lengths, len(raw))
                    self.assertEqual(restored, raw)

    def test_brotli_serialized_dictionary_allocations_across_blocks(self):
        example = ROOT/'examples/brotli-serialized-dictionary.json'
        doc = json.loads(example.read_bytes())
        raw = DATA.read_bytes()[:doc['input']['max_rows']]
        dictionary = (example.parent/doc['params']['model']).read_bytes()
        params = doc['params']
        codec = Codec(ROOT, '32')
        stream = options('32', {k: v for k, v in {**params, 'operation': 'stream'}.items()
                                if k != 'block_bytes'}, params['block_bytes'])
        first = raw[:params['block_bytes']]
        payload, lengths, _, forward, _ = codec.apply(first, stream, dictionary, True)
        _, _, _, reverse, _ = codec.apply(payload, stream, dictionary, False, lengths, len(first))

        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory)
            cfg = work/'config.json'
            model = work/'brotli.dict'
            model.write_bytes(dictionary)
            doc['input']['source']['path'] = str(DATA)
            doc['params']['model'] = model.name
            cfg.write_text(json.dumps(doc))
            out = work/'run'
            record = run(ROOT, cfg, out)
            block_lengths = json.loads((out/'frame.json').read_bytes())['chunk_sizes']
            self.assertEqual(len(block_lengths), 4)
            self.assertEqual((out/'frame.bin').read_bytes()[:len(dictionary)+len(payload)], dictionary+payload)
            stages = {s['direction']: s for s in record['performance']['stages'] if s['name'] == 'native_context_initialize'}
            self.assertEqual(set(stages), {'forward', 'reverse'})
            for direction, once in (('forward', forward), ('reverse', reverse)):
                stage = stages[direction]
                count = len(block_lengths) if direction == 'reverse' else 1
                total = len(dictionary) + count * (once.dictionary_allocated_bytes - len(dictionary))
                self.assertEqual(stage['allocated_bytes'], total)
                self.assertEqual(stage['temporary_peak_bytes'], once.dictionary_peak_bytes)
                self.assertEqual(stage['copied_bytes'], len(dictionary))
                self.assertGreater(stage['temporary_peak_bytes'], len(dictionary))
                for sample in stage['samples']:
                    self.assertEqual(sample['temporary_peak_bytes'], once.dictionary_peak_bytes)
                    self.assertGreater(sample['cpu_ns'], 0)
                    self.assertGreater(sample['wall_ns'], 0)
            self.assertGreater(stages['forward']['allocated_bytes'], stages['forward']['temporary_peak_bytes'])
            model.unlink()
            recover(ROOT, out, work/'restored.bin')
            self.assertEqual((work/'restored.bin').read_bytes(), raw)
