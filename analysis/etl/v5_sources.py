"""Adapters for binary observations, labeled benchmarks and large trace archives."""

from array import array
from collections import Counter, defaultdict
from contextlib import contextmanager
import csv
import gzip
import io
from itertools import chain, zip_longest
import json
from math import isfinite
from pathlib import PurePosixPath
import re
import shutil
import tarfile
from tempfile import TemporaryFile
from zipfile import ZipFile

import numpy as np

from .decoders import iter_xlsx_rows, read_edf, read_ligo_hdf5, read_netcdf3, read_parquet_columns
from .pool import slug, timestamp_order_stats
from .tables import stamp


def _text(stream):
    return io.TextIOWrapper(stream, encoding='utf-8-sig', newline='')


@contextmanager
def _tar_csv(archive, member):
    with archive.extractfile(member) as stream:
        first = next(stream, b'').decode('utf-8-sig')
        yield csv.reader(chain([first], (line.decode('utf-8') for line in stream)))


def _zips(pool):
    return sorted(pool.source.rglob('*.zip'))


def _members(archive, suffix):
    return sorted(n for n in archive.namelist() if n.lower().endswith(suffix) and '__MACOSX/' not in n)


@contextmanager
def _inner(archive, member):
    # A disk-backed seekable file avoids repeated decompression when reading ZIP directories.
    with archive.open(member) as stream, TemporaryFile() as local:
        shutil.copyfileobj(stream, local, length=1024 * 1024)
        local.seek(0)
        with ZipFile(local) as inner:
            yield inner


def _number(value):
    return float(value) if value.strip() else np.nan


def _tick(value):
    value = stamp(value)
    if value is None:
        raise ValueError('invalid timestamp')
    return value


def _header(reader, names):
    row = next(reader, [])
    header = [c.strip().lower() for c in row]
    if all(c.lower() in header for c in names):
        return [header.index(c.lower()) for c in names], reader, 1
    raise ValueError(f'expected CSV columns {names!r}; found {row!r}')


class _Columns:
    """Accumulate typed observations without retaining Python objects per row."""

    def __init__(self, types):
        self.data = [array(t) for t in types]

    def append(self, row):
        for col, value in zip(self.data, row, strict=True):
            col.append(value)

    def __len__(self):
        return len(self.data[0])

    def arrays(self):
        return [np.asarray(col) for col in self.data]


def _counts(pool, path, data, *, errors=0, excluded=0, member=None, **details):
    cols = data.arrays() if isinstance(data, _Columns) else data
    missing = np.zeros(len(cols[0]), dtype=bool)
    for col in cols:
        if col.dtype.kind == 'f':
            missing |= ~np.isfinite(col)
    pool.parsed(path, len(missing), len(missing) * len(cols), missing=int(missing.sum()),
                excluded=excluded, errors=errors, member=member, **details)


def _collect(pool, path, rows, parse, types, *, excluded=0, member=None):
    data = _Columns(types)
    errors = 0
    for row in rows:
        try:
            values = parse(row)
            data.append(values)
        except (ValueError, IndexError, OverflowError):
            errors += 1
    _counts(pool, path, data, errors=errors, excluded=excluded, member=member)
    return data.arrays()


def _series(pool, entity, cols, names, *, times=None, labels=None, label_file=None, **options):
    if not cols or not len(cols[0]):
        return
    if times is not None:
        raw_order = timestamp_order_stats(times)
        for key, value in raw_order.items():
            options.setdefault(key, value)
        if raw_order['raw_out_of_order_count']:
            order = np.argsort(times, kind='stable')
            times, cols = times[order], [col[order] for col in cols]
            if labels is not None:
                labels = labels[order]
    if labels is not None:
        options['label_path'] = pool.write_downstream_label(label_file, labels)
    options.setdefault('split_group', f'{pool.source.name}/{entity}')
    pool.series(entity, cols, names, times=times, **options)


_BUOY_FLOATS = ('wind_spd', 'gust', 'wave_height', 'dominant_wpd', 'average_wpd', 'air_pressure',
                'air_temperature', 'sea_surface_temperature', 'dewpt_temperature', 'visibility')
_BUOY_INTS = ('wind_dir', 'mean_wave_dir')


