import json
import struct
from tempfile import TemporaryDirectory
import unittest
from pathlib import Path
from basebench.runner import pcodec
from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


class PcodecTests(unittest.TestCase):
    def setUp(self):
        self.codec = pcodec.Pcodec(ROOT)

    def test_npy_floating_words_through_public_routes(self):
        for width, code, inf, quiet in ((16, 'H', 0x7c00, 0x0200), (32, 'I', 0x7f800000, 0x00400000),
                                        (64, 'Q', 0x7ff0000000000000, 0x0008000000000000)):
            sign = 1 << (width - 1)
            pattern = (0, sign, 1, sign | 1, inf, sign | inf, inf | quiet, sign | inf | quiet | 42, inf | 1)
            words = (pattern * 15)[:129]
            raw = struct.pack(f'<129{code}', *words)
            with TemporaryDirectory() as temp:
                root = Path(temp)
                header = repr(dict(descr=f'<f{width // 8}', shape=(129,), fortran_order=False)).encode()
                header += b' ' * (-(len(header) + 11) % 64) + b'\n'
                name = 'words.npy'
                (root / name).write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + raw)
                for route in ('standalone', 'dict', 'wrapped', 'conv1') if width < 64 else ('standalone', 'dict', 'wrapped'):
                    with self.subTest(width=width, route=route):
                        cfg = root / 'config.json'
                        params = {'route': route}
                        if route == 'wrapped':
                            params['page_rows'] = 43
                        cfg.write_text(json.dumps({'selection': 11, 'repetitions': 1, 'params': params, 'input': {
                            'source': {'path': name, 'format': 'npy', 'missing': {'kind': 'nan'}}}}))
                        self.assertEqual(check(cfg, ROOT)['dtype'], f'float{width}')
                        output = root / route
                        self.assertTrue(run(ROOT, cfg, output)['recovery_exact'])
                        restored = root / f'{route}.bin'
                        recover(ROOT, output, restored)
                        self.assertEqual(restored.read_bytes(), raw)

    def test_native_types_round_trip(self):
        cases = {
            "int8": bytes((0, 127, 128, 255)) * 301,
            "uint8": bytes((0, 1, 254, 255)) * 301,
            "int16": struct.pack("<hhhh", -32768, -1, 0, 32767) * 301,
            "uint16": struct.pack("<HHHH", 0, 1, 65534, 65535) * 301,
            "float16": struct.pack("<HHHHHH", 0, 0x8000, 1, 0x7bff, 0x7c00, 0x7e01) * 301,
            "int32": (b"\x00\x00\x00\x00\xff\xff\xff\xff" * 301),
            "uint64": (b"\x01\x00\x00\x00\x00\x00\x00\x00" * 301),
            "float32": (b"\x00\x00\x80?" * 301),
            "float64": (b"\x00\x00\x00\x00\x00\x00\xf0?" * 301),
        }
        for dtype, raw in cases.items():
            with self.subTest(dtype=dtype):
                width = pcodec.WIDTHS[dtype]
                rows = len(raw) // width
                encoded = self.codec.encode(raw, dtype, rows, enable_8_bit=width == 1)
                decoded = self.codec.decode(encoded.data, dtype, rows)
                self.assertEqual(decoded.data, raw)
                self.assertGreater(encoded.timing.wall_ns, 0)
                self.assertGreater(decoded.timing.wall_ns, 0)
                self.assertEqual(encoded.data[:4], b"PCF1")

    def test_8_bit_requires_explicit_enable_and_level_is_recorded(self):
        from basebench.inputs.assessment import SourceInputReject

        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "values.csv").write_text("v\n-128\n127\n0\n")
            cfg = root / "config.json"
            doc = {"selection": 11, "input": {"source": {"path": "values.csv", "format": "csv",
                    "header": True, "dtype": "int8"}}, "repetitions": 1}
            for route in ("standalone", "dict", "conv1", "wrapped"):
                with self.subTest(route=route):
                    doc["params"] = {"route": route, "compression_level": 0}
                    cfg.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(SourceInputReject, "enable_8_bit"):
                        check(cfg, ROOT)
                    doc["params"]["enable_8_bit"] = True
                    cfg.write_text(json.dumps(doc))
                    record = run(ROOT, cfg, root / route)
                    self.assertTrue(record["recovery_exact"])
                    self.assertEqual(record["codec_options"]["compression_level"], 0)
                    self.assertTrue(record["codec_options"]["enable_8_bit"])
        for level in (-1, 13, True):
            with self.subTest(level=level), self.assertRaisesRegex(ValueError, "compression_level"):
                pcodec.options({"compression_level": level}, "float64", 3)

    def test_wrapped_pages_balance_the_window(self):
        for rows, limit, counts in (
            (513, 256, (171, 171, 171)),
            (514, 256, (172, 171, 171)),
            (8192, 4096, (4096, 4096)),
            (pcodec.DEFAULT_PAGE_ROWS + 12, pcodec.DEFAULT_PAGE_ROWS, (131078, 131078)),
        ):
            with self.subTest(rows=rows, page_rows=limit):
                raw = b"".join((n * n).to_bytes(8, "little") for n in range(rows))
                settings = {} if limit == pcodec.DEFAULT_PAGE_ROWS else {"page_rows": limit}
                result = self.codec.encode(raw, "uint64", rows, "wrapped", **settings)
                wrapped = result.data[pcodec.FRAME_HEADER:]
                self.assertEqual(wrapped[:5], b"PCWR\x02")
                metadata_size, page_count = struct.unpack_from("<II", wrapped, 16)
                entries = tuple(struct.iter_unpack("<II", wrapped[24:24 + page_count * 8]))
                self.assertEqual(tuple(n for n, _ in entries), counts)
                self.assertEqual(pcodec.native_payload_size(result.data, "wrapped"),
                                 metadata_size + sum(size for _, size in entries))
                self.assertEqual(self.codec.decode(result.data, "uint64", rows, "wrapped").data, raw)

    def test_wrapped_page_spans_multiple_decoder_reads(self):
        counts = [512, 4103, 768]
        rows = sum(counts)
        raw = struct.pack(f'<{rows}I', *((i % 113) ** 2 for i in range(rows)))
        for delta, options in (('consecutive', {'delta_order': 3}), ('lookback', {}), ('conv1', {'conv1_order': 6})):
            with self.subTest(delta=delta):
                result = self.codec.encode(raw, 'uint32', rows, 'wrapped', page_counts=counts,
                                           mode='classic', delta=delta, **options)
                self.assertEqual(self.codec.decode(result.data, 'uint32', rows, 'wrapped').data, raw)

    def test_wrapped_constant_pages_have_no_page_bytes(self):
        raw = struct.pack("<H", 1000) * 7
        frame = self.codec.encode(raw, "uint16", 7, "wrapped", page_rows=3).data
        self.assertEqual(struct.unpack_from("<IIIIII", frame, pcodec.FRAME_HEADER + 24), (3, 0, 2, 0, 2, 0))
        self.assertEqual(self.codec.decode(frame, "uint16", 7, "wrapped").data, raw)

    def test_wrapped_single_page_frame(self):
        frame = bytes.fromhex("504346310707000000000000005043575201070000070000000000000008000000000000000401001000501f00")
        raw = struct.pack("<H", 1002) * 7
        self.assertEqual(self.codec.encode(raw, "uint16", 7, "wrapped").data, frame)
        self.assertEqual(self.codec.decode(frame, "uint16", 7, "wrapped").data, raw)

    def test_conv1_order_and_prediction_tail(self):
        for rows, order in ((1, 6), (6, 6), (7, 6), (513, 6), (531, 32), (513, 0)):
            with self.subTest(rows=rows, order=order):
                raw = struct.pack(f"<{rows}I", *(i * i + 7 for i in range(rows)))
                frame = self.codec.encode(raw, "uint32", rows, "conv1", conv1_order=order).data
                self.assertEqual(self.codec.decode(frame, "uint32", rows, "conv1").data, raw)

    def test_conv1_explicit_pages_preserve_513_rows(self):
        rows = 513
        raw = struct.pack(f'<{rows}I', *(i * i + 7 for i in range(rows)))
        for route in ('conv1', 'wrapped'):
            with self.subTest(route=route):
                frame = self.codec.encode(raw, 'uint32', rows, route, page_counts=[256, 257], conv1_order=6).data
                self.assertEqual(self.codec.decode(frame, 'uint32', rows, route).data, raw)

    def test_wrapped_conv1_pages_shorter_than_order(self):
        rows = 19
        raw = struct.pack(f"<{rows}I", *(i * i + 7 for i in range(rows)))
        frame = self.codec.encode(raw, "uint32", rows, "wrapped", page_rows=5, conv1_order=6).data
        offset = pcodec.FRAME_HEADER + pcodec.WRAPPED_HEADER
        pages = struct.iter_unpack("<II", frame[offset:offset + 4 * pcodec.WRAPPED_PAGE_ENTRY])
        self.assertEqual([count for count, _ in pages], [5, 5, 5, 4])
        self.assertEqual(self.codec.decode(frame, "uint32", rows, "wrapped").data, raw)

    def test_conv1_configuration(self):
        self.assertEqual(pcodec.options({"route": "conv1"}, "float32", 513)["conv1_order"], 6)
        self.assertNotIn("conv1_order", pcodec.options({"route": "wrapped"}, "float64", 513))
        for order in (-1, 33, True):
            with self.subTest(order=order), self.assertRaisesRegex(ValueError, "conv1_order"):
                pcodec.options({"route": "conv1", "conv1_order": order}, "float16", 513)
        with self.assertRaisesRegex(ValueError, "at most 32 bits"):
            pcodec.options({"route": "wrapped", "conv1_order": 6}, "float64", 513)
        with self.assertRaisesRegex(ValueError, "unknown Pcodec parameters"):
            pcodec.options({"route": "dict", "conv1_order": 6}, "float32", 513)

    def test_explicit_mode_and_delta_configuration(self):
        actual = pcodec.options({'mode': 'int_mult', 'int_base': 65543, 'delta': 'consecutive', 'delta_order': 7},
                                'int16', 771)
        self.assertEqual((actual['mode'], actual['int_base'], actual['delta'], actual['delta_order']),
                         ('int_mult', 65543, 'consecutive', 7))
        rejected = (
            ({'mode': 'int_mult'}, 'int16', 'requires int_base'),
            ({'mode': 'int_mult', 'int_base': 65536}, 'int16', 'nonzero'),
            ({'mode': 'int_mult', 'int_base': 7}, 'float16', 'requires integer'),
            ({'mode': 'float_mult', 'float_base': 0.25}, 'int16', 'requires floating-point'),
            ({'mode': 'float_mult', 'float_base': 1e-50}, 'float32', 'finite and nonzero'),
            ({'mode': 'float_quant', 'quant_bits': 11}, 'float16', 'quant_bits'),
            ({'delta': 'consecutive', 'delta_order': 8}, 'float32', 'delta_order'),
            ({'mode': 'dict', 'delta': 'conv1', 'conv1_order': 0}, 'float64', 'at most 32 bits'),
            ({'route': 'dict', 'mode': 'classic'}, 'float32', 'conflicts'),
            ({'mode': 'classic', 'float_base': 0.25}, 'float32', 'unknown Pcodec parameters'),
        )
        for params, dtype, error in rejected:
            with self.subTest(params=params, dtype=dtype), self.assertRaisesRegex(ValueError, error):
                pcodec.options(params, dtype, 771)

    def test_uniform_type_standalone_header(self):
        raw = struct.pack('<7H', 1, 4, 9, 16, 25, 36, 49)
        for values, rows, counts in ((b'', 0, []), (raw, 7, [3, 4])):
            with self.subTest(rows=rows):
                result = self.codec.encode(values, 'uint16', rows, uniform_type=True, page_counts=counts)
                self.assertEqual(result.data[pcodec.FRAME_HEADER + 5], pcodec.TYPE_CODES['uint16'])
                self.assertEqual(self.codec.decode(result.data, 'uint16', rows, 'standalone').data, values)
                wrong = (pcodec.HEADER.pack(b'PCF1', pcodec.TYPE_CODES['int16'], rows) +
                         result.data[pcodec.FRAME_HEADER:])
                with self.assertRaisesRegex(RuntimeError, 'decode failed'):
                    self.codec.decode(wrong, 'int16', rows, 'standalone')
        with self.assertRaisesRegex(ValueError, 'must be a boolean'):
            pcodec.options({'uniform_type': 1}, 'uint16', 7)
        with self.assertRaisesRegex(ValueError, 'unknown Pcodec parameters'):
            pcodec.options({'route': 'wrapped', 'uniform_type': True}, 'uint16', 7)

    def test_paging_parameters(self):
        for route in ('standalone', 'wrapped'):
            for page_rows in (0, True, pcodec.MAX_CHUNK_ROWS + 1):
                with self.subTest(route=route, page_rows=page_rows), self.assertRaisesRegex(ValueError, 'page_rows'):
                    pcodec.options({'route': route, 'page_rows': page_rows}, 'float32', 7)
            for counts in ([], [0, 7], [True, 6], [3, 3], [-1, 8], [8], '7'):
                with self.subTest(route=route, counts=counts), self.assertRaisesRegex(ValueError, 'page_counts'):
                    pcodec.options({'route': route, 'page_counts': counts}, 'float32', 7)
            with self.assertRaisesRegex(ValueError, 'mutually exclusive'):
                pcodec.options({'route': route, 'page_rows': 3, 'page_counts': [7]}, 'float32', 7)
        with self.assertRaisesRegex(ValueError, 'at most 16777216 values'):
            pcodec.options({'route': 'wrapped'}, 'float32', pcodec.MAX_CHUNK_ROWS + 1)

    def test_explicit_pages_and_independent_recovery(self):
        counts = [1, 257, 513]
        raw = struct.pack('<771I', *(i * i + 7 for i in range(sum(counts))))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'values.csv'
            source.write_text('value\n' + ''.join(f'{i * i + 7}\n' for i in range(sum(counts))))
            config = root / 'config.json'
            for route in ('standalone', 'wrapped'):
                with self.subTest(route=route):
                    config.write_text(json.dumps({'selection': 11, 'repetitions': 1,
                        'input': {'source': {'path': source.name, 'format': 'csv', 'header': True, 'dtype': 'uint32'}},
                        'params': {'route': route, 'page_counts': counts}}))
                    dest = root / route
                    report = run(ROOT, config, dest)
                    self.assertEqual(report['codec_options']['page_counts'], counts)
                    self.assertEqual(report['codec_options']['page_count'], len(counts))
                    if route == 'wrapped':
                        frame = (dest / 'frame.bin').read_bytes()
                        start = pcodec.FRAME_HEADER + pcodec.WRAPPED_HEADER
                        entries = struct.iter_unpack('<II', frame[start:start + 8 * len(counts)])
                        self.assertEqual([n for n, _ in entries], counts)
                    restored = dest / 'restored.bin'
                    recover(ROOT, dest, restored)
                    self.assertEqual(restored.read_bytes(), raw)

    def test_empty_standalone_csv(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / 'values.csv'
            source.write_text('value\n')
            config = root / 'config.json'
            doc = {'selection': 11, 'repetitions': 1,
                   'input': {'source': {'path': source.name, 'format': 'csv', 'header': True, 'dtype': 'float32'}}}
            for route in ('standalone', 'dict', 'conv1'):
                with self.subTest(route=route):
                    doc['params'] = {'route': route, 'page_counts': []}
                    config.write_text(json.dumps(doc))
                    dest = root / route
                    report = run(ROOT, config, dest)
                    self.assertEqual(report['codec_options']['page_count'], 0)
                    self.assertEqual((dest / 'frame.bin').read_bytes()[pcodec.FRAME_HEADER:],
                                     bytes.fromhex('70636f21030000040100'))
                    restored = dest / 'restored.bin'
                    recover(ROOT, dest, restored)
                    self.assertEqual(restored.read_bytes(), b'')
            doc['params'] = {'route': 'wrapped', 'page_counts': []}
            config.write_text(json.dumps(doc))
            with self.assertRaisesRegex(ValueError, 'requires a nonempty chunk'):
                check(config, ROOT)


if __name__ == "__main__":
    unittest.main()
