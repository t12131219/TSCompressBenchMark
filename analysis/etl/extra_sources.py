"""Adapters for newly registered heterogeneous data sources."""

import bz2
import csv
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from .pool import slug, timestamp_order_stats
from .tables import number


def _rows(path, delimiter=','):
    with path.open(encoding='utf-8-sig', errors='replace', newline='') as stream:
        yield from csv.reader(stream, delimiter=delimiter)


def _number(text, decimal='.'):
    value = text.strip().replace(decimal, '.')
    if not value or value.lower() in {'null', 'na', 'n/a', '?', 'nan'}:
        return np.nan
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if np.isfinite(parsed) else None


def _timestamps(text, formats=()):
    try:
        value = datetime.fromisoformat(text.strip())
    except ValueError:
        for fmt in (*formats, '%Y/%m/%d %H:%M', '%Y/%m/%d %H:%M:%S', '%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%m/%d/%Y', '%Y-%m'):
            try:
                value = datetime.strptime(text.strip(), fmt)
                break
            except ValueError:
                continue
        else:
            return None
    return int((value if value.tzinfo else value.replace(tzinfo=timezone.utc)).timestamp() * 1000)


ETT = frozenset(f'ETT{scale}{index}.csv' for scale in 'hm' for index in (1, 2))
TFB_WIDE = frozenset(('electricity.csv', 'exchange_rate.csv', 'national_illness.csv', 'traffic.csv', 'weather.csv'))
LD = frozenset(f'LD{year}.txt' for year in range(2011, 2015))
TOKENS = ('', 'null', 'na', 'n/a', '?', 'nan')



_FORECAST_FREQ = dict(electricity='1h', exchange_rate='1d', national_illness='1w', traffic='1h', weather='10min')


def _forecast_meta(stem, columns):
    ett = stem.startswith('ETT')
    pems = stem.startswith('PEMS')
    illness = stem == 'national_illness'
    freq = ('1h' if stem.startswith('ETTh') else '15min' if stem.startswith(('ETTm', 'LD')) else
            '5min' if pems else _FORECAST_FREQ.get(stem))
    return dict(task='forecasting', freq=freq, seq_len=36 if illness else 96, pred_len=24 if illness else 12 if pems else 96,
                split_ratios=[0.6, 0.2, 0.2] if ett or pems else [0.7, 0.1, 0.2], target_columns=list(columns))

def _wide_rows(path, delimiter=','):
    rows = _rows(path, delimiter)
    header = next(rows, [])
    columns = [name.strip() or f'value_{i}' for i, name in enumerate(header[1:], 1)]
    return columns, rows


def _wide_record(row, width, decimal):
    if len(row) != width + 1:
        return None
    tick = _timestamps(row[0])
    values = [_number(cell, decimal) for cell in row[1:]]
    if tick is None or any(value is None for value in values):
        return None
    return tick, values


def _equivalent(path, canonical):
    from itertools import zip_longest

    columns, rows = _wide_rows(path)
    other_columns, other = _wide_rows(canonical)
    if not columns or columns != other_columns:
        return False, 0
    count = 0
    for left, right in zip_longest(rows, other):
        if left is None or right is None:
            return False, count
        if left != right:
            a, b = (_wide_record(row, len(columns), '.') for row in (left, right))
            if a is None or b is None or a[0] != b[0] or not np.array_equal(a[1], b[1], equal_nan=True):
                return False, count
        count += 1
    return bool(count), count