def ndbc_netcdf(pool):
    groups = defaultdict(list)
    for path in sorted(pool.source.rglob('*.nc')):
        if match := re.fullmatch(r'(.+)h\d{4}', path.stem):
            groups[match[1]].append(path)
    for buoy, files in groups.items():
        chunks = defaultdict(list)
        for path in files:
            fields = read_netcdf3(path)
            times = fields['time'][0].astype('i8') * 1000
            missing = np.zeros(len(times), dtype=bool)
            for name in (*_BUOY_FLOATS, *_BUOY_INTS):
                if name not in fields:
                    continue
                values, attrs = fields[name]
                integer = name in _BUOY_INTS
                values = values.astype('i4' if integer else 'f4', copy=True)
                invalid = ~np.isfinite(values)
                for key in ('_FillValue', 'missing_value'):
                    if key in attrs:
                        invalid |= np.isin(values, np.atleast_1d(attrs[key]))
                values[invalid] = np.iinfo('i4').min if integer else np.nan
                missing |= invalid
                chunks[name].append((times, values))
            pool.parsed(path, len(times), len(times) * sum(n in fields for n in (*_BUOY_FLOATS, *_BUOY_INTS)),
                        missing=int(missing.sum()), parser='netcdf3')
        # Variables absent in some years retain their own observation ranges.
        for name, batches in chunks.items():
            times, vals = map(np.concatenate, zip(*batches))
            integer = name in _BUOY_INTS
            sentinel = int(np.iinfo('i4').min)
            rule = {'kind': 'sentinel', 'value': sentinel} if integer else {'kind': 'nan'}
            valid = vals != sentinel if integer else np.isfinite(vals)
            origin = 'integer_native' if integer else 'binary_ieee754'
            _series(pool, buoy, [vals], [name], times=times, files=files, missing_rules=[rule], origin=origin)
            if not valid.all() and valid.any():
                _series(pool, buoy, [vals[valid]], [name], times=times[valid], files=files, origin=origin,
                        raw=len(times), missing_policy='drop_missing', transform='decode_netcdf3; select_observed_rows',
                        **timestamp_order_stats(times))


def evalimplsts_wind(pool):
    downstream = dict(task='forecasting', freq='2s', seq_len=144, pred_len=72,
                      target_columns=['active power', 'wind speed'],
                      split_ratios='train:wind.parquet/test:test_wind.parquet')
    for path in sorted(pool.source.rglob('*.parquet')):
        cols = read_parquet_columns(path)
        times = cols.pop('datetime') // 1000
        _counts(pool, path, list(cols.values()), parser='parquet')
        _series(pool, path.stem, list(cols.values()), list(cols), times=times, files=[path],
                rate=0.5, origin='binary_ieee754', split_group='EvalImpLSTS-Wind/wind_turbine',
                downstream=downstream)


def ligo_strain(pool):
    for path in sorted(pool.source.rglob('*.hdf5')):
        data = read_ligo_hdf5(path)
        event = path.parent.name
        values = data['strain']
        _counts(pool, path, [values], parser='gwosc_hdf5')
        pool.emit(f'{event}/{path.stem}', values, ['strain'], files=[path], origin='binary_ieee754',
                  compact_stats=True, rate=data['rate_hz'], semantics='regular_exact',
                  source_time_unit='unix_us', start_unix_us=data['start_unix_us'],
                  split_group=f'LIGO-GWOSC-Strain/{event}_{data["detector"]}')


def _round_robin(groups, limit, depth=None):
    for i in range(depth if depth is not None else max(map(len, groups.values()), default=0)):
        for key in sorted(groups):
            if limit and i < len(groups[key]):
                yield key, groups[key][i]
                limit -= 1
        if not limit:
            break


def physionet_edf(pool):
    eeg = pool.source.name == 'PhysioNet-EEGMMIDB'
    groups = defaultdict(list)
    for path in sorted(pool.source.rglob('*.edf')):
        if not eeg and not path.stem.upper().endswith('PSG'):
            pool.record([path], 'not_applicable', 'Sleep stage annotations')
            continue
        subject = path.stem[:4] if eeg else path.stem[:5]
        groups[subject].append(path)
    if eeg and len(groups) > 1:
        for i, (subject, runs) in enumerate(sorted(groups.items())):
            offset = i % len(runs)
            groups[subject] = runs[offset:] + runs[:offset]
    for subject, path in _round_robin(groups, 60 if eeg else 24, 2 if eeg else None):
        record = read_edf(path)
        by_rate = defaultdict(list)
        for channel in record['channels']:
            by_rate[channel['rate_hz']].append(channel)
        pool.parsed(path, sum(len(c['adc']) for c in record['channels']), parser='edf', count_unit='samples')
        for rate, channels in sorted(by_rate.items(), reverse=True):
            def emit(group, name, derived=False):
                def combine(columns):
                    return columns[0] if len(columns) == 1 else np.column_stack(columns)

                names = [c['name'] for c in group]
                for suffix, values, origin in (
                    ('adc_i16', lambda: combine([c['adc'] for c in group]), 'integer_adc'),
                    ('adc_u16', lambda: combine([(c['adc'].astype('i4') - c['dig_min']).astype('u2')
                                                for c in group]), 'offset_integer_adc'),
                    ('phys_f64', lambda: combine([c['physical'] for c in group]), 'calibrated_adc'),
                ):
                    pool.emit(path.stem, values(), names, name=f'{path.stem}__{name}__{suffix}', rate=rate,
                              files=[path], origin=origin, source_dtype='int16', compact_stats=True,
                              semantics='regular_exact', start_unix_ms=record['start_unix_ms'],
                              split_group=f'{pool.source.name}/{subject}', derived_from_multivariate=derived)

            emit(channels, f'{rate:g}Hz')
            if eeg and len(channels) > 1:
                for c in channels[:4]:
                    emit([c], c['name'], True)


