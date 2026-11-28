import struct
import unittest
from pathlib import Path
from basebench.runner.entropy import BLOCK, CODECS, Entropy, decode, encode, frame_stages, options, table_stages
ROOT=Path(__file__).resolve().parents[2]
class EntropyTests(unittest.TestCase):
    def test_native_entropy_round_trip(self):
        raw=(bytes(range(256))*500)+b"tail"
        for selection in CODECS:
            with self.subTest(selection=selection):
                frame,_=encode(raw,ROOT,selection)
                self.assertEqual(decode(frame,ROOT,selection),raw)

    def test_fec1_reports_native_payload_and_container_operations(self):
        raw = b'abaa' * (BLOCK // 4) + b'z' * BLOCK + b'abc'
        codec = Entropy(ROOT)
        setup = options('30', {}, raw)
        forward, reverse = [], []
        wire, _ = codec.timed_encode('30', raw, setup, stages=forward)
        restored, _ = codec.timed_decode('30', wire, stages=reverse)
        self.assertEqual(restored, raw)
        payload = len(wire) - 24 - 3 * 13
        for direction, rounds, copied in (('forward', forward, len(wire)), ('reverse', reverse, len(raw))):
            self.assertEqual(rounds[0][0].blocks, 3)
            self.assertEqual(rounds[0][0].payload_bytes, payload)
            stages = {s['name']: s for s in frame_stages(direction, rounds)}
            frame = stages['entropy_frame']
            self.assertEqual(frame['scope'], 'framing')
            self.assertGreater(frame['cpu_ns'], 0)
            self.assertEqual(frame['copied_bytes'], payload if direction == 'forward' else 0)
            self.assertEqual(stages['entropy_copy_output']['copied_bytes'], copied)
        with self.assertRaisesRegex(RuntimeError, 'native entropy operation'):
            codec.decode('30', wire[:33] + bytes([wire[33] ^ 1]) + wire[34:])

    def test_huff_block_streams_and_block_modes(self):
        codec = Entropy(ROOT)
        raw = (b'abbbaaaabaaaaaaaa' * BLOCK)[:BLOCK] + b'Z' * BLOCK + bytes(range(8))
        for streams, first_mode in ((1, 3), (4, 2)):
            with self.subTest(streams=streams):
                setup = options('29', {'huffman_streams': streams}, raw)
                frame = codec.encode('29', raw, setup)
                modes, offset = [], 24
                while offset < len(frame):
                    mode, _, count = struct.unpack_from('<BII', frame, offset)
                    modes.append(mode)
                    offset += 13 + count
                self.assertEqual(modes, [first_mode, 1, 0])
                self.assertEqual(codec.decode('29', frame), raw)
                if streams == 4:
                    self.assertEqual(frame, codec.encode('29', raw))

    def test_huff_block_stream_option_is_specific_to_huff(self):
        for selection, streams in (('28', 1), ('30', 4), ('29', 2)):
            with self.subTest(selection=selection, streams=streams):
                with self.assertRaisesRegex(ValueError, 'Huff'):
                    options(selection, {'huffman_streams': streams}, b'abc')


    def test_zlibh_keeps_expanded_native_payload(self):
        codec = Entropy(ROOT)
        for size, expected in ((16, 17), (32, 32)):
            with self.subTest(size=size):
                raw = bytes(range(size))
                frame = codec.encode('30', raw)
                self.assertEqual(struct.unpack_from('<BII', frame, 24), (2, size, expected))
                self.assertEqual(codec.decode('30', frame), raw)
        for params in ({'max_symbol': 255}, {'table_log': 0}):
            with self.assertRaisesRegex(ValueError, 'ZLIBH'):
                options('30', params, b'abc')

    def test_zero_max_symbol_uses_native_alphabet(self):
        root = Path(__file__).resolve().parents[2]
        codec = Entropy(root)
        byte_values = (bytes([4, 4, 255, 128]) * 2048)
        word_values = struct.pack('<4H', 3, 3, 286, 256) * 2048
        for selection, dtype, raw, params in (
            ('28', None, byte_values, {}), ('29', None, byte_values, {'huffman_streams': 1}),
            ('29', None, byte_values, {'huffman_streams': 4}),
            ('28', 'uint16', word_values, {'operation': 'symbols16'}),
        ):
            with self.subTest(selection=selection, dtype=dtype, params=params):
                zero = options(selection, {**params, 'max_symbol': 0}, raw, dtype)
                full = options(selection, params, raw, dtype)
                payload = codec.timed_encode(selection, raw, zero)[0]
                self.assertEqual(payload, codec.timed_encode(selection, raw, full)[0])
                self.assertEqual(codec.decode(selection, payload), raw)
        with self.assertRaisesRegex(ValueError, 'exceeds max_symbol'):
            options('28', {'operation': 'symbols16', 'max_symbol': 0}, struct.pack('<H', 287), 'uint16')

    def test_block_encoding_adjusts_low_table_logs_to_fit_symbols(self):
        codec = Entropy(ROOT)
        byte_values = bytes([0, 0, 128, 255]) * 2048
        word_values = struct.pack('<4H', 0, 0, 256, 286) * 2048
        for selection, dtype, raw, params, mode in (
            ('28', None, byte_values, {}, 2),
            ('28', 'uint16', word_values, {'operation': 'symbols16'}, 2),
            ('29', None, byte_values, {'huffman_streams': 1}, 3),
            ('29', None, byte_values, {'huffman_streams': 4}, 2),
        ):
            def encode_at(log, alphabet):
                setup = options(selection, {**params, 'table_log': log, 'max_symbol': alphabet}, raw, dtype)
                return codec.encode(selection, raw, setup)

            expected = encode_at(5, 286 if dtype else 255)
            self.assertEqual(expected[24], mode)
            for log in range(1, 5):
                with self.subTest(selection=selection, params=params, log=log):
                    frame = encode_at(log, 0)
                    self.assertEqual(frame, expected)
                    self.assertEqual(codec.decode(selection, frame), raw)

    def test_fse_uint16_native_blocks(self):
        codec = Entropy(ROOT)
        words = BLOCK // 2
        raw = struct.pack(f'<{words}H', *(1 if i % 7 else 286 for i in range(words)))
        raw += struct.pack('<H', 275) * words + struct.pack('<H', 280)
        info = options('28', {'operation': 'symbols16'}, raw, 'uint16')
        frame = codec.encode('28', raw, info)
        self.assertEqual(frame[:5], b'FEC1\x04')
        self.assertEqual(frame[24], 2)
        offset = 37 + struct.unpack_from('<I', frame, 29)[0]
        self.assertEqual(struct.unpack_from('<BII', frame, offset), (1, BLOCK, 2))
        self.assertEqual(frame[offset+13:offset+15], struct.pack('<H', 275))
        self.assertEqual(struct.unpack_from('<BII', frame, offset+15), (0, 2, 2))
        self.assertEqual(codec.decode('28', frame), raw)
        for dtype, values in [('int16', raw), ('uint16', struct.pack('<H', 287))]:
            with self.subTest(dtype=dtype):
                with self.assertRaisesRegex(ValueError, 'uint16'):
                    options('28', {'operation': 'symbols16'}, values, dtype)


class TrainedEntropyTests(unittest.TestCase):
    def test_uniform_huff_table_uses_raw_blocks(self):
        from basebench.runner.entropy import Entropy
        codec = Entropy(ROOT)
        uniform = bytes(range(256)) * 128
        values = b'Z'*32768 + b'\0'
        for streams in (1, 4):
            with self.subTest(streams=streams):
                model, _ = codec.train('29', uniform, {'huffman_streams': streams})
                self.assertEqual(model, b'ETB1' + bytes((2, 8, streams, 0)))
                encoded, *_ = codec.apply_table('29', model, values, True)
                self.assertEqual(encoded[0], 0)
                self.assertEqual(encoded[32768+9], 0)
                self.assertEqual(len(encoded), len(values)+18)
                self.assertEqual(codec.apply_table('29', model, encoded, False)[0], values)

    def test_table_blocks_separate_framing_capacity_from_payload(self):
        codec = Entropy(ROOT)
        raw = b'acac' * (BLOCK // 4) + b'aca'
        model, _ = codec.train('29', raw[:BLOCK], {'huffman_streams': 1})
        forward, reverse = [], []
        payload, *_ = codec.apply_table('29', model, raw, True, stages=forward)
        output, *_ = codec.apply_table('29', model, payload, False, stages=reverse)
        self.assertEqual(output, raw)
        self.assertEqual(forward[0].payload, len(payload) - 18)
        self.assertEqual(reverse[0].payload, forward[0].payload)
        self.assertEqual((reverse[0].allocated, reverse[0].peak), (len(raw), BLOCK))
        self.assertGreater(forward[0].allocated, forward[0].peak)
        for direction, rounds in (('forward', forward), ('reverse', reverse)):
            stages = {s['name']: s for s in table_stages(direction, rounds)}
            self.assertEqual(stages['entropy_table_blocks']['calls'], 2)
            self.assertEqual(stages['entropy_table_blocks']['scope'], 'framing')
            self.assertEqual(stages['entropy_copy_output']['calls'], 2)
            self.assertEqual(stages['entropy_join_output']['copied_bytes'], rounds[0].output)

    def test_sparse_tables_reject_unobserved_symbols(self):
        from basebench.inputs.assessment import SourceInputReject
        codec = Entropy(ROOT)
        training = b'0000011111' * 512 + b'9'
        data = b'01000' * 1024 + b'9'
        for selection, log in (('28', 8), ('29', 2)):
            with self.subTest(selection=selection):
                model, _ = codec.train(selection, training, {'table_log': log})
                payload, *_ = codec.apply_table(selection, model, data, True)
                self.assertEqual(payload[0], 1)
                self.assertEqual(codec.apply_table(selection, model, payload, False)[0], data)
                for byte in b'2z':
                    with self.assertRaisesRegex(SourceInputReject, 'absent from'):
                        codec.apply_table(selection, model, data + bytes([byte]), True)
                with self.assertRaises(SourceInputReject):
                    codec.train(selection, b'0'*32, {})

    def test_trained_tables_encode_skewed_values(self):
        from basebench.runner.entropy import Entropy
        codec = Entropy(ROOT)
        values = b'abbbaaaabaaaaaaaa' * 2048 + b'b'
        for selection, params in (('28', {}), ('29', {'huffman_streams': 1}), ('29', {'huffman_streams': 4})):
            with self.subTest(selection=selection, params=params):
                model, _ = codec.train(selection, values[:32768], params)
                encoded, *_ = codec.apply_table(selection, model, values, True)
                self.assertEqual(encoded[0], 1)
                self.assertEqual(codec.apply_table(selection, model, encoded, False)[0], values)

if __name__ == '__main__':
    unittest.main()
