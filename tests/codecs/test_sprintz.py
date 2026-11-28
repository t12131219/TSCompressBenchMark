import csv
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from basebench.runner import sprintz

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / 'datasets/codec-input-fixtures-v2'


class SprintzTests(unittest.TestCase):
    def setUp(self):
        self.codec = sprintz.Sprintz(ROOT)

    def test_unsigned_value_patterns(self):
        for selection in sprintz.CODECS:
            for dtype, rows, columns, path in (
                ('uint8', 17, 4, 'lowdim'), ('uint8', 9, 1, 'generic'),
                ('uint16', 513, 4, 'generic'), ('uint16', 33, 2, 'lowdim'),
                ('uint16', 8193, 4, 'auto'),
            ):
                with self.subTest(selection=selection, dtype=dtype, path=path):
                    path = "auto" if selection in ("20", "21") else path
                    width = sprintz.WIDTHS[dtype]
                    mask = (1 << width) - 1
                    raw = b''.join(((i * 104729 + i // 3) & mask).to_bytes(width // 8, 'little')
                                   for i in range(rows * columns))
                    stages = []
                    frame, encode_wall, encode_cpu, payload = self.codec.encode(
                        raw, dtype, rows, columns, selection, path, stages=stages)
                    decoded = self.codec.decode(frame, dtype, rows, columns, selection, path)
                    self.assertEqual(decoded.data, raw)
                    self.assertTrue(all(ns > 0 for ns in (encode_wall, encode_cpu, decoded.timing.wall_ns, decoded.timing.cpu_ns)))
                    name, timing, before, after, allocated = stages[0]
                    self.assertEqual((name, before, after, allocated),
                                     ('sprintz_copy_native_encoded_blocks', payload, payload, 0))
                    self.assertGreater(timing.cpu_ns, 0)
                    self.assertGreater(decoded.native_copy.cpu_ns, 0)
                    step = sprintz.block_rows(width, columns)
                    self.assertEqual(len(frame), payload + sprintz.HEADER.size + 4 * ((rows + step - 1) // step))

    def test_lowdim_rejects_incompatible_shape(self):
        with self.assertRaisesRegex(ValueError, 'at most 2 columns'):
            sprintz.options('uint16', 4, {'path': 'lowdim'})

    def test_fixture_and_new_process_recovery(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            config = work / 'sprintz.json'
            name = 'uint16-4var-clean-05mb.csv'
            config.write_text(json.dumps({'selection': 21, 'repetitions': 2, 'input': {
                'fixture': {'manifest': str(FIXTURES / 'manifest.json'), 'dataset': name},
                'skip_rows': 3, 'max_rows': 8193}}))
            def cli(*args):
                output = subprocess.check_output([sys.executable, '-B', '-m', 'basebench', *map(str, args)], cwd=ROOT)
                return json.loads(output)
            info = cli('check', '--config', config)
            self.assertEqual(info['shape'], [8193, 4])
            self.assertEqual(info['packing'], 'generic')
            record = cli('run', '--config', config, '--output', work / 'result')
            recovery = cli('recover', '--run', work / 'result', '--output', work / 'raw.bin')
            with (FIXTURES / name).open(newline='') as handle:
                reader = csv.reader(handle)
                for _ in range(4):
                    next(reader)
                raw = b''.join(struct.pack('<4H', *map(int, next(reader))) for _ in range(8193))
            self.assertEqual((work / 'raw.bin').read_bytes(), raw)
            self.assertEqual(record['value_bytes'], len(raw))
            self.assertTrue(record['recovery_exact'])
            encode = next(stage for stage in record['performance']['stages'] if stage['name'] == 'codec_encode')
            self.assertEqual(record['native_payload_bytes'], encode['output_bytes'])
            self.assertEqual(encode['calls'], 4)
            reverse = recovery['performance']['stages']
            frame, workspace, prepare, native, native_copy, copied, joined = reverse
            self.assertEqual([s['name'] for s in reverse],
                             ['sprintz_frame_unpack', 'sprintz_allocate_workspace', 'sprintz_prepare_block_input',
                              'codec_decode', 'sprintz_copy_native_decoded_blocks', 'sprintz_copy_blocks',
                              'sprintz_join_blocks'])
            self.assertEqual((workspace['calls'], workspace['allocated_bytes'], workspace['temporary_peak_bytes']),
                             (2, 2 * 3 * 524288, 3 * 524288))
            self.assertEqual((prepare['calls'], prepare['copied_bytes'], prepare['allocated_bytes']),
                             (2, record['native_payload_bytes'], 0))
            self.assertEqual((frame['scope'], frame['input_bytes'], frame['output_bytes']),
                             ('framing', record['payload_bytes'], record['native_payload_bytes']))
            self.assertEqual((frame['temporary_peak_bytes'], frame['allocated_bytes'], frame['copied_bytes']),
                             (0, 0, 0))
            self.assertEqual((native['blocks'], native['output_buffer_peak_bytes'], native['output_bytes']),
                             (2, 65536, len(raw)))
            self.assertEqual([s['copied_bytes'] for s in (native_copy, copied, joined)], [len(raw)] * 3)
            self.assertEqual((native_copy['calls'], native_copy['allocated_bytes'],
                              native_copy['temporary_peak_bytes']), (2, 0, 0))
            run_stages = {s['name']: s for s in record['performance']['stages']}
            self.assertEqual(run_stages['sprintz_join_blocks']['calls'], 2)
            payload_bytes = record['native_payload_bytes']
            frame_bytes = record['payload_bytes']
            for name, byte_count in (('sprintz_copy_native_encoded_blocks', payload_bytes),
                                     ('sprintz_copy_native_decoded_blocks', len(raw))):
                copy = run_stages[name]
                self.assertEqual((copy['calls'], copy['copied_bytes'], copy['allocated_bytes']),
                                 (4, byte_count, 0))
                self.assertEqual([s['calls'] for s in copy['samples']], [2, 2])
                self.assertGreater(copy['wall_ns'], 0)
                self.assertGreater(copy['cpu_ns'], 0)
            for direction, input_size in (('forward', len(raw)), ('reverse', payload_bytes)):
                stages = {s['name']: s for s in record['performance']['stages'] if s['direction'] == direction}
                workspace = stages['sprintz_allocate_workspace']
                prepare = stages['sprintz_prepare_block_input']
                self.assertEqual((workspace['calls'], workspace['allocated_bytes'], workspace['temporary_peak_bytes']),
                                 (4, 2 * 3 * 524288, 3 * 524288))
                self.assertEqual((prepare['calls'], prepare['copied_bytes'], prepare['allocated_bytes']),
                                 (4, input_size, 0))
                self.assertGreater(workspace['cpu_ns'], 0)
                self.assertGreater(prepare['cpu_ns'], 0)
            exported = run_stages['sprintz_copy_encoded_blocks']
            self.assertEqual((exported['scope'], exported['copied_bytes']), ('framing', payload_bytes))
            packed = run_stages['sprintz_frame_pack']
            self.assertEqual((packed['input_bytes'], packed['copied_bytes'], packed['allocated_bytes']),
                             (payload_bytes, frame_bytes, 2 * frame_bytes - payload_bytes))


    def test_native_query_reports_each_message_and_excludes_literal_tail(self):
        for dtype, columns, word in (('uint8', 5, 'B'), ('uint16', 4, 'H')):
            width = sprintz.WIDTHS[dtype]
            row = struct.Struct('<' + word * columns)
            block_rows = sprintz.block_rows(width, columns)
            rows = block_rows + 1
            raw = row.pack(*([3] * columns)) * block_rows + row.pack(*([99] * columns))
            for selection in ('18', '19'):
                with self.subTest(dtype=dtype, selection=selection):
                    frame, *_ = self.codec.encode(raw, dtype, rows, columns, selection, 'generic')
                    result = self.codec.query(frame, dtype, rows, columns, selection, 'generic')
                    self.assertEqual(result['calls'], 2)
                    first, last = result['messages']
                    self.assertEqual(first['rows'], block_rows)
                    self.assertEqual(first['max'], [3] * columns)
                    self.assertEqual(last, {'rows': 1, 'sum': [0] * columns, 'max': [0] * columns})
                    workspace, copy = result['stages']
                    self.assertEqual(workspace['calls'], 2)
                    self.assertEqual(copy['copied_bytes'], 2 * columns * 8)
                    self.assertEqual(self.codec.decode(frame, dtype, rows, columns, selection, 'generic').data, raw)

    def test_lowdim_uint16_preserves_odd_native_length(self):
        rows = 8193
        with (FIXTURES / 'uint16-1var-clean-05mb.csv').open(newline='') as handle:
            reader = csv.reader(handle)
            for _ in range(18):
                next(reader)
            raw = b''.join(struct.pack('<H', int(next(reader)[0])) for _ in range(rows))
        for selection in ('18', '19'):
            with self.subTest(selection=selection):
                frame, _, _, payload_bytes = self.codec.encode(raw, 'uint16', rows, 1, selection, 'lowdim')
                self.assertEqual(payload_bytes % 2, 1)
                self.assertEqual(frame[-1], raw[-1])
                decoded = self.codec.decode(frame, 'uint16', rows, 1, selection, 'lowdim')
                self.assertEqual(decoded.data, raw)

    def test_extended_messages(self):
        row = struct.pack("<4H", 65535, 40, 42000, 5)
        rows = 65540
        for selection in sprintz.CODECS:
            with self.subTest(selection=selection):
                raw = row * rows + row
                frame, _, _, payload = self.codec.encode(raw, "uint16", rows + 1, 4,
                                                         selection, "auto", rows * len(row))
                self.assertEqual(frame[:4], b"SFB3")
                self.assertEqual(len(frame) - payload, sprintz.HEADER.size + 4 + 8)
                decoded = self.codec.decode(frame, "uint16", rows + 1, 4, selection, "auto")
                self.assertEqual(decoded.data, raw)
                self.assertEqual(decoded.blocks, 2)
                self.assertGreater(decoded.native_copy.cpu_ns, 0)
                peak = 3 * (rows * len(row) * 8 + 8192)
                self.assertEqual(decoded.preparation.workspace_peak, peak)
                self.assertEqual(decoded.preparation.workspace_total, peak + 3 * 524288)
                self.assertEqual(decoded.preparation.input_bytes, payload)

    def test_extended_message_limits(self):
        for limit in (sprintz.BLOCK_BYTES - 1, sprintz.MAX_MESSAGE_BYTES + 1):
            with self.assertRaisesRegex(ValueError, "message_bytes must be an integer"):
                sprintz.options("uint8", 4, {"message_bytes": limit})
        with self.assertRaisesRegex(ValueError, "require path: auto"):
            sprintz.options("uint8", 4, {"message_bytes": 131072, "path": "generic"})
        import random
        raw = random.Random(91).randbytes(180000)
        for selection in ("20", "21"):
            with self.assertRaisesRegex(ValueError, "Huff0 intermediate exceeds 128 KiB"):
                self.codec.encode(raw, "uint8", 45000, 4, selection, "auto", len(raw))

    def test_query_validation(self):
        with self.assertRaisesRegex(ValueError, 'requires generic packing'):
            sprintz.options('uint8', 1, {'native_query': True}, '18')
        with self.assertRaisesRegex(ValueError, 'requires uint8 or uint16 input values'):
            sprintz.options('int8', 5, {'native_query': True}, '19')
        for selection in ('20', '21'):
            with self.assertRaisesRegex(ValueError, 'available for selections 18 and 19'):
                sprintz.options('uint16', 4, {'native_query': True}, selection)

    def test_huff0_uses_author_dispatch(self):
        for selection in ('20', '21'):
            for path in ('generic', 'lowdim'):
                with self.assertRaisesRegex(ValueError, 'requires path: auto'):
                    sprintz.options('uint16', 1, {'path': path}, selection)