def _wide(pool, path, *, primary=False, meters=32):
    european = path.name in LD
    delimiter, decimal = (';', ',') if european else (',', '.')
    details = dict(parser='forecast_wide', format='txt' if european else 'csv', delimiter=delimiter,
                   decimal=decimal, skip_rows=1, missing_tokens=list(TOKENS), time_zone='UTC', time_unit='unix_ms')
    canonical = pool.source.parent / 'Forecast_TS' / path.name
    if primary and canonical.is_file():
        equal, count = _equivalent(path, canonical)
        if equal:
            reference = f'Forecast_TS/{path.name}'
            pool.record([path], 'skipped_duplicate', f'Equivalent to {reference}.')
            pool.parsed(path, 0, excluded=count + 1, duplicate_of=reference, status='skipped_duplicate', **details)
            return
    columns, rows = _wide_rows(path, delimiter)
    if not columns:
        pool.parsed(path, 0, errors=1, **details)
        return
    width = len(columns)
    ticks, batch = [], []
    errors = missing = 0
    with TemporaryDirectory(prefix='forecast_') as temporary:
        storage = Path(temporary) / 'values.f8'
        with storage.open('wb') as target:
            for row in rows:
                record = _wide_record(row, width, decimal)
                if record is None:
                    errors += 1
                    continue
                tick, values = record
                missing += not np.isfinite(values).all()
                ticks.append(tick)
                batch.append(values)
                if len(batch) == 1024:
                    np.asarray(batch, dtype='<f8').tofile(target)
                    batch.clear()
            np.asarray(batch, dtype='<f8').tofile(target)
        pool.parsed(path, len(ticks), len(ticks) * width, missing=missing, excluded=1, errors=errors,
                    timestamp_column=0, columns=columns, **details)
        if not ticks:
            return
        values = np.memmap(storage, dtype='<f8', mode='r', shape=(len(ticks), width))
        times = np.asarray(ticks, dtype='<i8')
        transform = 'parse_forecast_wide'
        ordering = timestamp_order_stats(times)
        if ordering['raw_out_of_order_count']:
            order = times.argsort(kind='stable')
            sorted_values = np.memmap(Path(temporary) / 'sorted.f8', dtype='<f8', mode='w+', shape=values.shape)
            for start in range(0, len(times), 1024):
                sorted_values[start:start + 1024] = values[order[start:start + 1024]]
            values, times = sorted_values, times[order]
            transform += '; sort_timestamp_stable'
        common = dict(times=times, files=[path], source_format=details['format'], transform=transform,
                      publish_all_missing=True, compact_stats=True, **ordering)
        pool.emit(path.stem, values, columns, downstream=_forecast_meta(path.stem, columns), **common)
        if european:
            for index, meter in enumerate(columns[:meters]):
                pool.emit(path.stem, values[:, index], [meter], name=f'{path.stem}__{meter}', physical_quantity=meter,
                          derived_from_multivariate=True, downstream=_forecast_meta(path.stem, [meter]), **common)


def forecast_ts(pool):
    for path in sorted(pool.source.iterdir()):
        if path.is_file() and path.name in ETT | TFB_WIDE | LD:
            _wide(pool, path)


def ett_benchmark(pool):
    for path in sorted(pool.source.rglob('*.csv')):
        if path.name in ETT:
            _wide(pool, path, primary=pool.prefer_forecast)


def tfb_multivariate(pool):
    for path in sorted(pool.source.rglob('*')):
        if path.name in TFB_WIDE and path.is_file():
            _wide(pool, path, primary=pool.prefer_forecast)
        elif path.name == 'solar_AL.txt' and path.is_file():
            matrix = np.loadtxt(path, delimiter=',', dtype='<f8', ndmin=2)
            pool.parsed(path, len(matrix), matrix.size, missing=int((~np.isfinite(matrix).all(axis=1)).sum()),
                        parser='headerless_numeric', format='txt', delimiter=',')
            pool.emit('solar_AL', matrix, files=[path], source_format='txt', temporal_index=True,
                      transform='parse_headerless_comma_table')


