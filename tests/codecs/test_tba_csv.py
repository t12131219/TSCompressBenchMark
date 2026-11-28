import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from basebench.runner.execute import prepare, run

ROOT = Path(__file__).resolve().parents[2]


class NativeCsvTests(unittest.TestCase):
    def test_comments_and_blank_lines_do_not_count_toward_windows(self):
        for selection, header, rows in (
            (86, None, ['3', '2', '3', '5']),
            (87, None, ['3', '2', '3', '5']),
            (88, 'x,y', ['3,4', '2,8', '3,9', '5,1']),
            (88, None, ['1,3,4', '2,2,8', '3,3,9', '4,5,1']),
        ):
            with self.subTest(selection=selection, header=header), TemporaryDirectory() as tmp:
                work = Path(tmp)
                paths = [work/'clean.csv', work/'decorated.csv']
                started = ([header] if header is not None else []) + rows
                paths[0].write_text('\n'.join(started) + '\n')
                paths[1].write_text('\ufeff  # comment, "quote\n\n ' + '\n    # data separator\n\t\n'.join(started) + '\n')
                source = {'format': 'csv', 'header': header is not None}
                for i, path in enumerate(paths):
                    source['path'] = str(path)
                    config = work/f'config-{i}.json'
                    config.write_text(json.dumps(dict(selection=selection, repetitions=1,
                                                      input=dict(source=source, skip_rows=1, max_rows=2))))
                    prepared = prepare(config)[1]
                    self.assertEqual(prepared.provenance['source_total_rows'], 4)
                    self.assertEqual(prepared.provenance['window'], [1, 3])
                    run(ROOT, config, work/f'run-{i}')
                self.assertEqual((work/'run-0/frame.bin').read_bytes(), (work/'run-1/frame.bin').read_bytes())
