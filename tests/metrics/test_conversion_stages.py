import csv
import ctypes as C
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from basebench.report import write
from basebench.runner import corad, native, neats, series, table, tsx
from basebench.inputs.assessment import ReadError
from basebench.inputs.typed_input import digest
from basebench.runner.execute import prepare, recover, run
from tests.codecs.test_native_operations import ROOT, config_from_example
from tests.codecs.test_npy_xor_words import WORDS, write_window


class ConversionStages(unittest.TestCase):
    def test_table_conversion_includes_destination_creation(self):
        layout = table.Layout(ROOT)
        source = struct.pack('<6I', 1, 2, 3, 4, 5, 6)

        def convert(delay):
            clock = 0
            allocate = C.create_string_buffer

            def buffer(size):
                nonlocal clock
                clock += delay
                return allocate(size)

            def read_clock():
                nonlocal clock
                clock += 10
                return clock

            with patch.object(native.time, 'perf_counter_ns', read_clock), \
                 patch.object(native.time, 'thread_time_ns', read_clock), \
                 patch.object(C, 'create_string_buffer', buffer):
                direct, stage = layout.convert(source, 1, 6, 4)
                self.assertIs(direct, source)
                self.assertIsNone(stage)
                return layout.convert(source, 3, 2, 4)

        first, (baseline, *resources) = convert(0)
        second, (delayed, *same_resources) = convert(2000)
        self.assertEqual(first.raw, second.raw)
        self.assertEqual(second.raw, struct.pack('<6I', 1, 3, 5, 2, 4, 6))
        self.assertEqual(resources, same_resources)
        self.assertEqual(resources, [24, 24, 24])
        self.assertEqual(delayed.wall_ns - baseline.wall_ns, 2000)
        self.assertEqual(delayed.cpu_ns - baseline.cpu_ns, 2000)

    def test_corad_normalization_allocation_is_outside_codec_timing(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = config_from_example('corad-train', work)
            doc = json.loads(cfg.read_text())
            doc['input']['fixture']['dataset'] = 'float64-1var-clean-05mb.csv'
            cfg.write_text(json.dumps(doc))
            model = series.train(ROOT, cfg, work / 'model')['model']
            codec = corad.Codec(ROOT, '80')
            values = struct.pack('<17d', *range(17))
            info = corad.options({'model': model, 'nonzero': 2}, values, 17, 1)

            def encode(delay):
                clock = 0
                allocate = C.create_string_buffer

                def buffer(size):
                    nonlocal clock
                    if size == 128:
                        clock += delay
                    return allocate(size)

                def read_clock():
                    nonlocal clock
                    clock += 10
                    return clock

                with patch.object(native.time, 'perf_counter_ns', read_clock), \
                     patch.object(native.time, 'thread_time_ns', read_clock), \
                     patch.object(C, 'create_string_buffer', buffer):
                    return codec.encode(values, 17, 1, info, None)

            first, second = encode(0), encode(2000)
            self.assertEqual(first.data, second.data)
            self.assertEqual(first.timing, second.timing)
            a, b = [next(s for s in result.options['adapter_stages'] if s[0] == 'corad_normalize')
                    for result in (first, second)]
            self.assertEqual(a[2:], b[2:])
            self.assertEqual(b[2:], (136, 128, 128 + C.sizeof(corad.Scaling)))
            self.assertEqual(b[1].wall_ns - a[1].wall_ns, 2000)
            self.assertEqual(b[1].cpu_ns - a[1].cpu_ns, 2000)

    def test_tsx_output_allocation_is_outside_codec_timing(self):
        codec = tsx.Tsx(ROOT)
        values = struct.pack('<6d', 1, 2, 1, 4, 5, 6)
        times = struct.pack('<3q', 10_000, 11_000, 13_000)

        def run_stages(encode_delay, decode_delay):
            clock = 0
            size = tsx.HEADER.size + codec.bound(3, 2)
            allocate = C.create_string_buffer

            def buffer(length):
                nonlocal clock
                clock += encode_delay if length == size else decode_delay if length == len(values) else 0
                return allocate(length)

            def read_clock():
                nonlocal clock
                clock += 10
                return clock

            with patch.object(native.time, 'perf_counter_ns', read_clock), \
                 patch.object(native.time, 'thread_time_ns', read_clock), \
                 patch.object(C, 'create_string_buffer', buffer):
                frame, encoded, forward = codec.encode(values, times, 3, 2, 10, tsx.OnlineTimings())
                restored, axis, decoded, reverse = codec.decode(frame, 3, 2)
            stages = {stage.name: stage for stage in (*forward, *reverse)}
            return frame, (restored, axis), (encoded, decoded), stages

        before, after = run_stages(0, 0), run_stages(2_000, 3_000)
        self.assertEqual(before[:3], after[:3])
        self.assertEqual(after[1], (values, times))
        for name, delay in (('tsx_allocate_encoded_buffer', 2_000), ('tsx_allocate_decoded_buffers', 3_000)):
            base, delayed = before[3][name], after[3][name]
            self.assertEqual(base[2:], delayed[2:])
            self.assertEqual(delayed.timing.wall_ns - base.timing.wall_ns, delay)
            self.assertEqual(delayed.timing.cpu_ns - base.timing.cpu_ns, delay)

    def test_imputation_preserves_layout_and_measures_only_changed_buffers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / 'values.csv'
            config = root / 'config.json'
            cases = (
                ('float64', '1,10,100\nNaN,NaN,200\n3,14,300\n',
                 struct.pack('<9d', 1, 10, 100, 2, 12, 200, 3, 14, 300), (144, 144, 16)),
                ({'a': 'int8', 'b': 'float64', 'c': 'int16'}, '1,10,100\n-128,NaN,200\n3,14,300\n',
                 (struct.pack('<3b', 1, 2, 3), struct.pack('<3d', 10, 12, 14),
                  struct.pack('<3h', 100, 200, 300)), (54, 51, 9)),
                ('float64', '1,10,100\n2,12,200\n3,14,300\n',
                 struct.pack('<9d', 1, 10, 100, 2, 12, 200, 3, 14, 300), (0, 0, 0)),
            )
            for dtype, data, expected, (allocated, peak, filled) in cases:
                with self.subTest(dtype=dtype, data=data):
                    source.write_text('a,b,c\n' + data)
                    missing = ([{'kind': 'sentinel', 'value': -128}, {'kind': 'nan'}, {'kind': 'none'}]
                               if isinstance(dtype, dict) else {'kind': 'nan'})
                    config.write_text(json.dumps({'selection': 17, 'input': {
                        'source': {'path': source.name, 'format': 'csv', 'header': True,
                                   'dtype': dtype, 'missing': missing},
                        'impute': {'method': 'linear'},
                    }}))
                    stages = []
                    _, prepared, _ = prepare(config, input_stages=stages)
                    self.assertEqual(prepared.values, expected)
                    stage, = stages
                    self.assertEqual((stage['name'], stage['allocated_bytes'], stage['copied_bytes'],
                                      stage['temporary_peak_bytes'], stage['filled_value_bytes']),
                                     ('input_impute', allocated, allocated, peak, filled))
                    self.assertEqual(prepared.missing['after'], (0, 0, 0))

    def test_window_transformations_are_measured_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('tsx-timestamp-f64', root)
            doc = json.loads(cfg.read_text())
            doc['input'].update(skip_rows=3, max_rows=8, value_column='value_1',
                                impute={'method': 'zero'},
                                time_axis={'op': 'add_synthetic', 'start_unix_ms': 1000, 'step_ms': 2000})
            del doc["input"]["fixture"]
            source = root / "source.csv"
            source.write_text("value_1,value_2,value_3,value_4\n" + "1,2,3,4\n" * 5 +
                              "NaN,2,3,4\n" + "1,2,3,4\n" * 5)
            doc["input"]["source"] = {"path": str(source), "format": "csv", "header": True,
                                      "dtype": "float64", "missing": {"kind": "nan"}}
            doc['repetitions'] = 2
            cfg.write_text(json.dumps(doc))
            result = run(ROOT, cfg, root / 'run')
            stages = {s['name']: s for s in result['performance']['stages']}
            self.assertEqual(stages['input_prepare']['includes'],
                             ['input_select_column', 'input_impute', 'input_time_axis_add_synthetic'])
            for name, source, output in [('input_select_column', 256, 64), ('input_impute', 64, 64),
                                         ('input_time_axis_add_synthetic', 0, 64)]:
                stage = stages[name]
                self.assertEqual(stage['scope'], 'framework_layout' if name == 'input_select_column' else 'input_transform')
                self.assertEqual((stage['direction'], stage['calls'], stage['reused_by']),
                                 ('forward', 1, 'all_repetitions'))
                self.assertEqual((stage['input_bytes'], stage['output_bytes']), (source, output))
                self.assertGreater(stage['wall_ns'], 0)
                self.assertGreater(stage['cpu_ns'], 0)
            fill = stages['input_impute']
            self.assertEqual((fill['allocated_bytes'], fill['copied_bytes'], fill['temporary_peak_bytes'],
                              fill['filled_value_bytes']), (128, 128, 128, 8))
            for samples in (False, True):
                report = root / f'fill-{samples}.csv'
                write(root / 'run', report, stages=True, samples=samples)
                with report.open(newline='') as stream:
                    row, = (r for r in csv.DictReader(stream) if r['name'] == 'input_impute')
                self.assertEqual(row['filled_value_bytes'], '8')
            self.assertEqual(stages['input_select_column']['allocated_bytes'], 128)
            self.assertEqual(stages['input_time_axis_add_synthetic']['temporary_peak_bytes'], 128)
            restored = recover(ROOT, root / 'run', root / 'restored.bin')
            axis = Path(restored['time_axis_output']).read_bytes()
            totals = restored['performance']
            self.assertGreater(totals['input_to_restored_ns'], 0)
            self.assertGreater(totals['input_to_written_ns'], totals['input_to_restored_ns'])
            self.assertEqual(axis, struct.pack('<8q', *range(7000, 23000, 2000)))
            self.assertEqual((root / "restored.bin").read_bytes(),
                             struct.pack("<8d", 1, 1, 0, 1, 1, 1, 1, 1))

    def test_xor_encoded_output_stages(self):
        profiles = {
            'elf-f64': ('elf_copy_encoded_payload', 'elf_export_bit_lengths'),
            'elf-star-lifecycle': ('elf_copy_encoded_payload', 'elf_export_bit_lengths'),
            'elf-transport-f64': ('elf_copy_encoded_payload', 'elf_export_packet_lengths'),
            'chimp-f32': ('chimp_copy_encoded_blocks', 'chimp_join_encoded_blocks'),
            'chimpn-lifecycle': ('chimp_copy_encoded_blocks', 'chimp_join_encoded_blocks'),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, (copy, other) in profiles.items():
                for rows in (7, 513):
                    with self.subTest(profile=name, rows=rows):
                        cfg = config_from_example(name, root)
                        doc = json.loads(cfg.read_text())
                        doc['input']['max_rows'] = rows
                        if name == 'elf-transport-f64' and rows < 127:
                            doc['params']['block_values'] = rows
                        cfg.write_text(json.dumps(doc))
                        out = root / f'{name}-{rows}'
                        result = run(ROOT, cfg, out)
                        stages = {s['name']: s for s in result['performance']['stages']}
                        size = len((out / 'frame.bin').read_bytes())
                        self.assertEqual(stages['codec_encode']['output_bytes'], size)
                        self.assertTrue(result['recovery_exact'])
                        if other == 'chimp_join_encoded_blocks' and rows == 7:
                            self.assertNotIn(other, stages)
                        else:
                            entry = stages[other]
                            if other.startswith('elf_export_'):
                                self.assertEqual(entry['copied_bytes'], 0)
                                self.assertIsNone(entry['allocated_bytes'])
                            else:
                                self.assertEqual(entry['copied_bytes'], size)
                            self.assertEqual(entry['scope'], 'framing')
                        entry = stages[copy]
                        self.assertEqual((entry['scope'], entry['direction']), ('framing', 'forward'))
                        self.assertEqual((entry['input_bytes'], entry['output_bytes'],
                                          entry['allocated_bytes'], entry['copied_bytes']), (size,) * 4)
                        self.assertGreater(entry['wall_ns'], 0)
                        self.assertGreater(entry['cpu_ns'], 0)

    def test_alp_and_fpc_encoded_frame_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, copy in (('alp-f64', 'alp_copy_encoded_frame'),
                               ('fpc-f64', 'fpc_copy_encoded_payload')):
                with self.subTest(profile=name):
                    cfg = config_from_example(name, root)
                    record = run(ROOT, cfg, root / name)
                    stages = {s['name']: s for s in record['performance']['stages'] if s['direction'] == 'forward'}
                    size = stages['codec_encode']['output_bytes']
                    if name == 'alp-f64':
                        self.assertEqual(size, record['native_payload_bytes'])
                        self.assertEqual(record['payload_bytes'] - size, 7)
                        size = record['payload_bytes']
                    entry = stages[copy]
                    self.assertEqual(entry['scope'], 'framing')
                    self.assertEqual((entry['input_bytes'], entry['output_bytes'],
                                      entry['allocated_bytes'], entry['copied_bytes']), (size,) * 4)
                    self.assertGreater(entry['wall_ns'], 0)
                    self.assertGreater(entry['cpu_ns'], 0)

    def test_recover_reports_measured_reverse_stages(self):
        examples = {
            'elf-f64': {'elf_prepare_bit_lengths', 'elf_copy_output'},
            'elf-transport-f64': {'elf_prepare_packet_lengths', 'elf_copy_output'},
            'chimpn-lifecycle': {'chimp_copy_blocks', 'chimp_join_blocks'},
            'tsx-block-timestamp': {'tsx_frame_unpack', 'tsx_allocate_decoded_buffers', 'unix_s_to_unix_ms', 'tsx_copy_output'},
            'gorilla-xor2-f64': {'native_sample_layout_decode', 'gorilla_copy_columns'},
            'gorilla-f64': {'native_sample_layout_decode', 'gorilla_copy_columns'},
            'gorilla-xor2-start-time-f64': {'native_sample_layout_decode', 'gorilla_copy_columns'},
            'neats-i64': {'integer_inverse_shift', 'neats_copy_output', 'neats_load_model'},
            'leats-i64': {'neats_copy_output', 'neats_load_model'},
            'mix-piece-unit-timestamp-f64': {'restore_regular_time_axis', 'copy_decoded_values', 'mixsim_copy_time_axis'},
            'sim-piece-unit-timestamp-f64': {'restore_regular_time_axis', 'copy_decoded_values', 'mixsim_copy_time_axis'},
            'acd-f32-pair': {'acd_morton_inverse_pair'},
            'titchy-raw-bytes': {'titchy_pack_raw_samples'},
            'titchy-stream-raw-bytes': {'titchy_pack_raw_samples'},
            'pcodec-wrapped-multipage-f32': {'pcodec_frame', 'pcodec_wrapped_pages', 'pcodec_copy_output'},
            'pcodec-f32': {'pcodec_frame', 'pcodec_copy_output'},
            'fpc-f64': {'fpc_frame', 'fpc_open_streams', 'fpc_close_streams', 'fpc_copy_output'},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for example, names in examples.items():
                with self.subTest(example=example):
                    cfg = config_from_example(example, root)
                    target = root / example
                    record = run(ROOT, cfg, target)
                    restored = root / (example + '.bin')
                    report = json.loads(subprocess.check_output([
                        ROOT / 'bin/basebench', 'recover', '--run', target, '--output', restored]))
                    stages = {s['name']: s for s in report['performance']['stages']}
                    self.assertEqual(set(stages), names | {'codec_decode'})
                    reference = {s['name']: s for s in record['performance']['stages'] if s['direction'] == 'reverse'}
                    for name, stage in stages.items():
                        self.assertEqual((stage['direction'], stage['calls'], stage['measurement']),
                                         ('reverse', 1, 'once_per_recovery'))
                        self.assertGreater(stage['wall_ns'], 0)
                        self.assertGreater(stage['cpu_ns'], 0)
                        for key in ('scope', 'input_bytes', 'output_bytes', 'allocated_bytes', 'copied_bytes'):
                            self.assertEqual(stage[key], reference[name].get(key), (name, key))
                    if example == 'fpc-f64':
                        for name in ('fpc_open_streams', 'fpc_close_streams'):
                            self.assertIsNone(stages[name]['allocated_bytes'])
                            self.assertIsNone(stages[name]['copied_bytes'])
                    if example == 'tsx-block-timestamp':
                        frame = record['payload_bytes']
                        native = record['native_payload_bytes']
                        unpacked = stages['tsx_frame_unpack']
                        self.assertEqual((unpacked['input_bytes'], unpacked['output_bytes'],
                                          unpacked['allocated_bytes'], unpacked['copied_bytes']),
                                         (frame, native, 0, 0))
                        decoded_buffer = stages['tsx_allocate_decoded_buffers']
                        self.assertEqual(decoded_buffer['allocated_bytes'], stages['codec_decode']['output_bytes'])
                        self.assertEqual(decoded_buffer['allocated_bytes'], decoded_buffer['temporary_peak_bytes'])
                        self.assertEqual(decoded_buffer['copied_bytes'], 0)
                        encoded_buffer = next(s for s in record['performance']['stages']
                                              if s['name'] == 'tsx_allocate_encoded_buffer')
                        self.assertGreaterEqual(encoded_buffer['allocated_bytes'], frame)
                        self.assertEqual(encoded_buffer['allocated_bytes'], encoded_buffer['temporary_peak_bytes'])
                        self.assertEqual(encoded_buffer['copied_bytes'], 0)
                        copied = stages['tsx_copy_output']
                        self.assertEqual(copied['copied_bytes'], stages['codec_decode']['output_bytes'])
                        self.assertEqual(copied['allocated_bytes'], copied['copied_bytes'])
                        packed = next(s for s in record['performance']['stages'] if s['name'] == 'tsx_frame_pack')
                        self.assertEqual((packed['input_bytes'], packed['output_bytes'], packed['copied_bytes']),
                                         (native, frame, frame))
                        for name in ('unix_ms_to_unix_s', 'unix_s_to_unix_ms'):
                            conversions = [s for s in record['performance']['stages'] if s['name'] == name]
                            self.assertEqual(len(conversions), int(example == 'tsx-block-timestamp'))
                            for conversion in conversions:
                                self.assertEqual(conversion['copied_bytes'], 0)
                                self.assertEqual(conversion['allocated_bytes'], conversion['output_bytes'])
                    decode = stages['codec_decode']
                    self.assertEqual(record['decode_bytes_per_second'],
                                     decode['output_bytes'] * 1_000_000_000 / record['decode_ns_median'])
                    self.assertIsNone(decode['temporary_peak_bytes'])
                    self.assertGreaterEqual(report['performance']['input_to_restored_ns'],
                                            sum(s['wall_ns'] for s in stages.values()))
                    if record['recovery_exact']:
                        _, prepared, _ = prepare(cfg)
                        self.assertEqual(restored.read_bytes(), prepared.values)
                        if prepared.time_axis is not None:
                            self.assertEqual(Path(report['time_axis_output']).read_bytes(), prepared.time_axis)
                        if prepared.start_axis is not None:
                            self.assertEqual(Path(report['start_time_output']).read_bytes(), prepared.start_axis)

    def test_recover_reports_serf_and_model_adaptation(self):
        cases = {
            'serf-xor-append-f64': 'serf_frame',
            'serf-qt-f32': 'serf_frame',
            'pmc-mr-timestamped': 'pmc_float64_result',
            'swing-timestamped': 'swing_float64_result',
            'hire-f64': 'hire_denormalize',
            'hire-layers': 'hire_denormalize',
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for example, stage_name in cases.items():
                with self.subTest(example=example):
                    cfg = config_from_example(example, root)
                    directory = root / example
                    record = run(ROOT, cfg, directory)
                    target = root / (example + '.bin')
                    receipt = json.loads(subprocess.check_output([
                        ROOT / 'bin/basebench', 'recover', '--run', directory, '--output', target]))
                    stages = {item['name']: item for item in receipt['performance']['stages']}
                    codec = stages['codec_decode']
                    self.assertEqual(codec['scope'], 'native_codec')
                    if example.endswith('-timestamped'):
                        self.assertEqual(codec['input_bytes'], stages['timed_model_unpack_segments']['output_bytes'])
                    else:
                        self.assertEqual(codec['input_bytes'], record['native_payload_bytes'])
                    self.assertEqual(record['decode_bytes_per_second'],
                                     codec['output_bytes'] * 1_000_000_000 / record['decode_ns_median'])
                    step = stages[stage_name]
                    self.assertGreater(step['cpu_ns'], 0)
                    self.assertEqual(step['direction'], 'reverse')
                    if stage_name == 'serf_frame':
                        self.assertEqual(step['scope'], 'framing')
                        self.assertEqual(codec['blocks'], codec['calls'])
                        self.assertEqual(step['output_bytes'], codec['input_bytes'])
                        join = stages['serf_join_values']
                        self.assertEqual(join['copied_bytes'], receipt['bytes'] if codec['blocks'] > 1 else 0)
                        self.assertEqual(stages['serf_output_blocks']['copied_bytes'], receipt['bytes'])
                        run_reverse = {stage['name']: stage for stage in record['performance']['stages']
                                       if stage['direction'] == 'reverse'}
                        for name in ('serf_frame', 'serf_input_blocks', 'serf_output_blocks', 'serf_join_values'):
                            sample = run_reverse[name]['samples'][0]
                            for field in ('calls', 'input_bytes', 'output_bytes', 'copied_bytes',
                                          'allocated_bytes', 'temporary_peak_bytes'):
                                self.assertEqual(stages[name][field], sample[field], (name, field))
                        self.assertEqual(receipt['effective_epsilon'], record['serf_quality']['effective_epsilon'])
                    elif stage_name == 'hire_denormalize':
                        self.assertEqual(codec['native_threads'], codec['execution']['configured_threads'])
                        self.assertEqual(step['in_place'], example == 'hire-f64')
                        self.assertEqual(step['output_bytes'], receipt['bytes'])
                    else:
                        self.assertEqual(stage_name, step['name'])
                        self.assertEqual(codec['output_bytes'], 4 * receipt['rows'])
                        self.assertEqual((step['input_bytes'], step['output_bytes']),
                                         (4 * receipt['rows'], 8 * receipt['rows']))
                        self.assertEqual(len(Path(receipt['time_axis_output']).read_bytes()), 8 * receipt['rows'])

    def test_byte_recovery_separates_codec_from_dictionary_and_framing(self):
        from basebench.runner.series import train

        output_stages = {'byte_block_output_buffer', 'byte_block_copy_output'}
        extended = {'dictionary_frame_unpack', 'native_context_initialize',
                    'byte_extended_copy_output', 'byte_extended_join'}
        stream = extended | {'byte_stream_output_buffer'}
        cases = {
            'fse-u16-symbols': {'entropy_context_initialize', 'entropy_frame', 'entropy_copy_output',
                                'entropy_uint16_layout'},
            'lz4-f64': {'byte_block_context'} | output_stages,
            'lz4-continuation': {'lz4_dictionary_restore', 'lz4_continuation_frame', 'lz4_copy_restored_values'},
            'lz4-block-dictionary': extended,
            'lz4-frame-dictionary': stream,
            'brotli-serialized-dictionary': stream,
            'zstd-stream-dictionary': stream,
            'lzsse2-f64': {'byte_block_context'} | output_stages,
            'lzsse8-f64': {'byte_block_context'} | output_stages,
            'fse-table-train': {'dictionary_frame_unpack', 'entropy_table_initialize', 'entropy_table_blocks',
                                 'entropy_copy_output', 'entropy_join_output'},
            'huff-table-train': {'dictionary_frame_unpack', 'entropy_table_initialize', 'entropy_table_blocks',
                                 'entropy_copy_output', 'entropy_join_output'},
        }
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name, expected_stages in cases.items():
                with self.subTest(name=name):
                    cfg = config_from_example(name, work)
                    doc = json.loads(cfg.read_text())
                    model = None
                    if name.endswith('-table-train'):
                        model = Path(train(ROOT, cfg, work / (name + '-model'))['model'])
                        doc.pop('training')
                        doc['input'].update(skip_rows=32768, max_rows=65537)
                    if 'model' in doc.get('params', {}):
                        doc['params']['model'] = str((ROOT / 'examples' / doc['params']['model']).resolve())
                    cfg.write_text(json.dumps(doc))
                    target = work / name
                    record = run(ROOT, cfg, target, model=model)
                    if model is not None:
                        model.unlink()
                    output = work / (name + '.bin')
                    receipt = json.loads(subprocess.check_output([
                        ROOT / 'bin/basebench', 'recover', '--run', target, '--output', output]))
                    self.assertEqual(output.read_bytes(), prepare(cfg)[1].values)
                    observed = {stage['name']: stage for stage in receipt['performance']['stages']}
                    self.assertEqual(set(observed), {'codec_decode'} | expected_stages)
                    reference = {stage['name']: stage for stage in record['performance']['stages']
                                 if stage['direction'] == 'reverse'}
                    for stage_name, stage in observed.items():
                        self.assertGreater(stage['cpu_ns'], 0)
                        self.assertEqual(stage['measurement'], 'once_per_recovery')
                        if stage_name in reference:
                            for key in ('input_bytes', 'output_bytes', 'allocated_bytes', 'copied_bytes', 'temporary_peak_bytes'):
                                self.assertEqual(stage[key], reference[stage_name].get(key), (stage_name, key))
                    if name == 'lz4-continuation':
                        self.assertEqual(observed['codec_decode']['calls'], 3)
                    if 'dictionary_frame_unpack' in observed:
                        self.assertEqual(observed['dictionary_frame_unpack']['copied_bytes'], record['payload_bytes'])
                    decoded = observed['codec_decode']['output_bytes']
                    self.assertEqual(record['decode_bytes_per_second'], decoded * 1e9 / record['decode_ns_median'])

    def test_npy_field_and_byte_order_stages(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for selection, columns, timed, start in ((31, 4, False, False), (17, 4, True, False), (8, 1, True, True)):
                with self.subTest(selection=selection, timed=timed, start_axis=start):
                    frames = []
                    for label, order in (("little", "<"), ("big", ">")):
                        path = root / f'{selection}-{timed}-{label}.npy'
                        words = WORDS if timed else (0x3ff0000000000000, 0xc000000000000000, 0x400c000000000000)
                        source, values, time_axis, start_axis = write_window(
                            path, columns, timed=timed, start_axis=start, byte_order=order, words=words)
                        config = root / 'config.json'
                        config.write_text(json.dumps({'selection': selection, 'repetitions': 2, 'input': {
                            'source': source, 'skip_rows': 4, 'max_rows': 9}}))
                        out = path.with_suffix('')
                        record = run(ROOT, config, out)
                        frames.append((out / 'frame.bin').read_bytes())
                        stages = {s['name']: s for s in record['performance']['stages']}
                        want = {}
                        n = 9
                        if timed:
                            span = n * 8 * (columns + 1 + start)
                            peak = n * 8 * (4 if start else 2 * columns)
                            want['npy_extract_fields'] = (span, span, 3 * span, 3 * span, peak)
                        if order == '>':
                            span = n * 8 * columns
                            want['npy_normalize_byte_order'] = (span, span, 2 * span, 2 * span, 2 * span)
                        self.assertEqual([name for name in stages if name.startswith('npy_')], list(want))
                        fields = ('input_bytes', 'output_bytes', 'copied_bytes', 'allocated_bytes', 'temporary_peak_bytes')
                        for name, expected in want.items():
                            stage = stages[name]
                            sample, = stage['samples']
                            self.assertEqual(tuple(stage[k] for k in fields), expected)
                            self.assertEqual(tuple(sample[k] for k in fields), expected)
                            self.assertEqual((stage['scope'], stage['reused_by'], stage['calls'], sample['repetition']),
                                             ('input_transform', 'all_repetitions', 1, None))
                            self.assertIn(name, stages['input_prepare']['includes'])
                            self.assertGreater(stage['wall_ns'], 0)
                            self.assertGreater(stage['cpu_ns'], 0)
                        restored = out / 'values.bin'
                        recover(ROOT, out, restored)
                        self.assertEqual(restored.read_bytes(), values[4*columns*8:13*columns*8])
                        for suffix, axis in (('.time.bin', time_axis), ('.start-time.bin', start_axis)):
                            if axis:
                                self.assertEqual(restored.with_name(restored.name + suffix).read_bytes(),
                                                 struct.pack('<9q', *axis[4:13]))
                    self.assertEqual(*frames)

    def test_npy_fixture_fields_are_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('tsx-timestamp-f64', root)
            doc = json.loads(cfg.read_text())
            doc['input']['fixture']['dataset'] = 'float64-1var-clean-05mb.npy'
            doc['input'].update(skip_rows=13, max_rows=11)
            cfg.write_text(json.dumps(doc))
            stages = []
            _, prepared, _ = prepare(cfg, input_stages=stages)
            stage, = stages
            self.assertEqual((stage['name'], stage['input_bytes'], stage['output_bytes'], stage['temporary_peak_bytes']),
                             ('npy_extract_fields', 176, 176, 264))
            self.assertEqual(len(prepared.values), 88)
            self.assertEqual(len(prepared.time_axis), 88)

    def test_external_text_axis_counts_workspace_and_validates_all_rows(self):
        cases = (
            ('csv', True, 'time', {'unit': 'unix_ms'}, 'time,quality\n',
             [f'{1_700_000_000_000 + i*1000},ok\n' for i in range(7)]),
            ('txt', False, 0, {'format': '%Y-%m-%d %H:%M:%S', 'timezone': 'UTC'}, '',
             [f'2023-11-14 22:13:{20+i};ok\n' for i in range(7)]),
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            values = root / 'values.csv'
            values.write_bytes(b'value\n1\n2\n3\n4\n5\n6\n7\n')
            config = root / 'config.json'
            for fmt, header, column, time_spec, prefix, rows in cases:
                with self.subTest(format=fmt):
                    axis = root / f'axis.{fmt}'
                    raw = (prefix + ''.join(rows)).encode()
                    axis.write_bytes(raw)
                    options = {'op': 'add_external', 'path': axis.name, 'format': fmt, 'header': header,
                               'time': {'column': column, **time_spec}, 'alignment': 'source_row_index',
                               'source_binding': digest(values.read_bytes()), 'sha256': digest(raw)}
                    doc = {'selection': 17, 'repetitions': 2, 'input': {'source': {
                        'path': values.name, 'format': 'csv', 'header': True, 'dtype': 'float64'},
                        'skip_rows': 1, 'max_rows': 3, 'time_axis': options}}
                    config.write_text(json.dumps(doc))
                    out = root / fmt
                    result = run(ROOT, config, out)
                    stage, = [s for s in result['performance']['stages'] if s['name'] == 'input_time_axis_add_external']
                    self.assertEqual(stage['source_format'], fmt)
                    self.assertEqual((stage['input_bytes'], stage['output_bytes'], stage['copied_bytes'],
                                      stage['allocated_bytes'], stage['temporary_peak_bytes']),
                                     (len(raw), 24, 24, 48, 48))
                    self.assertEqual((stage['calls'], stage['reused_by']), (1, 'all_repetitions'))
                    axis.unlink()
                    restored = recover(ROOT, out, root / f'{fmt}.bin')
                    timestamps = Path(restored['time_axis_output']).read_bytes()
                    self.assertEqual(timestamps, struct.pack('<3q', *(1_700_000_000_000 + i*1000 for i in (1, 2, 3))))
                    # A malformed timestamp beyond the selected window must still be rejected.
                    separator = ',' if fmt == 'csv' else ';'
                    invalid = (prefix + ''.join(rows[:-1]) + f'invalid{separator}ok\n').encode()
                    axis.write_bytes(invalid)
                    options['sha256'] = digest(invalid)
                    config.write_text(json.dumps(doc))
                    with self.assertRaises(ReadError):
                        prepare(config)

    def test_external_binary_axis_and_drop_report_window_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('tsx-timestamp-f64', root)
            doc = json.loads(cfg.read_text())
            doc['input'].update(skip_rows=5, max_rows=7, time_axis={'op': 'drop'})
            cfg.write_text(json.dumps(doc))
            stages = []
            _, dropped, _ = prepare(cfg, input_stages=stages)
            stage, = stages
            self.assertIsNone(dropped.time_axis)
            self.assertEqual(stage['name'], 'input_time_axis_drop')
            self.assertEqual((stage['input_bytes'], stage['output_bytes'], stage['allocated_bytes']), (56, 0, 0))

            doc['input']['fixture']['manifest'] = str(ROOT / 'datasets/codec-input-fixtures-v2/manifest.json')
            del doc['input']['time_axis']
            cfg.write_text(json.dumps(doc))
            _, values, _ = prepare(cfg)
            axis = root / 'axis.bin'
            raw = b''.join(struct.pack('<q', i * 1000) for i in range(values.provenance['source_total_rows']))
            axis.write_bytes(raw)
            doc['input']['time_axis'] = {'op': 'add_external', 'path': axis.name, 'format': 'i64le',
                                         'unit': 'unix_ms', 'alignment': 'source_row_index',
                                         'source_binding': values.provenance['source_binding'], 'sha256': digest(raw)}
            cfg.write_text(json.dumps(doc))
            stages.clear()
            _, joined, _ = prepare(cfg, input_stages=stages)
            stage, = stages
            self.assertEqual(joined.time_axis, raw[40:96])
            self.assertEqual(stage['name'], 'input_time_axis_add_external')
            self.assertEqual((stage['input_bytes'], stage['output_bytes'], stage['allocated_bytes']), (56, 56, 56))

    def test_neats_shift_and_inverse_do_not_change_codec_rates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config_from_example('neats-i64', root)
            constructor = neats.Neats

            def execute(name, shift_delay=0, inverse_delay=0):
                now = 0

                def clock():
                    nonlocal now
                    now += 1
                    return now

                def delay(fn, ns):
                    def call(*args):
                        nonlocal now
                        result = fn(*args)
                        now += ns
                        return result
                    return call

                def create(*args):
                    codec = constructor(*args)
                    codec._shift = delay(codec._shift, shift_delay)
                    codec._inverse = delay(codec._inverse, inverse_delay)
                    return codec

                with patch.object(neats, 'Neats', create), patch('time.perf_counter_ns', clock):
                    return run(ROOT, cfg, root / name)

            normal = execute('normal')
            names = ('integer_minimum_shift', 'integer_inverse_shift')
            base = {s['name']: s for s in normal['performance']['stages']}
            self.assertEqual(base[names[0]]['temporary_peak_bytes'], 16)
            self.assertFalse(base[names[0]]['in_place'])
            self.assertEqual(base[names[1]]['temporary_peak_bytes'], 0)
            self.assertTrue(base[names[1]]['in_place'])
            for path, delays in [('forward', (100, 0)), ('reverse', (0, 200))]:
                with self.subTest(direction=path):
                    delayed = execute(path, *delays)
                    for field in ('encode_ns_median', 'decode_ns_median',
                                  'encode_bytes_per_second', 'decode_bytes_per_second'):
                        self.assertEqual(delayed[field], normal[field])
                    stages = {s['name']: s for s in delayed['performance']['stages']}
                    for name, ns in zip(names, delays, strict=True):
                        self.assertEqual(stages[name]['wall_ns'] - base[name]['wall_ns'], ns)
                    p, q = delayed['performance'], normal['performance']
                    for key in ('end_to_end_ns', 'window_to_validated_delivery_ns'):
                        self.assertEqual(p[key] - q[key], sum(delays))
                    for key, ns in (('window_to_first_frame_ns', delays[0]), ('encode_window_ns_median', delays[0]),
                                    ('decode_frame_ns_median', delays[1]), ('frame_delivery_ns', 0)):
                        self.assertEqual(p[key] - q[key], ns)
                    for key, ns in zip(('encode_window_ns', 'decode_frame_ns'), delays, strict=True):
                        self.assertEqual(p['repetitions'][0][key] - q['repetitions'][0][key], ns)
                    self.assertEqual(p['repetitions'][0]['wall_ns'] - q['repetitions'][0]['wall_ns'], sum(delays))
                    self.assertEqual((root / path / 'frame.bin').read_bytes(),
                                     (root / 'normal' / 'frame.bin').read_bytes())
            output = root / 'summary.csv'
            write(root / 'normal', output)
            with output.open(newline='') as handle:
                row, = csv.DictReader(handle)
            for key in ('window_to_first_frame_ns', 'frame_delivery_ns', 'window_to_validated_delivery_ns',
                        'encode_window_ns_median', 'decode_frame_ns_median'):
                self.assertEqual(int(row[key]), normal['performance'][key])
            direct = run(ROOT, config_from_example('leats-i64', root), root / 'direct')
            self.assertEqual(direct['performance']['input_preparation'], 'direct')
            self.assertFalse(any(s['name'] in names for s in direct['performance']['stages']))