def tfb_pems(pool):
    from shutil import copyfileobj
    from zipfile import ZipFile

    axes = ['time', 'sensor', 'feature']
    for path in sorted(pool.source.rglob('*.npz')):
        with ZipFile(path) as archive, TemporaryDirectory(prefix='temporal_tensor_') as temporary:
            details = dict(parser='numpy_npz')
            for info in archive.infolist():
                if not info.is_dir() and info.filename != 'data.npy':
                    pool.file_counts(path, {}, member=info.filename, status='not_parsed')
            if 'data.npy' not in archive.namelist():
                pool.parsed(path, 0, errors=1, **details)
                continue
            storage = Path(temporary) / 'data.npy'
            with archive.open('data.npy') as stream, storage.open('wb') as target:
                copyfileobj(stream, target, length=1024 * 1024)
            tensor = np.load(storage, mmap_mode='r', allow_pickle=False)
            if tensor.ndim != 3 or not all(tensor.shape) or tensor.dtype.kind not in 'fiu':
                pool.parsed(path, 0, member='data.npy', status='error', **details)
                continue
            t, sensors, features = tensor.shape
            columns = [f's{i}__f{j}' for i in range(sensors) for j in range(features)]
            flat = tensor.reshape(t, sensors * features)
            missing = sum(int((~np.isfinite(batch).all(axis=1)).sum()) for batch in _batches(flat))
            pool.parsed(path, t, tensor.size, missing=missing, shape=list(tensor.shape),
                        source_dtype=tensor.dtype.str, axis_order=axes, member='data.npy', **details)
            entity = path.relative_to(pool.source).with_suffix('').as_posix()
            identity = f'{pool.source.name}/{entity}'
            shared = dict(files=[path], source_format='npz', source_members=['data.npy'], temporal_index=True,
                          observation_id=identity, split_group=identity, compact_stats=True,
                          downstream=_forecast_meta(path.stem, columns))
            parent = pool.emit(entity, flat, columns, name=f'{entity}__tensor', tensor_shape=tensor.shape,
                               axis_order=axes, transform='read_npz_data; preserve_temporal_3d', **shared)
            children = dict(shared, parent_dataset_id=parent['dataset_id'])
            pool.emit(entity, flat, columns, name=f'{entity}__flattened', flatten_order='sensor_major',
                      transform='read_npz_data; reshape_sensor_major', **children)
            for sensor in range(sensors):
                part = tensor[:, sensor, :]
                names = [f'f{i}' for i in range(features)]
                pool.emit(entity, part[:, 0] if features == 1 else part, names,
                          name=f'{entity}__sensor_{sensor}', sensor_index=sensor, derived_from_multivariate=features == 1,
                          transform='read_npz_data; slice_sensor_axis',
                          **dict(children, downstream=_forecast_meta(path.stem, names)))


