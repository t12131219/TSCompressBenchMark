import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from basebench.inputs.assessment import SourceInputReject
from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]


def write_words(path, width, words):
    header = repr(dict(descr=f'<f{width // 8}', fortran_order=False, shape=(len(words),))).encode()
    header += b' ' * (-(len(header) + 11) % 64) + b'\n'
    raw = struct.pack(f'<{len(words)}' + {32: 'I', 64: 'Q'}[width], *words)
    path.write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + raw)
    return raw


class ChimpTests(unittest.TestCase):
    def test_empty_and_explicit_block_length(self):
        with TemporaryDirectory() as tmp:
            work = Path(tmp)
            config, source = work/'config.json', work/'values.csv'
            for selection in (5, 6):
                for operation in ('batch', 'lifecycle'):
                    for values in ([], [1., 2., 3., 4., 5.]):
                        with self.subTest(selection=selection, operation=operation, rows=len(values)):
                            source.write_text('value\n' + ''.join(f'{v}\n' for v in values))
                            config.write_text(json.dumps(dict(selection=selection, repetitions=1,
                                params=dict(operation=operation, block_values=2), input=dict(source=dict(
                                path=source.name, format='csv', header=True, dtype='float64')))))
                            self.assertEqual(check(config, ROOT)['block_values'], 2)
                            out = work/f'{selection}-{operation}-{len(values)}'
                            run(ROOT, config, out)
                            metadata = json.loads((out/'frame.json').read_text())
                            self.assertEqual(metadata['chunk_values'], 2)
                            self.assertEqual(len(metadata['chunk_sizes']), 3 if values else 1)
                            if not values:
                                self.assertEqual((out/'frame.bin').read_bytes(), bytes.fromhex('7ff800000000000000'))
                            source.unlink()
                            restored = out/'values.bin'
                            recover(ROOT, out, restored)
                            self.assertEqual(restored.read_bytes(), struct.pack(f'<{len(values)}d', *values))

    def test_npy_native_words_and_reserved_marker(self):
        cases = (
            (32, 0x7fc00000, [0x80000000, 1, 0x7f800000, 0xff800000, 0x7fc00001, 0xffc00000]),
            (64, 0x7ff8000000000000, [0x8000000000000000, 1, 0x7ff0000000000000,
                                      0xfff0000000000000, 0x7ff8000000000001, 0xfff8000000000000]),
        )
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            config = directory / 'config.json'
            for width, sentinel, sample in cases:
                # Both blocks should preserve all words, including the partial tail.
                words = (sample * 86)[:513]
                for selection in (5, 6):
                    for operation in ('batch', 'lifecycle'):
                        with self.subTest(width=width, selection=selection, operation=operation):
                            path = directory / 'values.npy'
                            raw = write_words(path, width, words)
                            config.write_text(json.dumps({
                                'selection': selection, 'repetitions': 1, 'params': {'operation': operation},
                                'input': {'source': {'path': path.name, 'format': 'npy'}},
                            }))
                            output = directory / f'{width}-{selection}-{operation}'
                            self.assertEqual(check(config, ROOT)['input_assessment']['status'], 'direct')
                            self.assertTrue(run(ROOT, config, output)['recovery_exact'])
                            restored = output / 'restored.bin'
                            recover(ROOT, output, restored)
                            self.assertEqual(restored.read_bytes(), raw)
                            write_words(path, width, [*words[:-1], sentinel])
                            with self.assertRaisesRegex(SourceInputReject, 'end marker \\(window row 512\\)'):
                                check(config, ROOT)
                            rejected = output.with_name(output.name + '-rejected')
                            with self.assertRaisesRegex(SourceInputReject, 'end marker \\(window row 512\\)'):
                                run(ROOT, config, rejected)
                            self.assertFalse(rejected.exists())
