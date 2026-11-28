import csv
import ctypes as C
import itertools
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from basebench.runner import lz4_continuation, native

from basebench.runner.execute import check, recover, run
from basebench.runner.lz4_continuation import Codec, HEADER, ENTRY, index, options

ROOT = Path(__file__).resolve().parents[2]


class Lz4ContinuationTests(unittest.TestCase):
    def test_fast_and_hc_preserve_dictionary_and_a_short_tail(self):
        prefix = bytes(range(256)) * 128
        raw = prefix + prefix[6144:6144 + 16384] * 2 + b'tail'
        codec = Codec(ROOT)
        for variant in ('fast', 'hc'):
            with self.subTest(variant=variant):
                settings = options({'variant': variant, 'prefix_bytes': len(prefix)}, len(raw))
                frame, _, _, payload = codec.encode(raw, settings)
                _, dictionary, blocks = index(frame, len(raw))
                self.assertEqual(dictionary, prefix)
                self.assertEqual([block[2] for block in blocks], [16384, 16384, 4])
                self.assertEqual(len(frame), HEADER.size + len(blocks) * ENTRY.size + len(prefix) + payload)
                self.assertEqual(codec.decode(frame, len(raw))[0], raw)
                with self.assertRaisesRegex(ValueError, 'L4C1'):
                    codec.decode(frame[:-1], len(raw))

    def test_explicit_table_serialization_and_stage_sizes(self):
        config = ROOT / 'examples/lz4-continuation.json'
        with tempfile.TemporaryDirectory() as temp:
            work = Path(temp)
            profile = check(config, ROOT)
            self.assertEqual(profile['input_representation'], 'typed-table-row-major-little-endian')
            record = run(ROOT, config, work/'run')
            recover(ROOT, work/'run', work/'values.bin')
            data = ROOT/'datasets/codec-input-fixtures-v2/uint64-4var-clean-05mb.csv'
            with data.open() as handle:
                rows = itertools.islice(csv.reader(handle), 1, 2049)
                expected = b''.join(struct.pack('<4Q', *map(int, row)) for row in rows)
            self.assertEqual((work/'values.bin').read_bytes(), expected)
            frames = work/'run/frame.bin'
            prefix = profile['prefix_bytes']
            formats = [stage['name'] for stage in record['performance']['stages']]
            payload = frames.stat().st_size - HEADER.size - 3 * ENTRY.size - prefix
            self.assertEqual((record['native_payload_bytes'], record['native_input_bytes']), (payload, len(expected) - prefix))
            self.assertIn('lz4_dictionary_initialize', formats)
            self.assertIn('lz4_dictionary_restore', formats)
            stages = {(step['name'], step['direction']): step for step in record['performance']['stages']}
            history = stages['lz4_history_save', 'forward']
            self.assertEqual(history['temporary_peak_bytes'], 2 * 65536)
            self.assertEqual(history['copied_bytes'], 2 * 16384)
            self.assertEqual(history['calls'], 6)
            self.assertEqual([sample['calls'] for sample in history['samples']], [2] * 3)
            self.assertEqual(stages['lz4_collect_payload', 'forward']['copied_bytes'], payload)
            self.assertEqual(stages['lz4_continuation_frame', 'forward']['copied_bytes'], frames.stat().st_size)
            self.assertEqual(stages['lz4_continuation_frame', 'reverse']['copied_bytes'], 0)
            self.assertEqual(stages['lz4_dictionary_restore', 'reverse']['copied_bytes'], prefix)
            self.assertEqual(stages['lz4_copy_restored_values', 'reverse']['copied_bytes'], len(expected))
            self.assertEqual(record['encode_bytes_per_second'], (len(expected) - prefix)*1e9/record['encode_ns_median'])

    def test_framing_and_dictionary_copy_are_outside_codec_timing(self):
        raw = bytes(range(256)) * 16
        settings = options({'variant': 'hc', 'prefix_bytes': 64, 'block_bytes': 257}, len(raw))
        codec = Codec(ROOT)
        pack, copy = lz4_continuation.pack, C.memmove

        def process(delay):
            clock = 0

            def read_clock():
                nonlocal clock
                clock += 10
                return clock

            def delayed(fn):
                def call(*args):
                    nonlocal clock
                    clock += delay
                    return fn(*args)
                return call

            with patch.object(native.time, 'perf_counter_ns', read_clock), \
                 patch.object(native.time, 'thread_time_ns', read_clock), \
                 patch.object(lz4_continuation, 'pack', delayed(pack)), \
                 patch.object(C, 'memmove', delayed(copy)):
                frame, encode, forward, _ = codec.encode(raw, settings)
                restored, decode, reverse, _ = codec.decode(frame, len(raw))
            return (frame, restored, encode, decode,
                    next(s.timing for s in forward if s.name == 'lz4_continuation_frame'),
                    next(s.timing for s in reverse if s.name == 'lz4_dictionary_restore'))

        first, second = process(0), process(2000)
        self.assertEqual(first[:4], second[:4])
        self.assertEqual(second[1], raw)
        for before, after in zip(first[4:], second[4:]):
            self.assertEqual(after.wall_ns - before.wall_ns, 2000)
            self.assertEqual(after.cpu_ns - before.cpu_ns, 2000)

    def test_reject_window_with_only_a_dictionary(self):
        with self.assertRaisesRegex(ValueError, 'after its dictionary'):
            options({}, 16384)
