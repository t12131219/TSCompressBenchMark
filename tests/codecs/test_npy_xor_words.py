import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

from basebench.runner.execute import check, recover, run

ROOT = Path(__file__).resolve().parents[2]
WORDS = (
    0, 0x8000000000000000, 1, 0x8000000000000001,
    0x7ff0000000000000, 0xfff0000000000000, 0x7ff8000000000000,
    0x7ff0000000000002, 0x7ff0000000000002, 0xfff800000000002a,
    0x7ff0000000000042, 0x3ff0000000000000,
)


def write_window(path, columns, *, timed=False, start_axis=False, byte_order='<', words=WORDS):
    rows = 129
    axis = [1_700_000_000_000 + (i + i // 3) * 1000 for i in range(rows)]
    starts = [axis[0] - 8000 if i < 16 else axis[15] for i in range(rows)]
    values = [struct.pack(f'<{columns}Q', *(words[(i + j * 5) % len(words)]
                                           for j in range(columns))) for i in range(rows)]
    encoded = values if byte_order == '<' else [b''.join(row[i:i+8][::-1] for i in range(0, len(row), 8))
                                               for row in values]
    source = {'path': path.name, 'format': 'npy'}
    if timed:
        fields = [('date', '<i8')]
        source['time'] = {'column': 'date', 'unit': 'unix_ms'}
        if start_axis:
            fields.append(('start', '<i8'))
            source['start_time'] = {'column': 'start', 'unit': 'unix_ms'}
        fields.extend((f'value_{j+1}', f'{byte_order}f8') for j in range(columns))
        shape = (rows,)
        data = b''.join(struct.pack('<q', axis[i])
                        + (struct.pack('<q', starts[i]) if start_axis else b'') + value
                        for i, value in enumerate(encoded))
    else:
        fields, shape = f'{byte_order}f8', (rows, columns)
        data = b''.join(encoded)
    header = repr(dict(descr=fields, fortran_order=False, shape=shape)).encode()
    header += b' ' * (-(len(header) + 11) % 64) + b'\n'
    path.write_bytes(b'\x93NUMPY\x01\x00' + struct.pack('<H', len(header)) + header + data)
    return source, b''.join(values), axis if timed else [], starts if start_axis else []


class NpyXorWordsTests(unittest.TestCase):
    def test_npy_bits_through_check_run_and_recover(self):
        cases = [(17, cols, True, False, op) for cols in (1, 4) for op in ('batch', 'online')]
        cases += [(selection, 1, True, start, op) for selection, start in ((7, False), (8, False), (8, True))
                  for op in ('batch', 'resume-seek')]
        for selection, columns, timed, start, operation in cases:
            with self.subTest(selection=selection, columns=columns, timed=timed,
                              start_axis=start, operation=operation), TemporaryDirectory() as tmp:
                directory = Path(tmp)
                source, values, axis, starts = write_window(directory / 'words.npy', columns,
                                                            timed=timed, start_axis=start)
                config = directory / 'config.json'
                params = {'operation': operation}
                if operation == 'resume-seek':
                    params.update(split_row=8, seek_row=8)
                config.write_text(json.dumps({'selection': selection, 'repetitions': 1,
                                              'params': params, 'input': {'source': source}}))
                self.assertEqual(check(config, ROOT)['shape'], (129, columns))
                output = directory / 'run'
                self.assertTrue(run(ROOT, config, output)['recovery_exact'])
                restored = directory / 'restored.bin'
                recover(ROOT, output, restored)
                self.assertEqual(restored.read_bytes(), values)
                for suffix, expected in (('.time.bin', axis), ('.start-time.bin', starts)):
                    path = restored.with_name(restored.name + suffix)
                    if expected:
                        self.assertEqual(path.read_bytes(), struct.pack(f'<{len(expected)}q', *expected))
                    else:
                        self.assertFalse(path.exists())
