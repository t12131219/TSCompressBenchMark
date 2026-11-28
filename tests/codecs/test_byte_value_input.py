import csv
from itertools import islice
import json
from pathlib import Path
import struct
import tempfile
import unittest

from basebench.runner.execute import BYTE_SELECTIONS, check, recover, run

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'datasets/codec-input-fixtures-v2'


class ByteValueInputTests(unittest.TestCase):
    def test_typed_table_and_raw_bytes_have_the_same_frames(self):
        with tempfile.TemporaryDirectory() as temp, (FIXTURES / 'uint64-4var-clean-05mb.csv').open() as stream:
            work = Path(temp)
            config = work / 'config.json'
            reader = csv.reader(stream)
            columns = next(reader)
            raw = work / 'input.bin'
            rows = [tuple(map(int, row)) for row in islice(reader, 17, 530)]
            raw.write_bytes(b''.join(struct.pack('<4Q', *row) for row in rows))
            with (work / 'values.txt').open('w') as handle:
                writer = csv.writer(handle, delimiter=';')
                writer.writerow(columns)
                writer.writerows(rows)
            header = b"{'descr': '<u8', 'fortran_order': False, 'shape': (513, 4), }"
            header += b' ' * (-(11 + len(header)) % 64) + b'\n'
            (work / 'values.npy').write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + raw.read_bytes())
            schema = {'layout': 'row-major', 'byte_order': 'little', 'dtype': 'uint64', 'columns': columns}

            for selection in sorted(BYTE_SELECTIONS):
                with self.subTest(selection=selection):
                    frames = []
                    for fmt in ('bytes', 'csv', 'txt', 'npy'):
                        with self.subTest(format=fmt):
                            if fmt == 'bytes':
                                source = {'source': {'path': str(raw), 'format': fmt}}
                            elif fmt == 'csv':
                                source = {'fixture': {'manifest': str(FIXTURES / 'manifest.json'),
                                                      'dataset': f'uint64-4var-clean-05mb.{fmt}'},
                                          'skip_rows': 17, 'max_rows': 513}
                            else:
                                spec = {'path': f'values.{fmt}', 'format': fmt}
                                if fmt == 'txt':
                                    spec.update(header=True, dtype='uint64')
                                else:
                                    spec['columns'] = columns
                                source = {'source': spec}
                            config.write_text(json.dumps({'selection': selection, 'input': source, 'repetitions': 2,
                                                          'params': {} if fmt == 'bytes' else {'serialization': 'row-major'}}))
                            output = work / f'{selection}-{fmt}'
                            profile = check(config, ROOT)
                            record = run(ROOT, config, output)
                            recovery = recover(ROOT, output, output / 'restored.bin')
                            self.assertEqual((output / 'restored.bin').read_bytes(), raw.read_bytes())
                            frames.append((output / 'frame.bin').read_bytes())
                            stages = {entry['name']: entry for entry in record['performance']['stages']}
                            if fmt == 'bytes':
                                self.assertEqual(recovery['input_representation'], 'byte-stream')
                                self.assertNotIn('byte_value_schema', recovery)
                                self.assertNotIn('byte_input_window_read', stages)
                            else:
                                for result in (profile, record, recovery):
                                    self.assertEqual(result['input_representation'], 'typed-table-row-major-little-endian')
                                    self.assertEqual(result['byte_value_schema'], schema)
                                stage = stages['byte_input_window_read']
                                self.assertEqual(stage['source_format'], fmt)
                                self.assertEqual(stage['output_bytes'], raw.stat().st_size)
                                self.assertEqual(stage['calls'], 1)
                                self.assertEqual(stage['reused_by'], 'all_repetitions')
                                self.assertGreater(stage['cpu_ns'], 0)
                                self.assertLessEqual(stage['wall_ns'], stages['input_prepare']['wall_ns'])
                                self.assertIn(stage['name'], stages['input_prepare']['includes'])
                    self.assertTrue(all(frame == frames[0] for frame in frames))

    def test_single_column_restores_type_and_name(self):
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            (work / 'values.csv').write_text('bytes\n256\n1025\n')
            config = work / 'config.json'
            config.write_text(json.dumps({'selection': 35, 'input': {'source': {
                'path': 'values.csv', 'format': 'csv', 'header': True, 'dtype': 'uint16'}}, 'repetitions': 1}))
            output = work / 'run'
            record = run(ROOT, config, output)
            restored = recover(ROOT, output, work / 'restored.bin')
            self.assertEqual(restored['input_representation'], 'typed-column-little-endian')
            self.assertEqual(restored['byte_value_schema'], record['byte_value_schema'])
            self.assertEqual(restored['byte_value_schema']['columns'], ['bytes'])
            self.assertEqual((work / 'restored.bin').read_bytes(), struct.pack('<HH', 256, 1025))

    def test_byte_models_train_on_the_same_typed_and_raw_windows(self):
        from basebench.runner.series import train

        with tempfile.TemporaryDirectory() as temp, (FIXTURES / 'float64-4var-clean-05mb.csv').open() as stream:
            work = Path(temp)
            config = work / 'config.json'
            reader = csv.reader(stream)
            columns = next(reader)
            values = b''.join(struct.pack('<4d', *map(float, row)) for row in islice(reader, 17, 1540))
            self.assertEqual(len(values), 1523 * 32)
            train_rows = 1023
            split = train_rows * 32
            (work / 'raw.bin').write_bytes(values[:split])
            schema = {'layout': 'row-major', 'byte_order': 'little', 'dtype': 'float64', 'columns': columns}
            typed = {'fixture': {'manifest': str(FIXTURES / 'manifest.json'), 'dataset': 'float64-4var-clean-05mb.csv'},
                     'skip_rows': 17, 'max_rows': train_rows}
            for selection, settings in ((28, {'table_log': 10}), (29, {'huffman_streams': 1}),
                                        (40, {'capacity': 1024, 'sample_bytes': 251})):
                with self.subTest(selection=selection):
                    doc = {'selection': selection, 'input': typed, 'params': {'serialization': 'row-major'},
                           'training': settings}
                    config.write_text(json.dumps(doc))
                    typed_run = train(ROOT, config, work / f'{selection}-typed')
                    raw_doc = {**doc, 'input': {'source': {'path': 'raw.bin', 'format': 'bytes'}}, 'params': {}}
                    config.write_text(json.dumps(raw_doc))
                    raw_run = train(ROOT, config, work / f'{selection}-raw')
                    model = Path(typed_run['model'])
                    self.assertEqual(model.read_bytes(), Path(raw_run['model']).read_bytes())
                    self.assertEqual(typed_run['byte_value_schema'], schema)
                    self.assertNotIn('byte_value_schema', raw_run)
                    stages = {stage['name']: stage for stage in typed_run['performance']['stages']}
                    self.assertIn('byte_input_window_read', stages['input_prepare']['includes'])
                    self.assertEqual(stages['byte_input_window_read']['output_bytes'], split)
                    self.assertNotIn('reused_by', stages['byte_input_window_read'])
                    self.assertEqual(stages['dictionary_fit']['input_bytes'], split)
                    model_size = model.stat().st_size
                    self.assertEqual(stages['dictionary_copy_output']['copied_bytes'], model_size)
                    self.assertEqual(stages['dictionary_write']['output_bytes'], model_size)
                    self.assertGreater(stages['dictionary_fit']['cpu_ns'], 0)
                    if selection == 40:
                        prepare = stages['dictionary_prepare_samples']
                        sizes = ((split + 250) // 251) * struct.calcsize('P')
                        self.assertEqual(prepare['output_bytes'], sizes)
                        self.assertEqual(prepare['temporary_peak_bytes'], sizes + 1024)
                        self.assertEqual(prepare['copied_bytes'], 0)
                    else:
                        self.assertEqual(stages['dictionary_serialize']['output_bytes'], model_size)
                        self.assertGreaterEqual(stages['dictionary_serialize']['allocated_bytes'], model_size)
                    params = dict(doc['params'])
                    if selection == 40:
                        params['operation'] = 'stream'
                    config.write_text(json.dumps({'selection': selection, 'params': params, 'repetitions': 1,
                                                   'input': dict(typed, skip_rows=17+train_rows, max_rows=500)}))
                    output = work / f'{selection}-encoded'
                    run(ROOT, config, output, model=model)
                    model.unlink()
                    recover(ROOT, output, work / 'restored.bin')
                    self.assertEqual((work / 'restored.bin').read_bytes(), values[split:])

    def test_byte_training_rejects_incompatible_options(self):
        from basebench.runner.series import train

        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            config = work / 'config.json'
            doc = json.loads((ROOT / 'examples/fse-u16-symbols.json').read_text())
            source = doc['input']['source']
            source['path'] = str((ROOT / 'examples' / source['path']).resolve())
            config.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'symbols16 builds its coding table during compression'):
                train(ROOT, config, work / 'model')
            for selection in (28, 29, 40):
                doc['selection'] = selection
                doc['params'] = {}
                doc['training'] = {'table_lgo': 10}
                config.write_text(json.dumps(doc))
                with self.subTest(selection=selection), self.assertRaisesRegex(ValueError, 'training parameters: table_lgo'):
                    train(ROOT, config, work / 'model')
            self.assertFalse((work / 'model').exists())