def _anomaly_label(pool, prefix, name, mask):
    return pool.write_downstream_label(f'anomaly/{prefix}__{slug(name)}__anomaly_mask.npy', mask)


def smd_server(pool):
    for path in sorted(pool.source.rglob('machine-*.txt')):
        if path.parent.name == 'train':
            pool.record([path], 'not_applicable', 'Official training split')
        if path.parent.name != 'test':
            continue
        labels = path.parent.parent / 'test_label' / path.name
        data = _Columns('d' * 38 + 'b')
        errors = label_errors = 0
        with path.open() as stream, labels.open() as annotated:
            for row, label in zip_longest(csv.reader(stream), csv.reader(annotated)):
                values = flag = None
                try:
                    values = tuple(map(_number, _fixed_csv(row or [], 38)))
                except ValueError:
                    errors += 1
                try:
                    flag = _binary_label(_fixed_csv(label or [], 1)[0])
                except ValueError:
                    label_errors += 1
                if values is not None and flag is not None:
                    data.append((*values, flag))
        *cols, mask = data.arrays()
        _counts(pool, path, cols, errors=errors, excluded=label_errors)
        pool.parsed(labels, len(mask), len(mask), errors=label_errors, excluded=errors)
        label_path = _anomaly_label(pool, 'smd', path.stem, mask.astype(bool))
        _series(pool, path.stem, cols, [f'value_{i + 1}' for i in range(len(cols))], scalars=False,
                files=[path, labels], label_path=label_path, downstream=dict(task='anomaly_detection', split='test'))


def _invalid_row():
    raise ValueError('incorrect number of fields')



def _binary_label(value):
    flag = float(value)
    if flag not in (0, 1):
        raise ValueError('expected a binary anomaly label')
    return int(flag)


def tsb_ad(pool):
    multi = pool.source.name.endswith('-M')
    for path in _zips(pool):
        with ZipFile(path) as archive:
            for member in _members(archive, '.csv'):
                entity = PurePosixPath(member).stem
                with _text(archive.open(member)) as stream:
                    reader = csv.reader(stream)
                    header = [c.strip() for c in next(reader, [])]
                    if 'label' not in [c.lower() for c in header] or len(header) < 2:
                        pool.parsed(path, 0, errors=1, member=member)
                        continue
                    label = [c.lower() for c in header].index('label')
                    features = [i for i in range(len(header)) if i != label]
                    names = [header[i] for i in features]
                    cols = _collect(pool, path, reader, lambda r: (*(_number(r[i]) for i in features),
                                                                   _binary_label(r[label])),
                                    'd' * len(names) + 'b', member=member, excluded=1)
                match = re.search(r'_tr_(\d+)(?:_|$)', entity, re.I)
                _series(pool, entity, cols[:-1], names, scalars=not multi or len(names) <= 6,
                        files=[path], source_member=member, labels=cols[-1].astype(bool),
                        label_file=f'anomaly/{pool.source.name.lower()}__{slug(entity)}__anomaly_mask.npy',
                        downstream=dict(task='anomaly_detection', split_train_end=int(match[1]) if match else None))



def _ucr_values(pool, path, member, stream):
    values = array('d')
    errors = excluded = missing = 0
    for line in stream:
        fields = line.split()
        if not fields:
            excluded += 1
            continue
        # Some files place the entire series on one line. Each token has its own index.
        for token in fields:
            try:
                value = float(token)
            except ValueError:
                errors += 1
                value = np.nan
            else:
                missing += not isfinite(value)
            values.append(value)
    pool.parsed(path, len(values) - errors, len(values) - errors, errors=errors, missing=missing,
                excluded=excluded, member=member)
    return np.asarray(values)


