"""Complete text mirrors and independent text parser regression inputs."""

import csv

import numpy as np

from tscb.inputs.typed_input import load

from .pool import ROOTS


def write_text(path, columns, values, delimiter=','):
    precision = 9 if values.dtype.itemsize <= 4 else 17

    def token(v):
        if values.dtype.kind != 'f':
            return str(int(v))
        return '-0.0' if v == 0 and np.signbit(v) else format(float(v), f'.{precision}g')

    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream, delimiter=delimiter)
        writer.writerow(columns)
        writer.writerows(map(token, row) for row in values.reshape(len(values), len(columns)))


def publish(root, entries):
    folder = root / ROOTS['v']
    for entry in entries:
        values = np.load(folder / entry['path'], mmap_mode='r', allow_pickle=False)
        relpath = f'csv_mirror/{entry["dataset_id"]}.csv'
        path = folder / relpath
        write_text(path, entry['columns'], values)
        spec = dict(path=str(path), format='csv', header=True, delimiter=',', decimal='.',
                    columns=entry['columns'], dtype=entry['dtype'])
        try:
            actual = load(dict(input_mode='typed', source=spec), need_masks=True, apply_operations=False)
            expected = load(dict(input_mode='typed', source=dict(path=str(folder / entry['path']), format='npy',
                                                                 dtype=entry['dtype'], columns=entry['columns'])),
                            need_masks=True, apply_operations=False)
            if (actual.values != expected.values or actual.columns != expected.columns or
                    actual.shape != expected.shape or actual.dtypes != expected.dtypes or
                    actual.missing['mask'] != expected.missing['mask']):
                raise ValueError('CSV values, columns, shape, dtype or masks differ from NPY')
        except ValueError as exc:
            path.unlink()
            yield entry, dict(status='error', reason=str(exc))
        else:
            entry.update(csv_path=relpath, csv_round_trip_verified=True)
            yield entry, dict(status='ok', rows=len(values), bytes=path.stat().st_size)


def text_fixtures(root, entries):
    eligible = [e for e in entries if e['layout'] == '1d_values' and e['row_count'] >= 256]
    for i in range(6):
        if i < len(eligible):
            entry = eligible[i]
            columns = entry['columns']
            values = np.load(root / ROOTS['v'] / entry['path'], mmap_mode='r', allow_pickle=False)[:256]
        else:
            columns = ['value_1']
            values = (np.arange(256) - 128).astype(('i4', 'f4', 'i8', 'f8', 'i2', 'f8')[i])
            if values.dtype.kind == 'f':
                values /= 16
        delim = ',' if i % 2 == 0 else '\t'
        name = f'fixture_{i + 1:02}' + ('.csv' if delim == ',' else '.txt')
        write_text(root / 'text_regression_fixtures' / name, columns, values, delim)
