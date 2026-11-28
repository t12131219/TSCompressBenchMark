import pickletools
import struct
import unittest
import zlib

from basebench.runner import apca_payload


class ApcaPayloadTests(unittest.TestCase):
    def test_binary64_model_and_residuals_round_trip(self):
        weights = (0.25, -10., 10.)
        for residuals, bias, scalar in (([-0.], 0., False), ([1., -0.] * 1000 + [2.], -0., True)):
            with self.subTest(rows=len(residuals), scalar=scalar):
                frame = apca_payload.encode(residuals, weights, bias, scalar_bias=scalar)
                actual_residuals, actual_weights, actual_bias, actual_scalar = apca_payload.decode(
                    frame, len(residuals), len(weights))
                self.assertEqual(struct.pack(f'<{len(residuals)}d', *actual_residuals),
                                 struct.pack(f'<{len(residuals)}d', *residuals))
                self.assertEqual(actual_weights, weights)
                self.assertEqual(struct.pack('<d', actual_bias), struct.pack('<d', bias))
                self.assertEqual(actual_scalar, scalar)
                ops = [op.name for op, _, _ in pickletools.genops(zlib.decompress(frame))]
                self.assertEqual(ops.count('APPENDS'), 3 if scalar else 0)
                self.assertEqual(ops.count('APPEND'), 0 if scalar else 1)
                with self.assertRaisesRegex(ValueError, 'rows and window'):
                    apca_payload.decode(frame, len(residuals), len(weights) + 1)