def ucr_anomaly(pool):
    for path in _zips(pool):
        with ZipFile(path) as archive:
            for member in _members(archive, '.txt'):
                if 'UCR_Anomaly_FullData' not in PurePosixPath(member).parts:
                    continue
                entity = PurePosixPath(member).stem
                match = re.fullmatch(r'\d+_UCR_Anomaly_.+_(\d+)_(\d+)_(\d+)', entity, re.I)
                if not match:
                    pool.parsed(path, 0, errors=1, member=member)
                    continue
                with _text(archive.open(member)) as stream:
                    vals = _ucr_values(pool, path, member, stream)
                train, start, end = map(int, match.groups())
                mask = np.zeros(len(vals), dtype=bool)
                mask[start:end + 1] = True
                _series(pool, entity, [vals], ['value'], files=[path], source_member=member, labels=mask,
                        label_file=f'anomaly/ucr__{slug(entity)}__anomaly_mask.npy',
                        downstream=dict(task='anomaly_detection', train_end=train, anomaly_start=start, anomaly_end=end))


def nab_anomaly(pool):
    for path in _zips(pool):
        with ZipFile(path) as archive:
            label_member = next(n for n in archive.namelist() if n.endswith('/labels/combined_windows.json'))
            with archive.open(label_member) as stream:
                windows = json.load(stream)
            for member in _members(archive, '.csv'):
                _, sep, entity = member.partition('/data/')
                if not sep:
                    continue
                with _text(archive.open(member)) as stream:
                    indexes, rows, excluded = _header(csv.reader(stream), ('timestamp', 'value'))
                    t, v = indexes
                    times, vals = _collect(pool, path, rows, lambda r: (_tick(r[t]), _number(r[v])),
                                           'qd', member=member, excluded=excluded)
                if entity not in windows:
                    pool.parsed(path, 0, errors=1, member=member, notes='NAB anomaly windows are absent')
                    continue
                intervals = windows[entity]
                mask = np.zeros(len(times), dtype=bool)
                for begin, end in intervals:
                    mask |= (times >= _tick(begin)) & (times <= _tick(end))
                _series(pool, entity, [vals], ['value'], times=times, files=[path], source_member=member,
                        labels=mask, label_file=f'anomaly/nab__{slug(entity)}__anomaly_mask.npy',
                        downstream=dict(task='anomaly_detection', n_windows=len(intervals)))


def tcpdbench(pool):
    for path in _zips(pool):
        with ZipFile(path) as archive:
            label_member = next(n for n in archive.namelist() if n.endswith('/annotations.json'))
            with archive.open(label_member) as stream:
                annotations = json.load(stream)
            for member in _members(archive, '.json'):
                parts = PurePosixPath(member).parts
                name = PurePosixPath(member).stem
                if len(parts) < 3 or parts[-3:-1] != ('datasets', name):
                    continue
                with archive.open(member) as stream:
                    dataset = json.load(stream)
                series = dataset['series']
                cols = [np.asarray(s['raw'], dtype='f8') for s in series]
                names = [s.get('label') or f'value_{i + 1}' for i, s in enumerate(series)]
                _counts(pool, path, cols, member=member)
                if name not in annotations:
                    pool.parsed(path, 0, errors=1, member=member, notes='TCPD annotator data are absent')
                    continue
                labels = annotations[name]
                label_path = pool.write_downstream_label(f'changepoint/tcpdbench__{slug(name)}.json', labels)
                _series(pool, name, cols, names, files=[path], source_member=member, scalars=False,
                        label_path=label_path, downstream=dict(task='changepoint_detection', n_annotators=len(labels)))


def _trace(pool, path, rows, key_of, parse, types, buckets, *, limit=None, selected=None,
           member=None, excluded=0, row_cap=None):
    """Keep only selected histories while accounting for all streamed rows."""
    kept = missing = errors = 0
    for row in rows:
        try:
            key = key_of(row)
            if not key:
                raise ValueError('empty entity identifier')
            if selected is not None and key not in selected or (
                    limit is not None and key not in buckets and len(buckets) >= limit):
                excluded += 1
                continue
            if key in buckets and row_cap is not None and len(buckets[key]) >= row_cap:
                excluded += 1
                continue
            record = parse(row)
        except (ValueError, IndexError, OverflowError):
            errors += 1
            continue
        if key not in buckets:
            buckets[key] = _Columns(types)
        buckets[key].append(record)
        kept += 1
        missing += any(isinstance(x, float) and not isfinite(x) for x in record)
    pool.parsed(path, kept, kept * len(types), missing=missing, excluded=excluded, errors=errors, member=member)


def _fixed_csv(row, width):
    if len(row) != width:
        return _invalid_row()
    return row


