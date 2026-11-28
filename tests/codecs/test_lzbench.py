import ctypes as C
import unittest
from pathlib import Path

from unittest.mock import patch

from basebench.runner import native
from basebench.runner.lzbench import Blocks, CODECS, MAX_BLOCK, buffer_stages, decode, encode

ROOT = Path(__file__).resolve().parents[2]


class LzbenchTests(unittest.TestCase):
    def test_selected_native_codecs_round_trip_block_boundaries(self):
        raw = (bytes(range(256)) * 257) + b"tail"
        for selection in CODECS:
            with self.subTest(selection=selection):
                frame, lengths, _ = encode(raw, ROOT, selection)
                self.assertEqual(decode(frame, ROOT, selection, tuple(lengths), len(raw)), raw)

    def test_saved_frame_can_be_recovered_in_a_separate_call(self):
        raw = b"time-series-input" * 9000
        for selection in CODECS:
            with self.subTest(selection=selection):
                frame, lengths, _ = encode(raw, ROOT, selection)
                self.assertEqual(sum(lengths), len(frame))
                self.assertEqual(decode(frame, ROOT, selection, tuple(lengths), len(raw)), raw)

    def test_block_buffers_are_measured_outside_codec(self):
        raw = bytes(range(256)) * 257
        codec = Blocks(ROOT, '35')
        allocate = C.create_string_buffer

        def process(delay):
            clock = 0

            def tick():
                nonlocal clock
                clock += 10
                return clock

            def buffer(capacity):
                nonlocal clock
                clock += delay
                return allocate(capacity)

            with patch.object(C, 'create_string_buffer', buffer), \
                 patch.object(native.time, 'perf_counter_ns', tick), \
                 patch.object(native.time, 'thread_time_ns', tick):
                forward, reverse = [], []
                frame, lengths, enc = codec.encode(raw, stages=forward)
                restored, dec = codec.decode(frame, lengths, len(raw), stages=reverse)
                return (frame, restored, enc, dec,
                        {x['name']: x for x in buffer_stages('forward', [forward])},
                        {x['name']: x for x in buffer_stages('reverse', [reverse])})

        first, second = process(0), process(2000)
        self.assertEqual(first[:4], second[:4])
        self.assertEqual(second[1], raw)
        for before, after in zip(first[4:], second[4:]):
            a, b = (steps['byte_block_output_buffer'] for steps in (before, after))
            self.assertEqual(b['wall_ns'] - a['wall_ns'], 2000)
            self.assertEqual(b['cpu_ns'] - a['cpu_ns'], 2000)
        forward, reverse = second[4:]
        self.assertEqual(forward['byte_block_copy_output']['calls'], 2)
        self.assertEqual(forward['byte_block_join']['copied_bytes'], len(second[0]))
        self.assertEqual(reverse['byte_block_output_buffer']['allocated_bytes'], len(raw))
        self.assertEqual(reverse['byte_block_copy_output']['copied_bytes'], len(raw))
        self.assertNotIn('byte_block_join', reverse)

    def test_single_block_uses_the_first_output_directly(self):
        stages = []
        codec = Blocks(ROOT, '35')
        frame, lengths, _ = codec.encode(b'ABCD' * 20, stages=stages)
        self.assertEqual(lengths, (len(frame),))
        self.assertNotIn('byte_block_join', {s.name for s in stages})
        with self.assertRaisesRegex(ValueError, 'invalid lzbench frame block lengths'):
            codec.decode(frame, (len(frame) + 1, -1), MAX_BLOCK + 1)


if __name__ == "__main__":
    unittest.main()
