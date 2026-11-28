import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from basebench.inputs.assessment import SourceInputReject
from basebench.runner.execute import check, recover, run
from tests.codecs.test_chimp import write_words

ROOT = Path(__file__).resolve().parents[2]


class ElfInfinityTests(unittest.TestCase):
    def test_signed_infinities_in_npy_blocks_and_transport(self):
        cases = (
            (32, (0, 0x7f800000, 0x80000000, 0xff800000, 0x3f800000, 0xbf800000), 0x7fc00000),
            (64, (0, 0x7ff0000000000000, 0x8000000000000000, 0xfff0000000000000,
                  0x3ff0000000000000, 0xbff0000000000000), 0x7ff8000000000000),
        )
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for width, pattern, nan in cases:
                for selection in range(1, 5):
                    operations = ('block', 'lifecycle')
                    if width == 64 and selection != 3:
                        operations += ('transport',)
                    for operation in operations:
                        with self.subTest(width=width, selection=selection, operation=operation):
                            words = pattern * 3
                            path = root / 'values.npy'
                            values = write_words(path, width, words)
                            config = root / 'config.json'
                            config.write_text(json.dumps({'selection': selection, 'repetitions': 2, 'params': {
                                'operation': operation, 'block_values': 7}, 'input': {
                                'source': {'path': path.name, 'format': 'npy'}}}))
                            output = root / f'{width}-{selection}-{operation}'
                            self.assertEqual(check(config, ROOT)['shape'], (len(words), 1))
                            self.assertTrue(run(ROOT, config, output)['recovery_exact'])
                            restored = output / 'restored.bin'
                            recover(ROOT, output, restored)
                            self.assertEqual(restored.read_bytes(), values)
                            write_words(path, width, (*words[:-1], nan))
                            with self.assertRaisesRegex(SourceInputReject, r'this NaN \(window row 17\)'):
                                check(config, ROOT)
                            with self.assertRaisesRegex(SourceInputReject, r'this NaN \(window row 17\)'):
                                run(ROOT, config, output.with_name(output.name + '-invalid'))

    def test_selfstar_binary64_first_block_negative_quiet_nan(self):
        nan = 0xfff8000000000000
        one = 0x3ff0000000000000
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / 'values.npy'
            config = root / 'config.json'
            for operation in ('block', 'lifecycle', 'transport'):
                for block in (1, 4):
                    with self.subTest(operation=operation, block=block):
                        words = [one] * 9
                        words[0] = words[block - 1] = nan
                        # The first block starts at the selected window, not the start of the file.
                        raw = write_words(path, 64, (one, *words))[8:]
                        config.write_text(json.dumps({'selection': 4, 'repetitions': 2, 'params': {
                            'operation': operation, 'block_values': block}, 'input': {'skip_rows': 1,
                            'source': {'path': path.name, 'format': 'npy', 'missing': {'kind': 'nan'}}}}))
                        out = root / f'{operation}-{block}'
                        self.assertEqual(check(config, ROOT)['shape'], (9, 1))
                        self.assertTrue(run(ROOT, config, out)['recovery_exact'])
                        restored = out / 'values.bin'
                        recover(ROOT, out, restored)
                        self.assertEqual(restored.read_bytes(), raw)
                        for row, bad in ((block, nan), (0, 0x7ff8000000000000), (0, nan | 1)):
                            invalid = words.copy()
                            invalid[row] = bad
                            write_words(path, 64, (one, *invalid))
                            with self.assertRaisesRegex(SourceInputReject, rf'window row {row}\)'):
                                check(config, ROOT)
                            with self.assertRaisesRegex(SourceInputReject, rf'window row {row}\)'):
                                run(ROOT, config, out.with_name(out.name + '-invalid'))
