import struct
import unittest
from pathlib import Path
from basebench.runner import tsx

ROOT = Path(__file__).resolve().parents[2]


class TsxTests(unittest.TestCase):
    def _values(self, rows, columns):
        return struct.pack("<" + "d" * (rows * columns), *[
            (row + 1) * (column + 1) / 17.0
            for row in range(rows) for column in range(columns)
        ])

    def test_single_and_multivariate_round_trip(self):
        for rows, columns in ((1, 1), (3, 4), (129, 2)):
            raw = self._values(rows, columns)
            with self.subTest(rows=rows, columns=columns):
                timestamps = struct.pack(f"<{rows}q", *(1_700_000_000_000 + i * 1000 for i in range(rows)))
                frame = tsx.encode(raw, timestamps, ROOT, rows, columns)
                self.assertEqual(tsx.decode(frame, ROOT, rows, columns), (raw, timestamps))

    def test_wide_frame_uses_native_column_count(self):
        rows = 3
        timestamps = struct.pack("<3q", 1000, 2000, 3000)
        for columns, inline in ((255, 255), (256, 0), (300, 0)):
            with self.subTest(columns=columns):
                raw = self._values(rows, columns)
                self.assertEqual(tsx.options({}, columns, timestamps)["columns"], columns)
                frame = tsx.encode(raw, timestamps, ROOT, rows, columns)
                self.assertEqual(tsx.HEADER.unpack_from(frame), (b"TSX2", 1, 127, inline, rows))
                self.assertEqual(tsx.decode(frame, ROOT, rows, columns), (raw, timestamps))
                mutated = bytearray(frame)
                struct.pack_into("<Q", mutated, tsx.HEADER.size + 8, columns - 1)
                with self.assertRaisesRegex(ValueError, "native payload dimensions differ"):
                    tsx.decode(bytes(mutated), ROOT, rows, columns)

    def test_requires_author_input(self):
        with self.assertRaisesRegex(ValueError, "requires one timestamp"):
            tsx.options({}, 1, None)
        with self.assertRaisesRegex(ValueError, "window must be an integer in"):
            tsx.options({"window": 64}, 1, struct.pack("<q", 1_000))

    def test_timestamp_round_trip(self):
        rows, columns = 130, 4
        raw = self._values(rows, columns)
        timestamps = struct.pack("<" + "q" * rows, *[1_700_000_000_000 + i * 1000 for i in range(rows)])
        frame = tsx.encode(raw, timestamps, ROOT, rows, columns)
        self.assertEqual(tsx.decode(frame, ROOT, rows, columns), (raw, timestamps))

    def test_first_delta_wire_boundaries(self):
        codec = tsx.Tsx(ROOT)
        values = struct.pack("<d", -0.0)
        seconds = 2**32 - 1
        timestamps = struct.pack("<q", seconds * 1000)
        for delta in (0, 16382, 16384, 2**32 - 1):
            with self.subTest(delta=delta):
                start = seconds - delta
                frame, _, _ = codec.encode(values, timestamps, 1, 1, start)
                payload = frame[tsx.HEADER.size:]
                self.assertEqual(struct.unpack_from("<Q", payload, 40)[0], start)
                self.assertEqual(struct.unpack_from("<Q", payload, 48)[0] >> 32, delta)
                self.assertEqual(tsx.decode(frame, ROOT, 1, 1), (values, timestamps))
        for delta in (-1, 16383, 2**32):
            with self.subTest(delta=delta):
                with self.assertRaisesRegex(RuntimeError, r"TSXor encode failed \(-4\)"):
                    codec.encode(values, timestamps, 1, 1, seconds - delta)

    def test_rejects_truncated_header(self):
        with self.assertRaises(ValueError):
            tsx.decode(b"TSX1" + b"\0" * 10, ROOT, 1, 1)


if __name__ == "__main__":
    unittest.main()
