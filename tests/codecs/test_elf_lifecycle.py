import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from basebench.runner import elf
from basebench.runner.execute import check, run

ROOT = Path(__file__).resolve().parents[2]


class ElfLifecycleTests(unittest.TestCase):
    def test_empty_csv_closes_and_recovers_one_native_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            source = work/'empty.csv'
            source.write_text('value\n')
            config = work/'config.json'
            for width in (32, 64):
                for selection in range(1, 5):
                    expected, bits, *_ = elf.encode(ROOT, selection-1, f'float{width}', b'', 0, 512)
                    self.assertGreater(bits[0], 0)
                    for op in ('block', 'lifecycle'):
                        with self.subTest(width=width, selection=selection, operation=op):
                            config.write_text(json.dumps(dict(selection=selection, repetitions=1,
                                params=dict(operation=op), input=dict(source=dict(path=source.name,
                                format='csv', header=True, dtype=f'float{width}')))))
                            out = work/f'{width}-{selection}-{op}'
                            self.assertEqual(check(config, ROOT)['operation'], op)
                            run(ROOT, config, out)
                            self.assertEqual((out/'frame.bin').read_bytes(), expected)
                            restored = out/'restored.bin'
                            subprocess.check_output([ROOT/'bin/basebench', 'recover', '--run', out, '--output', restored])
                            self.assertEqual(restored.read_bytes(), b'')

    def test_float64_large_blocks_and_short_tail(self):
        block = 10000
        count = block + 17
        raw = struct.pack(f'<{count}d', *(float(i % 499) for i in range(count)))
        for mode in range(4):
            with self.subTest(mode=mode):
                batch, bits, *_ = elf.encode(ROOT, mode, 'float64', raw, count, block)
                incremental, live_bits, *_ = elf.encode(ROOT, mode, 'float64', raw, count, block, incremental=True)
                self.assertEqual((incremental, live_bits), (batch, bits))
                self.assertEqual(len(bits), 2)
                for live in (False, True):
                    restored, *_ = elf.decode(ROOT, mode, 'float64', batch, count, block, bits, incremental=live)
                    self.assertEqual(restored, raw)

    def test_float32_capacity_matches_codec(self):
        for mode, count in ((0, 10000), (1, 10000), (2, 1001), (3, 10000)):
            with self.subTest(mode=mode):
                raw = struct.pack('<f', 1.0) * count
                for live in (False, True):
                    wire, bits, *_ = elf.encode(ROOT, mode, 'float32', raw, count, count, incremental=live)
                    self.assertEqual(len(bits), 1)
                    restored, *_ = elf.decode(ROOT, mode, 'float32', wire, count, count, bits, incremental=live)
                    self.assertEqual(restored, raw)

    def test_lazy_reader_drains_short_tail_and_preserves_float_bits(self):
        for width, words in (
            (32, (0, 0x80000000, 1, 0x80000001, 0x7f800000, 0xff800000, 0x3f800000)),
            (64, (0, 0x8000000000000000, 1, 0x8000000000000001, 0x7ff0000000000000,
                  0xfff0000000000000, 0x3ff0000000000000)),
        ):
            integers = words * 80 + words[:1]
            raw = struct.pack('<' + ('I' if width == 32 else 'Q')*len(integers), *integers)
            for mode in range(4):
                with self.subTest(width=width, mode=mode):
                    args = (ROOT, mode, f'float{width}', raw, len(integers), 512)
                    batch, bits, *_ = elf.encode(*args)
                    incremental, live_bits, *_ = elf.encode(*args, incremental=True)
                    self.assertEqual((incremental, live_bits), (batch, bits))
                    decoded, *_ = elf.decode(ROOT, mode, f'float{width}', batch, len(integers), 512,
                                             bits, incremental=True)
                    self.assertEqual(decoded, raw)
                    invalid = struct.pack('<f' if width == 32 else '<d', float('nan'))
                    with self.assertRaisesRegex(RuntimeError, 'ELF encode'):
                        elf.encode(ROOT, mode, f'float{width}', invalid, 1, 512, incremental=True)

    def test_cli_reports_block_end_and_recovers_without_input_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            values = [float(i%11) for i in range(33)]
            source = work/'input.csv'
            source.write_text('value\n' + ''.join(f'{v}\n' for v in values))
            config = work/'config.json'
            for selection in (3,4):
                config.write_text(json.dumps({'selection':selection,'repetitions':1,'params':{
                    'operation':'lifecycle','block_values':16},'input':{'source':{'path':source.name,
                    'format':'csv','header':True,'dtype':'float64'}}}))
                self.assertEqual(check(config, ROOT)['first_output'], 'block end')
                report = run(ROOT, config, work/f'run-{selection}')
                opts = report['codec_options']
                self.assertEqual((opts['blocks'], opts['first_output_rows']), (3, 16))
                self.assertEqual(opts['buffers_values_until_finish'], selection == 3)
            source.unlink()
            for selection in (3,4):
                destination = work/f'out-{selection}'
                recovered = json.loads(subprocess.check_output([ROOT/'bin/basebench', 'recover', '--run',
                                                                  work/f'run-{selection}', '--output', destination], cwd=work))
                directory, native, output = recovered['performance']['stages']
                self.assertEqual([s['name'] for s in (directory, native, output)],
                                 ['elf_prepare_bit_lengths', 'codec_decode', 'elf_copy_output'])
                self.assertEqual(native['blocks'], 3)
                self.assertEqual(output['copied_bytes'], 33 * 8)
                self.assertEqual(destination.read_bytes(), struct.pack('<33d',*values))