def alibaba_cluster_2018(pool):
    names = ['cpu_util', 'mem_util', 'net_in', 'net_out', 'disk_io']
    buckets = {}
    files = sorted(pool.source.rglob('machine_usage.tar.gz'))
    for meta in sorted(pool.source.rglob('machine_meta.tar.gz')):
        pool.record([meta], 'not_applicable', 'Machine inventory')
    for path in files:
        with tarfile.open(path, 'r|gz') as archive:
            for member in archive:
                if member.isfile() and member.name.endswith('.csv'):
                    with _tar_csv(archive, member) as rows:
                        _trace(pool, path, rows, lambda r: r[0],
                               lambda r: (int(r[1]) * 1000, *map(_number, (r[2], r[3], r[6], r[7], r[8]))),
                               'qddddd', buckets, limit=32, member=member.name)
    for machine, data in buckets.items():
        times, *cols = data.arrays()
        _series(pool, machine, cols, names, times=times, files=files)


def azure_vm_2019(pool):
    buckets = {}
    files = sorted(pool.source.rglob('vm_cpu_readings-file-*.csv.gz'))
    for meta in sorted(pool.source.rglob('vmtable.csv.gz')):
        pool.record([meta], 'not_applicable', 'Virtual machine inventory')
    for path in files:
        with gzip.open(path, 'rt', newline='') as stream:
            _trace(pool, path, csv.reader(stream), lambda r: r[1],
                   lambda r: (int(r[0]) * 1000, *_cpu_readings(r)), 'qddd', buckets, limit=48)
    for vm, data in buckets.items():
        times, *cols = data.arrays()
        _series(pool, vm, cols, ['min_cpu', 'max_cpu', 'avg_cpu'], times=times, files=files,
                split_group=f'Azure-VM-Traces-2019/{vm[:12]}')


def _cpu_readings(row):
    return tuple(map(_number, _fixed_csv(row, 5)[2:]))


def azure_functions_2019(pool):
    for path in sorted(pool.source.rglob('azurefunctions-dataset2019.tar.xz')):
        buckets = {}
        with tarfile.open(path, 'r|xz') as archive:
            for member in archive:
                match = re.search(r'invocations_per_function_md\.anon\.d(\d+)\.csv$', member.name)
                if not member.isfile() or not match or not 1 <= int(match[1]) <= 3:
                    continue
                day = int(match[1]) - 1
                with _tar_csv(archive, member) as reader:
                    header = next(reader, [])
                    f = header.index('HashFunction')
                    minutes = [i for i, name in enumerate(header) if name.isdigit()]
                    rows = errors = 0
                    excluded = 1
                    for r in reader:
                        if len(r) != len(header) or not r[f]:
                            errors += 1
                            continue
                        key = r[f]
                        if key not in buckets and len(buckets) >= 64:
                            excluded += 1
                            continue
                        try:
                            values = np.array([int(r[i]) for i in minutes], dtype='i8')
                        except (ValueError, OverflowError):
                            errors += 1
                            continue
                        record = buckets.setdefault(key, {})
                        if day in record:
                            record[day] += values
                        else:
                            record[day] = values
                        rows += 1
                pool.parsed(path, rows, rows * len(minutes), excluded=excluded, errors=errors, member=member.name)
        last_day = max((max(days) for days in buckets.values()), default=-1)
        for key, days in buckets.items():
            # Missing function rows in a day's invocation table represent zero invocations.
            width, = {len(v) for v in days.values()}
            empty = np.zeros(width, dtype='i8')
            counts = np.concatenate([days.get(day, empty) for day in range(last_day + 1)])
            if counts.max(initial=0) <= np.iinfo('i4').max:
                counts = counts.astype('i4')
            _series(pool, key, [counts], ['invocations'], files=[path], rate=1 / 60,
                    origin='integer_native', split_group=f'Azure-Functions-2019/{key[:12]}')


_KLINE_NAMES = ('open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time', 'quote_volume',
                'count', 'taker_buy_volume', 'taker_buy_quote_volume', 'ignore')
_TRADE_NAMES = ('trade_id', 'price', 'qty', 'quote_qty', 'time_ms', 'is_buyer_maker', 'is_best_match')
_SPOT_CAP = 2_000_000


