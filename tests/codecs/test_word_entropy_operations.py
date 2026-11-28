import csv
import json
from pathlib import Path
import struct
import tempfile
import unittest
from basebench.runner.execute import check, prepare, run, recover
from basebench.runner.series import train
from basebench.runner.entropy import Entropy, options

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT/'datasets/codec-input-fixtures-v2'

class NativeOperationsTests(unittest.TestCase):
    def test_acd_float64_uses_the_same_stream_as_its_int64_words(self):
        values = [0.0, -0.0, 1.25, -3.5] * 128 + [2.0**-1022]
        expected = struct.pack(f"<{len(values)}d", *values)
        words = [word for word, in struct.iter_unpack("<q", expected)]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            for dtype, column in (("float64", values), ("int64", words)):
                source = work/(dtype + '.csv')
                source.write_text("value\n" + "".join(f"{value}\n" for value in column))
                cfg.write_text(json.dumps({"selection": 79, "input": {"source": {
                    "path": source.name, "format": "csv", "header": True, "dtype": dtype}},
                    "repetitions": 1}))
                output = work/dtype
                run(ROOT, cfg, output)
                meta = json.loads((output/'frame.json').read_bytes())
                self.assertEqual(meta["dtype"], dtype)
                self.assertEqual(meta["block_values"], 512)
                recover(ROOT, output, work/'restored.bin')
                self.assertEqual((work/'restored.bin').read_bytes(), expected)
            self.assertEqual((work/'float64'/'frame.bin').read_bytes(), (work/'int64'/'frame.bin').read_bytes())

    def test_acd_pairs_restore_native_values_and_measure_each_conversion(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work/'config.json'
            source = DATA/'float32-4var-clean-05mb.csv'
            doc = {'selection': 79, 'input': {'source': {'path': str(source), 'format': 'csv', 'header': True,
                    'dtype': 'float32', 'columns': ['value_1','value_2']}, 'max_rows': 1025}, 'repetitions': 2}
            for layout in ('packed', 'morton', 'concat', 'morton754'):
                with self.subTest(layout=layout):
                    doc['params'] = {'pair_layout': layout, 'block_values': 1024}
                    cfg.write_text(json.dumps(doc))
                    expected = prepare(cfg)[1].values
                    rec = run(ROOT, cfg, work/layout)
                    recover(ROOT, work/layout, work/'restored.bin')
                    restored = (work/'restored.bin').read_bytes()
                    if layout == 'packed':
                        unsigned = b''.join(struct.pack('<I', bits & 0x7fffffff)
                                            for bits, in struct.iter_unpack('<I', expected))
                        self.assertEqual(restored, unsigned)
                        self.assertFalse(rec['recovery_exact'])
                        self.assertGreater(rec['max_abs_error'], 0)
                    else:
                        self.assertEqual(restored, expected)
                        self.assertTrue(rec['recovery_exact'])
                    self.assertEqual([block['rows'] for block in rec['acd_blocks']], [1024, 1])
                    self.assertEqual(rec['frame_block_directory_bytes'], 8)
                    self.assertEqual(sum(block['native_bytes'] for block in rec['acd_blocks']),
                                     rec['native_payload_bytes'])
                    stages = {stage['name']: stage for stage in rec['performance']['stages']}
                    for direction, suffix, copies, allocated in (
                            ('forward', '_pair', 0, len(expected)),
                            ('reverse', '_inverse_pair', len(expected), 2 * len(expected))):
                        stage = stages['acd_' + layout + suffix]
                        self.assertEqual((stage['direction'], stage['calls']), (direction, 2))
                        self.assertGreater(stage['cpu_ns'], 0)
                        self.assertEqual((stage['input_bytes'], stage['output_bytes']), (len(expected), len(expected)))
                        self.assertEqual((stage['copied_bytes'], stage['temporary_peak_bytes']), (copies, allocated))
                        self.assertFalse(stage['in_place'])

    def test_acd_float_pair_width_is_saved_and_used_for_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'pairs.csv').write_text('x,y\n-1,2\n')
            cfg = work/'config.json'
            for layout, width, expected in (('concat', 16, (0xbf804000, 0)),
                                            ('morton', 31, (0x3f800000, 0x40000000)),
                                            ('morton754', 31, (0x3f800000, 0x40000000))):
                with self.subTest(layout=layout):
                    cfg.write_text(json.dumps({'selection': 79, 'repetitions': 1,
                        'params': {'pair_layout': layout, 'pair_bits': width},
                        'input': {'source': {'path': 'pairs.csv', 'format': 'csv',
                                             'header': True, 'dtype': 'float32'}}}))
                    out = work/layout
                    record = run(ROOT, cfg, out)
                    self.assertFalse(record['recovery_exact'])
                    self.assertEqual(json.loads((out/'frame.json').read_text())['pair_bits'], width)
                    restored = work/f'{layout}.bin'
                    recover(ROOT, out, restored)
                    self.assertEqual(restored.read_bytes(), struct.pack('<II', *expected))

    def test_acd_morton754_uses_go_thresholds_and_restores_the_low_32_bits(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'input.csv').write_text('x,y\n9223372036854775808,-9223372036854775808\n'
                                          '9223373136366403584,-9223373136366403584\n'
                                          '-0.0,0.0\n')
            cfg = work/'config.json'
            cfg.write_text(json.dumps({'selection': 79, 'repetitions': 1,
                'params': {'pair_layout': 'morton754'}, 'input': {'source': {
                    'path': 'input.csv', 'format': 'csv', 'header': True, 'dtype': 'float32'}}}))
            result = run(ROOT, cfg, work/'run')
            recover(ROOT, work/'run', work/'restored.bin')
            self.assertEqual((work/'restored.bin').read_bytes(),
                             struct.pack('<6I', 0x5f000000, 0xdf000000, 0xffffffff, 0, 0x80000000, 0))
            self.assertFalse(result['recovery_exact'])
            self.assertEqual(result['quality']['nonfinite_pairs'], 1)
            self.assertEqual(result['quality']['compared_values'], 5)
            self.assertEqual(result['max_abs_error'], 9223373136366403584)

    def test_acd_integer_pairs_report_word_sizes_and_recover_signed_shifts(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work/'input.csv').write_text('x,y\n1,2\n-1,-1\n2147483648,2147483648\n')
            cfg = work/'config.json'
            doc = {'selection': 79, 'repetitions': 1, 'input': {'source': {
                'path': 'input.csv', 'format': 'csv', 'header': True, 'dtype': 'int64'}}}
            expected = {'concat-int': (1, 2, -1, 4294967295, -2147483648, 2147483648),
                        'morton-int': (1, 2, 4294967295, -1, 2147483648, -2147483648)}
            for layout, lanes in expected.items():
                with self.subTest(layout=layout):
                    doc['params'] = {'pair_layout': layout, 'pair_bits': 32, 'block_values': 2}
                    cfg.write_text(json.dumps(doc))
                    output = work/layout
                    record = run(ROOT, cfg, output)
                    meta = json.loads((output/'frame.json').read_bytes())
                    self.assertEqual(meta['pair_bits'], 32)
                    recover(ROOT, output, work/'restored.bin')
                    self.assertEqual((work/'restored.bin').read_bytes(), struct.pack('<6q', *lanes))
                    self.assertEqual((record['value_bytes'], record['native_input_bytes']), (48, 24))
                    self.assertFalse(record['recovery_exact'])
                    stages = {stage['name']: stage for stage in record['performance']['stages']}
                    for key, sizes in {f'acd_{layout}_pair': (48, 24),
                                       f'acd_{layout}_inverse_pair': (24, 48),
                                       'codec_encode': (24, record['native_payload_bytes']),
                                       'codec_decode': (record['native_payload_bytes'], 24)}.items():
                        self.assertEqual((stages[key]['input_bytes'], stages[key]['output_bytes']), sizes)

    def test_titchy_indexed_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp); cfg = work/'q.json'
            doc = json.loads((ROOT/'examples/selection-85.json').read_text())
            doc['input']['fixture']['manifest'] = str(DATA/'manifest.json')
            doc['input']['max_rows'] = 1025
            doc['params'] = {'queries': {'samples': [0, 512, 1024], 'bits': [0, 17, 65599], 'ranges': [[511, 17], [1025, 0]]}}
            cfg.write_text(json.dumps(doc))
            rec = run(ROOT, cfg, work/'run')
            q = rec['performance']['native_queries']['samples'][0]
            self.assertEqual(len(q['samples']), 3)
            self.assertEqual(len(q['bits']), 3)
            self.assertGreater(q['open']['read_bytes'], 0)
            self.assertEqual(q['ranges'][0]['length'], 17)

    def test_titchy_bit_access_reads_only_the_required_payload_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / 'indexed.json'
            doc = json.loads((ROOT / 'examples/selection-85.json').read_text())
            doc['input']['fixture']['manifest'] = str(DATA / 'manifest.json')
            doc['input'].update(skip_rows=17, max_rows=268)
            doc['params'] = {'samples_per_chunk': 3, 'chunks_per_split': 11,
                             'queries': {'bits': [0, 32, 17151], 'ranges': [[31, 8], [268, 0]]}}
            cfg.write_text(json.dumps(doc))
            report = run(ROOT, cfg, work / 'run')['performance']['native_queries']['samples'][0]
            self.assertEqual([(entry['read_bytes'], entry['read_calls']) for entry in report['bits']],
                             [(10, 3), (9, 2), (9, 2)])
            self.assertEqual(report['ranges'][0]['read_calls'], 9)
            self.assertEqual((report['ranges'][1]['read_bytes'], report['ranges'][1]['read_calls']), (0, 0))

    def test_titchy_raw_bytes_queries_and_stage_accounting(self):
        count = 35
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / "raw.json"
            source = work / "samples.bin"
            for width in range(1, 9):
                for endian, order in enumerate(("little", "big")):
                    with self.subTest(width=width, order=order):
                        bits = width * 8
                        samples = [(i * 0xF1D5A79352214683) % (1 << bits) for i in range(count)]
                        raw = b"".join(sample.to_bytes(width, order) for sample in samples)
                        source.write_bytes(b"skip!" + raw + b"tail")
                        query = {"samples": [1, count - 1], "bits": [bits, bits * count - 1], "ranges": [[14, 8]]}
                        cfg.write_text(json.dumps({"selection": 85, "input": {
                            "source": {"format": "bytes", "path": source.name}, "skip_rows": 5, "max_rows": len(raw)},
                            "params": {"bits_per_sample": bits, "endian": endian, "chunks_per_split": 4, "queries": query},
                            "repetitions": 2}))
                        self.assertEqual(check(cfg, ROOT)["native_samples"], count)
                        output = work / f"raw-{width}-{endian}"
                        record = run(ROOT, cfg, output)
                        source.unlink()
                        restored = work / f"restored-{width}-{endian}.bin"
                        recover(ROOT, output, restored)
                        self.assertEqual(restored.read_bytes(), raw)
                        frame = (output / "frame.bin").read_bytes()
                        self.assertEqual(frame[:8], b"TCHY\x02" + bytes((bits, 4, endian)))
                        self.assertEqual(struct.unpack_from("<Q", frame, 22)[0], count)
                        self.assertEqual(record["input_bytes"], len(raw))
                        self.assertEqual(record["native_input_bytes"], count * 8)
                        stages = {s["name"]: s for s in record["performance"]["stages"]}
                        for name, direction, incoming, outgoing, allocated, copied in (
                            ("titchy_unpack_raw_samples", "forward", len(raw), count * 8, count * 8, 0),
                            ("titchy_pack_raw_samples", "reverse", count * 8, len(raw), len(raw) * 2, len(raw)),
                        ):
                            stage = stages[name]
                            self.assertEqual((stage["scope"], stage["direction"], stage["calls"]), ("adapter", direction, 2))
                            self.assertEqual((stage["input_bytes"], stage["output_bytes"]), (incoming, outgoing))
                            self.assertEqual((stage["allocated_bytes"], stage["temporary_peak_bytes"], stage["copied_bytes"]),
                                             (allocated, allocated, copied))
                            self.assertGreater(stage["wall_ns"], 0)
                            self.assertGreater(stage["cpu_ns"], 0)
                        self.assertEqual(stages["codec_encode"]["input_bytes"], count * 8)
                        self.assertEqual(stages["codec_decode"]["output_bytes"], count * 8)
                        for observation in record["performance"]["native_queries"]["samples"]:
                            self.assertEqual([sample["value"] for sample in observation["samples"]], [samples[1], samples[-1]])
                            self.assertEqual([bit["value"] for bit in observation["bits"]], [samples[1] >> (bits - 1), samples[-1] & 1])

    def test_titchy_stream_preserves_raw_sample_order_and_partial_tail(self):
        raw = bytes(range(1, 118))
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / "stream.json"
            source = work / "data.bin"
            for endian in (0, 1):
                with self.subTest(endian=endian):
                    source.write_bytes(b"head" + raw + b"tail")
                    params = {"operation": "stream", "bits_per_sample": 24, "endian": endian,
                              "samples_per_chunk": 4, "chunks_per_split": 5, "chunks_per_packet": 2}
                    doc = {"selection": 85, "input": {"source": {"format": "bytes", "path": source.name},
                           "skip_rows": 4, "max_rows": len(raw)}, "params": params, "repetitions": 2}
                    cfg.write_text(json.dumps(doc))
                    out = work / f"stream-{endian}"
                    record = run(ROOT, cfg, out)
                    self.assertEqual(check(cfg, ROOT)["native_samples"], 39)
                    self.assertEqual(record["input_bytes"], 117)
                    self.assertEqual(record["native_input_bytes"], 312)
                    stages = {s["name"]: s for s in record["performance"]["stages"]}
                    self.assertEqual(stages["titchy_unpack_raw_samples"]["temporary_peak_bytes"], 312)
                    self.assertEqual(stages["titchy_pack_raw_samples"]["temporary_peak_bytes"], 234)
                    for sample in record["performance"]["stream"]["samples"]:
                        self.assertEqual(sample["first_output_after_values"], 8)
                        self.assertGreater(sample["packets"], 1)
                    frame = (out / "frame.bin").read_bytes()
                    self.assertEqual(frame[:5], b"TSTR\x01")
                    self.assertEqual(struct.unpack_from("<Q", frame, 9)[0], 39)
                    self.assertEqual(json.loads((out / "frame.json").read_text())["endian"], endian)
                    source.unlink()
                    restored = work / f"restored-{endian}.bin"
                    recover(ROOT, out, restored)
                    self.assertEqual(restored.read_bytes(), raw)

    def test_titchy_raw_bytes_rejects_invalid_windows_and_queries(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg = work / "raw.json"
            (work / "raw.bin").write_bytes(b"abcdefghijklm")
            doc = {"selection": 85, "input": {
                "source": {"format": "bytes", "path": "raw.bin"}, "max_rows": 12}, "repetitions": 1}
            cases = (
                (12, {"operation": "stream", "bits_per_sample": 24, "queries": {"samples": [0]}},
                 "indexed queries require a TCHY frame"),
                (12, {"bits_per_sample": 13}, "byte-aligned bits_per_sample"),
                (13, {"bits_per_sample": 24}, "whole number of samples"),
                (12, {"bits_per_sample": 24, "queries": {"samples": [4]}}, "samples indices are outside"),
                (12, {"bits_per_sample": 24, "queries": {"bits": [96]}}, "bits indices are outside"),
            )
            for size, params, message in cases:
                with self.subTest(size=size, params=params):
                    doc["input"]["max_rows"], doc["params"] = size, params
                    cfg.write_text(json.dumps(doc))
                    with self.assertRaisesRegex(ValueError, message):
                        check(cfg, ROOT)

    def test_titchy_raw_bytes_large_window(self):
        count = 1_000_003
        raw = (bytes(range(256)) * ((count + 255) // 256))[:count]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "raw.bin").write_bytes(raw)
            cfg = work / "raw.json"
            cfg.write_text(json.dumps({"selection": 85, "input": {
                "source": {"format": "bytes", "path": "raw.bin"}}, "repetitions": 1,
                "params": {"bits_per_sample": 8, "queries": {"samples": [count - 1]}}}))
            record = run(ROOT, cfg, work / "run")
            recover(ROOT, work / "run", work / "restored.bin")
            self.assertEqual(record["codec_options"]["native_samples"], count)
            self.assertEqual(record["performance"]["native_queries"]["samples"][0]["samples"][0]["value"], raw[-1])
            self.assertEqual((work / "restored.bin").read_bytes(), raw)

    def test_entropy_native_options_and_model_reuse(self):
        raw = (b'0123abcd'*4096)+b'end'
        for selection in ('28', '29'):
            with self.subTest(selection=selection):
                c = Entropy(ROOT)
                settings = options(selection, {'max_symbol': 127, 'table_log': 10}, raw)
                wire = c.encode(selection, raw, settings)
                self.assertEqual(c.decode(selection, wire), raw)
                with self.assertRaisesRegex(ValueError, 'max_symbol'):
                    options(selection, {'max_symbol': 31}, raw)
                with tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp); cfg = work/'train.json'
                    src = DATA/'float64-1var-clean-05mb.csv'
                    doc = {'selection': int(selection), 'input': {'source': {'format': 'bytes', 'path': str(src)}, 'max_rows': 32768},
                           'training': {'table_log': 10}, 'repetitions': 1}
                    cfg.write_text(json.dumps(doc))
                    model = train(ROOT, cfg, work/'train')
                    doc['input'].update(skip_rows=32768, max_rows=65537)
                    cfg.write_text(json.dumps(doc))
                    rec = run(ROOT, cfg, work/'run', model=Path(model['model']))
                    Path(model['model']).unlink()
                    recover(ROOT, work/'run', work/'restored.bin')
                    self.assertEqual((work/'restored.bin').read_bytes(), src.read_bytes()[32768:98305])
                    self.assertEqual(rec['frame_block_directory_bytes'], 3 * 9)
                    self.assertEqual(rec['payload_bytes'], rec['native_payload_bytes'] + rec['dictionary_bytes']
                                     + rec['frame_block_directory_bytes'])