def _batches(values):
    step = max(1, 1_000_000 // max(1, values.size // max(1, len(values))))
    for offset in range(0, len(values), step):
        yield values[offset:offset + step]


def public_bi(pool):
    from contextlib import ExitStack
    from itertools import chain, islice

    details = dict(parser='publicbi_numeric_columns', format='csv.bz2', delimiter='|', decimal='.',
                   compression='bz2', missing_tokens=list(TOKENS))
    # Spool lexical integers exactly until the column's full range and type are known.
    storage_dtype = np.dtype([('bits', '<u8'), ('kind', 'u1')])
    integer_max = (1 << 64) - 1

    for path in sorted(pool.source.rglob('*.csv.bz2')):
        with TemporaryDirectory(prefix='publicbi_') as temporary:
            count = missing = errors = excluded = 0
            with ExitStack() as stack:
                stream = stack.enter_context(bz2.open(path, 'rt', encoding='utf-8-sig', newline=''))
                rows = csv.reader(stream, delimiter='|')
                preview = list(islice(rows, 256))
                width = len(preview[0]) if preview else 0
                columns = _numeric_columns([row for row in preview if len(row) == width], range(width))
                storage = [Path(temporary) / f'{i}.bin' for i in columns]
                targets = [stack.enter_context(file.open('wb')) for file in storage]
                minimum = [0] * len(columns)
                maximum = [0] * len(columns)
                floating = [False] * len(columns)
                first_missing = [None] * len(columns)
                batch = np.empty((len(columns), 1024), dtype=storage_dtype)
                for row in chain(preview, rows):
                    if len(row) != width:
                        errors += 1
                        continue
                    if not columns:
                        excluded += 1
                        continue
                    try:
                        values = [number(row[i]) for i in columns]
                        if any(isinstance(v, int) and (not -(1 << 63) <= v <= integer_max or
                               (not floating[i] and min(v, minimum[i]) < 0 and max(v, maximum[i]) >= 1 << 63))
                               for i, v in enumerate(values)):
                            raise OverflowError('integer column cannot be stored as int64 or uint64')
                    except (ValueError, OverflowError):
                        errors += 1
                        continue
                    missing += None in values
                    for i, value in enumerate(values):
                        slot = count % batch.shape[1]
                        if value is None:
                            if first_missing[i] is None:
                                first_missing[i] = count
                            batch[i, slot] = (0, 0)
                        elif isinstance(value, int):
                            minimum[i], maximum[i] = min(minimum[i], value), max(maximum[i], value)
                            batch[i, slot] = (value & integer_max, 1 if value >= 0 else 2)
                        else:
                            floating[i] = True
                            batch[i, slot] = (np.float64(value).view('u8'), 3)
                    count += 1
                    if count % batch.shape[1] == 0:
                        for series, target in zip(batch, targets):
                            series.tofile(target)
                tail = count % batch.shape[1]
                if tail:
                    for series, target in zip(batch, targets):
                        series[:tail].tofile(target)
            pool.parsed(path, count, count * len(columns), missing=missing, excluded=excluded,
                        errors=errors, selected_columns=columns, **details)
            if not count:
                continue
            entity = path.relative_to(pool.source).as_posix()
            for i, (source_col, file) in enumerate(zip(columns, storage)):
                start = 0
                transform = 'stream_bz2_pipe_numeric_columns'
                if first_missing[i] is not None and count > 100_000:
                    start = min(max(0, first_missing[i] - 50_000), count - 100_000)
                    transform += '; select_missing_observation_window'
                stop = min(count, start + 100_000) if first_missing[i] is not None else count
                data = np.memmap(file, dtype=storage_dtype, mode='r', shape=(count,))[start:stop]
                dtype = (np.dtype('<f8') if floating[i] else np.dtype('<u8') if maximum[i] > (1 << 63) - 1 else
                         np.dtype('<i4') if -(1 << 31) <= minimum[i] and maximum[i] < (1 << 31) else np.dtype('<i8'))
                rule = {'kind': 'none'}
                sentinel = None
                if first_missing[i] is not None:
                    if floating[i]:
                        sentinel, rule = np.nan, {'kind': 'nan'}
                    else:
                        bounds = np.iinfo(dtype)
                        if minimum[i] <= bounds.min and maximum[i] >= bounds.max and dtype.itemsize == 4:
                            dtype, bounds = np.dtype('<i8'), np.iinfo('<i8')
                        if minimum[i] > bounds.min:
                            sentinel = int(bounds.min)
                        elif maximum[i] < bounds.max:
                            sentinel = int(bounds.max)
                        else:
                            from .missing_suite import unused_integer
                            observed = data['bits'][data['kind'] != 0].view(dtype)
                            sentinel = unused_integer(observed)
                        rule = {'kind': 'sentinel', 'value': sentinel}
                values = np.memmap(Path(temporary) / f'column_{i}.bin', dtype=dtype, mode='w+', shape=(len(data),))
                for offset in range(0, len(data), 65536):
                    part = data[offset:offset + 65536]
                    bits, kinds = part['bits'], part['kind']
                    dst = values[offset:offset + len(part)]
                    if floating[i]:
                        dst[:] = bits
                        dst[kinds == 2] = bits[kinds == 2].view('<i8')
                        dst[kinds == 3] = bits[kinds == 3].view('<f8')
                    else:
                        dst[:] = bits if dtype.kind == 'u' else bits.view('<i8')
                    if sentinel is not None:
                        dst[kinds == 0] = sentinel
                label = f'column_{source_col}'
                pool.emit(f'{entity}__{label}', values, [label], files=[path], raw=count, source_row_offset=start,
                          source_format='csv.bz2', compact_stats=True, semantics='non_temporal', transform=transform,
                          missing_rule=rule)
                del values


def _representative_paths(pool, suffix, limit, subject):
    from collections import defaultdict, deque

    groups = defaultdict(deque)
    for path in sorted(pool.source.rglob(f'*{suffix}')):
        groups[subject(path)].append(path)
    queues = deque(groups.values())
    for _ in range(limit):
        if not queues:
            break
        queue = queues.popleft()
        yield queue.popleft()
        if queue:
            queues.append(queue)
    for queue in queues:
        for path in queue:
            pool.parsed(path, 0, status='not_selected')
            pool.record([path], 'not_applicable', 'Outside the representative file selection.')


def cmu_mocap(pool, *, limit=128):
    for path in _representative_paths(pool, '.bvh', limit, lambda path: path.parent):
        details = dict(parser='bvh_motion', format='bvh', delimiter='whitespace', decimal='.')
        with path.open(encoding='utf-8-sig') as stream:
            channels, data = [], []
            skipped = errors = frames = 0
            for line in stream:
                skipped += 1
                fields = line.strip().split()
                if not fields:
                    continue
                if fields[0] in ('ROOT', 'JOINT'):
                    joint = fields[1]
                elif fields[0] == 'CHANNELS':
                    channels.extend(f'{joint}__{channel}' for channel in fields[2:])
                elif fields[0] == 'MOTION':
                    break
            count_line, interval_line = next(stream, ''), next(stream, '')
            skipped += bool(count_line) + bool(interval_line)
            try:
                count = int(count_line.split(':', 1)[1])
                interval = float(interval_line.split(':', 1)[1])
                if count < 1 or not channels or not np.isfinite(interval) or interval <= 0:
                    raise ValueError
            except (IndexError, ValueError):
                pool.parsed(path, 0, errors=sum(bool(line.strip()) for line in stream), excluded=skipped,
                            status='error', **details)
                pool.record([path], 'error', 'Invalid BVH frame or channel metadata.')
                continue
            for line in stream:
                fields = line.split()
                if not fields:
                    skipped += 1
                    continue
                frames += 1
                try:
                    if len(fields) != len(channels):
                        raise ValueError
                    data.append([float(field) for field in fields])
                except ValueError:
                    errors += 1
        details.update(columns=channels, frame_time_s=interval, declared_frames=count)
        if errors or frames != count:
            pool.parsed(path, 0, excluded=skipped + len(data), errors=errors, status='error', **details)
            pool.record([path], 'error', 'Frame or channel dimensions differ from the BVH header.')
            continue
        data = np.asarray(data, dtype='<f8')
        pool.parsed(path, len(data), data.size, missing=int((~np.isfinite(data).all(axis=1)).sum()),
                    excluded=skipped, **details)
        entity = path.relative_to(pool.source).with_suffix('').as_posix()
        pool.emit(entity, data, channels, rate=1 / interval, frame_time_s=interval, files=[path],
                  split_group=f'{pool.source.name}/{path.parent.relative_to(pool.source)}',
                  source_format='bvh', transform='parse_bvh_channels_and_motion')


def _numeric_columns(rows, indices):
    return [i for i in indices if any(np.isfinite(value) for row in rows if i < len(row)
                                      and (value := _number(row[i])) is not None)]


def vehicle_charge(pool):
    from itertools import chain, islice

    for path in sorted(pool.source.rglob('*.csv')):
        european = 'archive (34)' in path.relative_to(pool.source).parts[:-1]
        delimiter, decimal = (';', ',') if european else (',', '.')
        details = dict(parser='vehicle_charge', format='csv', delimiter=delimiter, decimal=decimal,
                       skip_rows=1, missing_tokens=list(TOKENS))
        rows = _rows(path, delimiter)
        header = next(rows, [])
        preview = list(islice(rows, 64))
        time_index = next((i for i in range(len(header)) if any(i < len(row) and
                          _timestamps(row[i], ('%d.%m.%Y %H:%M',)) is not None
                          for row in preview)), None)
        columns = [i for i in range(len(header)) if i != time_index and header[i].strip()
                   and any(i < len(row) and (value := _number(row[i], decimal)) is not None
                           and np.isfinite(value) for row in preview)]
        data, ticks = [], []
        errors = 0
        for row in chain(preview, rows):
            stamp = _timestamps(row[time_index], ('%d.%m.%Y %H:%M',)) if time_index is not None and len(row) == len(header) else None
            if not columns or len(row) != len(header) or (time_index is not None and stamp is None):
                errors += 1
                continue
            values = [_number(row[i], decimal) for i in columns]
            if any(value is None for value in values):
                errors += 1
                continue
            data.append(values)
            ticks.append(stamp)
        matrix = np.asarray(data, dtype='<f8').reshape(len(data), len(columns))
        pool.parsed(path, len(data), matrix.size, missing=int((~np.isfinite(matrix).all(axis=1)).sum()),
                    excluded=bool(header), errors=errors, **details)
        if data:
            times = None if time_index is None else np.asarray(ticks, dtype='<i8')
            ordering = timestamp_order_stats(ticks) if times is not None else {}
            gap_steps, period = [], None
            if times is not None:
                order = times.argsort(kind='stable')
                matrix, times = matrix[order], times[order]
                if errors:
                    deltas = np.diff(times)
                    positive = deltas[deltas > 0]
                    if positive.size:
                        period = int(positive.min())
                        gap_steps = positive[positive > period]
            pool.emit(path.relative_to(pool.source).with_suffix('').as_posix(), matrix, [header[i] for i in columns],
                      times=times, files=[path], source_format='csv', publish_all_missing=True,
                      gaps=len(gap_steps), max_gap=int((max(gap_steps) - 1) // period) if len(gap_steps) else 0,
                      **ordering, transform='parse_vehicle_charge' + ('; sort_timestamp_stable' if times is not None else ''))


def intel_berkeley(pool):
    columns = ['temperature', 'humidity', 'light', 'voltage']
    for path in sorted(pool.source.rglob('data.txt')):
        from collections import defaultdict

        groups = defaultdict(list)
        errors = missing = 0
        with path.open(encoding='utf-8-sig') as stream:
            for line in stream:
                fields = line.split()
                if not 4 <= len(fields) <= 8:
                    errors += 1
                    continue
                date, time, epoch, mote, *measurements = fields
                stamp = _timestamps(f'{date} {time}')
                values = [_number(text) for text in measurements]
                if stamp is None or not epoch.isdigit() or not mote.isdigit() or any(value is None for value in values):
                    errors += 1
                    continue
                values.extend([np.nan] * (4 - len(values)))
                missing += not np.isfinite(values).all()
                groups[mote].append((stamp, values))
        count = sum(map(len, groups.values()))
        pool.parsed(path, count, count * 4, missing=missing, errors=errors, parser='intel_mote_rows',
                    format='txt', delimiter='whitespace', decimal='.', missing_tokens=list(TOKENS))
        for mote, rows in sorted(groups.items()):
            ordering = timestamp_order_stats([t for t, _ in rows])
            rows.sort(key=lambda item: item[0])
            ticks, values = zip(*rows)
            pool.emit(mote, np.asarray(values, dtype='<f8'), columns, times=ticks, files=[path],
                      source_format='txt', publish_all_missing=True, transform='group_mote; sort_timestamp_stable', **ordering)


def phone_gyro(pool):
    for path in sorted(pool.source.rglob('phone_gyro_f64.bin')):
        size = path.stat().st_size
        if not size or size % 8:
            pool.parsed(path, 0, errors=1, parser='raw_float64', format='bin')
            pool.record([path], 'error', 'invalid file size for float64')
            continue
        values = np.memmap(path, dtype='<f8', mode='r')
        missing = sum(int((~np.isfinite(batch)).sum()) for batch in _batches(values))
        pool.parsed(path, values.size, values.size, missing=missing, parser='raw_float64', format='bin')
        pool.emit(path.stem, values, ['value'], files=[path], origin='binary_ieee754', source_format='bin',
                  transform='read_little_endian_float64_stream', semantics='non_temporal', compact_stats=True)


def geolife(pool, *, limit=256):
    def user(path):
        return path.parent.parent if path.parent.name.lower() == 'trajectory' else path.parent

    for path in _representative_paths(pool, '.plt', limit, user):
        rows = _rows(path)
        skipped = sum(next(rows, None) is not None for _ in range(6))
        data, times = [], []
        errors = missing = 0
        for row in rows:
            if len(row) != 7 or (tick := _timestamps(f'{row[5]} {row[6]}')) is None:
                errors += 1
                continue
            excel_days = _number(row[4])
            if excel_days is None or not np.isfinite(excel_days) or abs((excel_days - 25569) * 86_400_000 - tick) > 1000:
                errors += 1
                continue
            values = [_number(row[i]) for i in (0, 1, 3)]
            if any(value is None for value in values):
                errors += 1
                continue
            missing += not np.isfinite(values).all()
            times.append(tick)
            data.append(values)
        pool.parsed(path, len(data), len(data) * 3, missing=missing, errors=errors, excluded=skipped,
                    parser='geolife_plt', format='plt', delimiter=',', decimal='.', skip_rows=6,
                    timestamp_format='%Y-%m-%d %H:%M:%S', time_zone='UTC', timestamp_check='excel_days',
                    missing_tokens=list(TOKENS))
        if data:
            ticks = np.asarray(times, dtype='<i8')
            order = ticks.argsort(kind='stable')
            user_id = user(path).relative_to(pool.source).as_posix()
            pool.emit(path.relative_to(pool.source).with_suffix('').as_posix(), np.asarray(data, dtype='<f8')[order],
                      ['latitude', 'longitude', 'altitude_ft'], times=ticks[order], files=[path], source_format='plt',
                      split_group=f'{pool.source.name}/{user_id}', publish_all_missing=True,
                      **timestamp_order_stats(ticks),
                      transform='parse_geolife_plt; select_latitude_longitude_altitude; sort_timestamp_stable')


def iot_temperatures(pool):
    from collections import defaultdict

    groups = defaultdict(list)
    for path in sorted(pool.source.rglob('*.csv')):
        rows = _rows(path)
        header = next(rows, [])
        names = [name.strip().lower() for name in header]
        indices = [next((i for i, name in enumerate(names) if any(token in name for token in tokens)), None)
                   for tokens in (('date', 'time'), ('room',), ('out/in', 'in/out', 'inout', 'location'), ('temp',))]
        details = dict(parser='iot_temperature', format='csv', delimiter=',', decimal='.', skip_rows=1,
                       missing_tokens=list(TOKENS), timestamp_format='%d-%m-%Y %H:%M', time_zone='UTC')
        if None in indices:
            pool.parsed(path, 0, errors=sum(1 for _ in rows), excluded=bool(header), **details)
            continue
        date_i, room_i, io_i, value_i = indices
        errors = missing = count = 0
        for ordinal, row in enumerate(rows, 2):
            if len(row) != len(header):
                errors += 1
                continue
            stamp = _timestamps(row[date_i], ('%d-%m-%Y %H:%M',))
            value = _number(row[value_i])
            if stamp is None or value is None:
                errors += 1
                continue
            groups[row[room_i], row[io_i]].append((stamp, value, path, ordinal))
            count += 1
            missing += not np.isfinite(value)
        pool.parsed(path, count, count, missing=missing, errors=errors, excluded=1, **details)
    for (room, place), items in sorted(groups.items()):
        ordering = timestamp_order_stats([t for t, *_ in items])
        items.sort(key=lambda item: item[0])
        ticks, values, files, ordinals = zip(*items)
        file_indices = {path: i for i, path in enumerate(dict.fromkeys(files))}
        pool.emit(f'{room}__{place}', np.asarray(values, dtype='<f8'), ['temperature'], times=ticks,
                  files=file_indices, source_format='csv', publish_all_missing=True,
                  source_rows=[[file_indices[path], ordinal] for path, ordinal in zip(files, ordinals)],
                  transform='group_room_in_out; sort_timestamp_stable', **ordering)


def heterogeneous_csv(pool):
    from collections import defaultdict
    from itertools import chain, islice

    source = pool.source.name
    unix = source in ('Smoke-Detection-IoT', 'REDD-Part')
    classic = source == 'Classic-TS-Reduction'
    paths = sorted(pool.source.rglob('*.csv'))
    for path in paths:
        rows = _rows(path)
        first = next(rows, [])
        headerless = classic and any(cell.strip() and _number(cell) is not None for cell in first)
        header = [f'value_{i}' for i in range(len(first))] if headerless else first
        names = [name.strip().lower() for name in header]
        preview = list(islice(chain([first] if headerless else (), rows), 64))
        details = dict(parser=source, format='csv', delimiter=',', decimal='.', skip_rows=int(not headerless),
                       missing_tokens=list(TOKENS))
        time_i = next((i for i, name in enumerate(names) if name in ('utc', 'time', 'timestamp', 'date', 'datetime', 'month')), None)
        groups_i = [i for i, name in enumerate(names) if name in ('wconfid', 'pctid', 'device', 'house')]
        numeric = _numeric_columns(preview, (i for i, name in enumerate(names) if i not in groups_i and i != time_i
                                   and name and name not in ('id', 'index', 'unnamed: 0', 'cnt')))
        if source == 'UCI-Accelerometer':
            numeric = [names.index(axis) for axis in ('x', 'y', 'z') if axis in names]
        elif classic:
            numeric = numeric[-1:]
        if not numeric or (unix and time_i is None):
            pool.parsed(path, 0, errors=len(preview) + sum(1 for _ in rows),
                        excluded=bool(header) and not headerless, **details)
            continue
        groups = defaultdict(list)
        count = errors = missing = 0
        sales = source == 'GVGS-JPSales'
        if sales:
            details['missing_tokens'].append('tbd')
        alarm = None
        if source == 'Smoke-Detection-IoT' and 'fire alarm' in names:
            alarm_column = names.index('fire alarm')
            if alarm_column not in numeric:
                numeric.append(alarm_column)
            alarm = numeric.index(alarm_column)
        for row in chain(preview, rows):
            if len(row) != len(header):
                errors += 1
                continue
            stamp = None
            if time_i is not None:
                if unix:
                    seconds = _number(row[time_i])
                    stamp = round(seconds * 1000) if seconds is not None and np.isfinite(seconds) else None
                else:
                    stamp = _timestamps(row[time_i])
                if stamp is None:
                    errors += 1
                    continue
            values = [np.nan if sales and row[i].strip().lower() == 'tbd' else _number(row[i]) for i in numeric]
            if any(value is None for value in values) or (alarm is not None and values[alarm] not in (0, 1)):
                errors += 1
                continue
            count += 1
            missing += not np.isfinite(values).all()
            groups[tuple(row[i] for i in groups_i)].append((stamp, values))
        pool.parsed(path, count, count * len(numeric), missing=missing, errors=errors,
                    excluded=bool(header) and not headerless, **details)
        for key, records in sorted(groups.items()):
            ordering = timestamp_order_stats([t for t, _ in records]) if time_i is not None else {}
            if time_i is not None:
                records.sort(key=lambda item: item[0])
            ticks, data = zip(*records)
            matrix = np.asarray(data, dtype='<f8')
            if source == 'REDD-Part' and np.isfinite(matrix).all() and np.equal(matrix, np.trunc(matrix)).all():
                matrix = matrix.astype('<i8')
            basename = path.relative_to(pool.source).with_suffix('').as_posix()
            entity = '__'.join((basename, *key))
            emit = dict(times=ticks if time_i is not None else None, files=[path], source_format='csv',
                        publish_all_missing=True, **ordering)
            transform = 'parse_csv' + ('; convert_unix_s_to_ms' if unix else '')
            if time_i is not None:
                transform += '; sort_timestamp_stable'
            values = matrix[:, 0] if len(numeric) == 1 else matrix
            if alarm is not None:
                suffix = '' if len(groups) == 1 and len(paths) == 1 else f'__{slug(entity)}'
                label_path = pool.write_downstream_label(f'anomaly/smoke_detection_iot{suffix}__alarm_mask.npy',
                                                        matrix[:, alarm].astype(bool))
                keep = [i for i in range(len(numeric)) if i != alarm]
                values, numeric_columns = matrix[:, keep], [numeric[i] for i in keep]
                emit.update(label_path=label_path, downstream=dict(task='anomaly_detection'))
            else:
                numeric_columns = numeric
            if numeric_columns:
                pool.emit(entity, values, [header[i] for i in numeric_columns], transform=transform, **emit)


def food_prices(pool):
    preferred = ('mp_month', 'mp_year', 'mp_price', 'month', 'year', 'price', 'usdprice', 'price_usd')
    for path in sorted(pool.source.rglob('wfpvam_foodprices.csv')):
        rows = _rows(path)
        header = next(rows, [])
        names = [name.strip().lower() for name in header]
        numeric_i = [i for i, name in enumerate(names) if name in preferred]
        details = dict(parser='wfp_food_prices', format='csv', delimiter=',', decimal='.', skip_rows=1,
                       missing_tokens=list(TOKENS))
        if not numeric_i:
            pool.parsed(path, 0, errors=1, **details)
            continue
        records = []
        count = missing = errors = 0
        for row in rows:
            if len(row) != len(header):
                errors += 1
                continue
            vals = []
            bad = False
            for idx in numeric_i:
                val = _number(row[idx])
                if val is None:
                    bad = True
                    break
                vals.append(val)
            if bad:
                errors += 1
                continue
            count += 1
            missing += sum(not np.isfinite(v) for v in vals)
            records.append(vals)
        pool.parsed(path, count, count, missing=missing, errors=errors, excluded=1, **details)
        if not records:
            continue
        matrix = np.asarray(records, dtype='<f8')
        cols = [header[i].strip() for i in numeric_i]
        values = matrix[:, 0] if len(cols) == 1 else matrix
        pool.emit(path.stem, values, cols, files=[path], source_format='csv',
                  transform='keep_whole_table_no_category_split', semantics='non_temporal')