def _binance(pool, spot):
    groups = defaultdict(list)
    for path in _zips(pool):
        symbol = path.stem.split('-')[0] if spot or path.parent == pool.source else path.parent.name
        groups[symbol].append(path)
    for symbol, files in groups.items():
        names = ['price', 'qty', 'quote_qty'] if spot else [n for n in _KLINE_NAMES[1:] if n not in ('close_time', 'ignore')]
        types = 'q' + ''.join('q' if n == 'count' else 'd' for n in names)
        batches = []
        source_rows = 0
        remaining = _SPOT_CAP
        time_unit = 'unix_ms'
        for path in files:
            with ZipFile(path) as archive:
                for member in _members(archive, '.csv'):
                    with _text(archive.open(member)) as stream:
                        reader = csv.reader(stream)
                        schema = _TRADE_NAMES if spot else _KLINE_NAMES
                        first = next(reader, [])
                        header = [c.strip().lower() for c in first]
                        has_header = bool(first) and header[0] in {schema[0], 'id', 'open time'}
                        if not has_header and first:
                            reader = chain([first], reader)
                        indexes = [schema.index(n) for n in (('time_ms',) if spot else ('open_time',)) + tuple(names)]
                        seen = skipped = errors = 0
                        data = _Columns(types)
                        for row in reader:
                            seen += 1
                            if spot and remaining == 0:
                                # Binance exports one record per line; count the unselected remainder.
                                skipped = 1 + sum(1 for _ in stream)
                                seen += skipped - 1
                                break
                            try:
                                record = tuple(int(row[i]) if t == 'q' else _number(row[i])
                                               for i, t in zip(indexes, types))
                            except (ValueError, IndexError, OverflowError):
                                errors += 1
                                continue
                            data.append(record)
                            if spot:
                                remaining -= 1
                        source_rows += seen
                        _counts(pool, path, data, errors=errors, excluded=skipped + has_header, member=member,
                                source_rows=seen)
                        cols = data.arrays()
                        ticks = cols[0]
                        if spot and len(ticks) and ticks.max() >= 10**14:
                            # Recent spot exports may use microseconds; keep that precision.
                            if time_unit == 'unix_ms':
                                for batch in batches:
                                    batch[0] *= 1000
                                time_unit = 'unix_us'
                            ticks[ticks < 10**14] *= 1000
                        elif spot and time_unit == 'unix_us':
                            ticks *= 1000
                        batches.append(cols)
        if batches:
            times, *cols = map(np.concatenate, zip(*batches))
            _series(pool, symbol, cols, names, times=times, files=files, compact_stats=True,
                    time_unit=time_unit, source_rows=source_rows, raw=source_rows)


def binance_futures_klines(pool):
    _binance(pool, False)


def binance_spot_trades(pool):
    _binance(pool, True)


def usgs_geomag(pool):
    groups = defaultdict(list)
    for path in sorted(pool.source.rglob('*.sec.gz')):
        station = re.match(r'[A-Za-z]{3}', path.name)
        if station:
            groups[station[0].upper()].append(path)
    for station, files in groups.items():
        batches = []
        names = None
        for path in files:
            with gzip.open(path, 'rt') as stream:
                excluded = 0
                for line in stream:
                    if not line.rstrip().endswith('|'):
                        raise ValueError(f'{path}: IAGA header is absent')
                    excluded += 1
                    header = line.split()
                    if header[:3] == ['DATE', 'TIME', 'DOY']:
                        columns = header[3:7]
                        break
                else:
                    pool.parsed(path, 0, excluded=excluded, errors=1)
                    continue
                if names is None:
                    names = columns
                if names != columns:
                    raise ValueError(f'{path}: inconsistent IAGA magnetic components')

                def parse(line):
                    row = line.split()
                    values = [float(row[i]) for i in range(3, 7)]
                    return (_tick(f'{row[0]}T{row[1]}'),
                            *(np.nan if v in (99999., 88888.) else v for v in values))

                batches.append(_collect(pool, path, stream, parse, 'qdddd', excluded=excluded))
        if batches:
            times, *cols = map(np.concatenate, zip(*batches))
            _series(pool, station, cols, names, times=times, files=files, compact_stats=True)


def openmeteo_weather(pool):
    for path in sorted(pool.source.rglob('*.csv.gz')):
        with gzip.open(path, 'rt', newline='') as stream:
            reader = csv.reader(stream)
            header = []
            excluded = 0
            for row in reader:
                excluded += 1
                if row and row[0].strip().lower() == 'time':
                    header = row
                    break
            if len(header) < 2:
                pool.parsed(path, 0, excluded=excluded, errors=1)
                continue
            times, *cols = _collect(pool, path, reader,
                                    lambda r: (_tick(r[0]), *map(_number, _fixed_csv(r, len(header))[1:])),
                                    'q' + 'd' * (len(header) - 1), excluded=excluded)
        city = re.sub(r'_\d{4}_\d{4}_[^.]+$', '', path.name.removesuffix('.csv.gz'))
        _series(pool, city, cols, header[1:], times=times, files=[path])


@contextmanager
def _trajectory_csv(path, member):
    if member is None:
        with gzip.open(path, 'rt', newline='') as stream:
            yield csv.reader(stream)
    else:
        with ZipFile(path) as archive, _text(archive.open(member)) as stream:
            yield csv.reader(stream)


def _longest_tracks(pool, inputs, key_name, time_name, names, *, ais):
    lookup = (key_name, time_name, *names)
    counts = Counter()
    for path, member in inputs:
        with _trajectory_csv(path, member) as reader:
            (k, *_), rows, _ = _header(reader, lookup)
            for row in rows:
                if len(row) > k and row[k]:
                    key = row[k] if ais else (path.name.removesuffix('.csv.gz'), row[k])
                    counts[key] += 1
    selected = set(sorted(counts, key=lambda k: (-counts[k], k))[:64])
    buckets = {}
    for path, member in inputs:
        with _trajectory_csv(path, member) as reader:
            (k, t, *indices), rows, excluded = _header(reader, lookup)
            prefix = path.name.removesuffix('.csv.gz')

            def key_of(row):
                return (row[k] if ais else (prefix, row[k])) if row[k] else None

            _trace(pool, path, rows, key_of,
                   lambda r: ((_tick(r[t]) if ais else int(r[t])), *(_number(r[i]) for i in indices)),
                   'q' + 'd' * len(names), buckets, selected=selected, member=member, excluded=excluded)
    for key, data in sorted(buckets.items()):
        times, *cols = data.arrays()
        entity = key if ais else '_'.join(key)
        files = [p for p, _ in inputs if ais or p.name.removesuffix('.csv.gz') == key[0]]
        _series(pool, entity, cols, names, times=times, files=files, compact_stats=True)


def fhwa_ngsim(pool):
    inputs = [(p, None) for p in sorted(pool.source.rglob('*.csv.gz'))]
    _longest_tracks(pool, inputs, 'vehicle_id', 'global_time', ['local_x', 'local_y', 'v_vel', 'v_acc'], ais=False)


def noaa_ais(pool):
    inputs = []
    for path in _zips(pool):
        with ZipFile(path) as archive:
            inputs.extend((path, member) for member in _members(archive, '.csv'))
    _longest_tracks(pool, inputs, 'MMSI', 'BaseDateTime', ['LAT', 'LON', 'SOG', 'COG', 'Heading'], ais=True)


def _activity(pool, entity, cols, labels, *, time_unit='unix_ms', times=None, **options):
    _series(pool, entity, cols, ['x', 'y', 'z'], times=times, time_unit=time_unit, labels=labels,
            label_file=f'classification/{pool.source.name.lower()}__{slug(entity)}__activity.npy',
            downstream={'task': 'classification'}, **options)


def uci_hhar(pool):
    for path in _zips(pool):
        with ZipFile(path) as outer:
            nested = next(n for n in _members(outer, '.zip') if n.endswith('Activity recognition exp.zip'))
            with _inner(outer, nested) as archive:
                members = [m for m in _members(archive, '.csv')
                           if re.fullmatch(r'(phones|watch|watches)_(accelerometer|gyroscope)\.csv',
                                           PurePosixPath(m).name.lower())]
                for i, member in enumerate(members):
                    device_sensor = PurePosixPath(member).stem
                    buckets = {}
                    vocab = {}
                    with _text(archive.open(member)) as stream:
                        (t, x, y, z, u, d, g), rows, excluded = _header(csv.reader(stream),
                                                                      ('Creation_Time', 'x', 'y', 'z', 'User', 'Device', 'gt'))

                        def parse(r):
                            axes = (int(r[t]), _number(r[x]), _number(r[y]), _number(r[z]))
                            return (*axes, vocab.setdefault(r[g], len(vocab)))

                        _trace(pool, path, rows, lambda r: (r[u], r[d]) if r[u] and r[d] else None, parse,
                               'qdddq', buckets, limit=48 // len(members) + (i < 48 % len(members)),
                               row_cap=200_000, member=f'{nested}/{member}', excluded=excluded)
                    categories = np.array(list(vocab), dtype=str)
                    for (user, device), data in buckets.items():
                        times, x, y, z, labels = data.arrays()
                        _activity(pool, f'{user}/{device}/{device_sensor}', [x, y, z], categories[labels],
                                  times=times, time_unit='unix_ns', files=[path], source_member=member,
                                  split_group=f'UCI-HHAR/{user}', compact_stats=True)


def uci_mhealth(pool):
    for path in _zips(pool):
        with ZipFile(path) as archive:
            for member in _members(archive, '.log'):
                match = re.search(r'mHealth_subject(\d+)\.log$', member, re.I)
                if not match:
                    continue

                def parse(line):
                    row = _fixed_csv(line.split(), 24)
                    return (*map(float, row[:23]), int(row[23]))

                with _text(archive.open(member)) as stream:
                    *cols, labels = _collect(pool, path, stream, parse, 'd' * 23 + 'q', member=member)
                entity = f'subject_{match[1]}'
                _series(pool, entity, cols, [f'value_{i + 1}' for i in range(23)], scalars=False,
                        files=[path], source_member=member, rate=50., labels=labels, compact_stats=True,
                        label_file=f'classification/mhealth__{entity}__activity.npy', downstream=dict(task='classification'))


def uci_wisdm(pool):
    for path in _zips(pool):
        with ZipFile(path) as outer:
            nested = next(n for n in _members(outer, '.zip') if n.endswith('wisdm-dataset.zip'))
            with _inner(outer, nested) as archive:
                groups = defaultdict(list)
                for member in _members(archive, '.txt'):
                    if match := re.search(r'/raw/(phone|watch)/(accel|gyro)/data_(\d+)[^/]*\.txt$', '/' + member):
                        groups[match[3]].append((member, *match.groups()[:2]))
                for sid, (member, device, sensor) in _round_robin(groups, 48):
                    vocab = {}

                    def parse(line):
                        row = _fixed_csv(line.strip().rstrip(';').split(','), 6)
                        axes = (int(row[2]), *map(float, row[3:6]))
                        return (*axes, vocab.setdefault(row[1], len(vocab)))

                    with _text(archive.open(member)) as stream:
                        times, x, y, z, labels = _collect(pool, path, stream, parse, 'qdddq', member=f'{nested}/{member}')
                    if not len(times):
                        continue
                    steps = np.diff(times)
                    positive = steps[steps > 0]
                    # Android sensor clocks can report nanoseconds since boot, well below epoch nanoseconds.
                    nanos = np.max(np.abs(times)) >= 10**17 or (len(positive) and np.median(positive) >= 1_000_000)
                    unit = 'unix_ns' if nanos else 'unix_us'
                    _activity(pool, f'{sid}/{device}/{sensor}', [x, y, z], np.array(list(vocab), dtype=str)[labels],
                              times=times, time_unit=unit, files=[path], source_member=member,
                              split_group=f'UCI-WISDM/subject_{sid}')


def uci_online_retail_ii(pool):
    for path in _zips(pool):
        with ZipFile(path) as archive:
            for member in _members(archive, '.xlsx'):
                data = _Columns('qqd')
                errors = excluded = 0
                columns = None
                with archive.open(member) as stream, TemporaryFile() as book:
                    shutil.copyfileobj(stream, book, length=1024 * 1024)
                    book.seek(0)
                    for row in iter_xlsx_rows(book):
                        header = [str(c).strip().lower() for c in row]
                        if all(c in header for c in ('invoicedate', 'quantity', 'price')):
                            columns = [header.index(c) for c in ('invoicedate', 'quantity', 'price')]
                            excluded += 1
                            continue
                        try:
                            if columns is None:
                                raise ValueError('invoice header is absent')
                            t, q, p = (row[i] for i in columns)
                            time = stamp(t, 'excel')
                            if time is None or int(q) != float(q):
                                raise ValueError('invalid invoice date or quantity')
                            data.append((time, int(q), float(p) if p is not None else np.nan))
                        except (ValueError, TypeError, IndexError, OverflowError):
                            errors += 1
                _counts(pool, path, data, errors=errors, excluded=excluded, member=member)
                times, quantities, prices = data.arrays()
                _series(pool, 'transactions', [quantities, prices], ['Quantity', 'Price'], joint=False,
                        times=times, files=[path], source_member=member)


def uci_sales_weekly(pool):
    weeks = tuple(f'W{i}' for i in range(52))
    for path in _zips(pool):
        with ZipFile(path) as archive:
            for member in _members(archive, '.csv'):
                with _text(archive.open(member)) as stream:
                    (p, *indices), rows, excluded = _header(csv.reader(stream), ('Product_Code', *weeks))
                    products, columns = [], []
                    errors = 0
                    for row in rows:
                        try:
                            code = row[p]
                            if not code:
                                raise ValueError('empty product code')
                            counts = np.array([int(row[i]) for i in indices], dtype='i4')
                        except (ValueError, IndexError, OverflowError):
                            errors += 1
                            continue
                        products.append(code)
                        columns.append(counts)
                pool.parsed(path, len(products), len(products) * 52, errors=errors, excluded=excluded, member=member)
                if not products:
                    continue
                options = dict(files=[path], source_member=member, origin='integer_native',
                               split_group='UCI-Sales-Weekly/catalog', rate=1 / 604800)
                pool.series('catalog', columns, products, scalars=False, **options)
                for i in np.linspace(0, len(products) - 1, min(48, len(products)), dtype=int):
                    pool.emit(products[i], columns[i], [products[i]], derived_from_multivariate=True, **options)
