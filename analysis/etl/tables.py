"""Streaming text input and normalization of timestamped observations."""

from collections import defaultdict
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import gzip
from itertools import chain, islice
import re

import numpy as np

from .pool import timestamp_order_stats

from .decoders import iter_xlsx_rows
from .metrics_p2 import infer_exact_int_dtype


MISSING = {'', '?', 'nan', 'na', 'null', 'n/a'}
_INTEGER = re.compile(r'[+-]?\d+\Z')
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_TIME = ('startdatetime', 'timestamp', 'datetime', 'date_time', 'date', 'time', '_time',
         'utc_timestamp', 'unix_ts', 'date/time', 'invoicedate', 'local_time', 'time_stamp', 'timestamp_ms', 'block_time')


def stamp(value, unit=None):
    token = str(value).strip()
    if _INTEGER.fullmatch(token):
        n = int(token)
        if unit == 'excel':
            return (n - 25569) * 86400000
        if unit == 'unix_s' or unit is None and 100_000_000 <= abs(n) < 100_000_000_000:
            return n * 1000
        if abs(n) >= 10**17 and unit is None:
            return n // 1_000_000
        if abs(n) >= 10**14 and unit is None:
            return n // 1000
        return n
    if unit == 'excel' and isinstance(value, (float, int)):
        return round((value - 25569) * 86400000)
    if re.fullmatch(r'\d{8}T\d{4}', token):
        dt = datetime.strptime(token, '%Y%m%dT%H%M')
    else:
        try:
            dt = datetime.fromisoformat(token.replace('Z', '+00:00'))
        except ValueError:
            for fmt in ('%m/%d/%Y %H:%M:%S', '%m/%d/%Y %H:%M', '%d/%m/%Y %H:%M:%S', '%m/%d/%Y',
                        '%d/%m/%Y', '%Y-%m-%d %H-%M-%S', '%Y%m%d %H%M%S', '%Y%m%d %H:%M:%S',
                        '%Y%m%d %H:%M', '%Y%m%d %H%M', '%Y-%m-%d %H%M%S', '%Y%m%d %H:%M:%S.%f', '%Y-%m-%dT%H:%M:%S.%f%z'):
                try:
                    dt = datetime.strptime(token, fmt)
                    break
                except ValueError:
                    continue
            else:
                raise ValueError(f'invalid timestamp {token!r}') from None
    delta = (dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt) - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def number(value, *, force_float=False, exact_integral=False):
    token = str(value).strip()
    if token.lower() in MISSING or value is None:
        return None
    if not force_float and _INTEGER.fullmatch(token):
        return int(token)
    if exact_integral:
        try:
            decimal = Decimal(token)
        except InvalidOperation as exc:
            raise ValueError(f'invalid numeric value {token!r}') from exc
        if not decimal.is_finite():
            return None
        if decimal == decimal.to_integral_value():
            return int(decimal)
    x = float(token)
    return x if np.isfinite(x) else None


def numeric_array(values, *, wide=False):
    if all(isinstance(x, int) for x in values):
        dt = infer_exact_int_dtype(min(values), max(values))
        if wide:
            dt = 'i8' if dt.kind == 'i' else 'u8'
        return np.array(values, dtype=dt)
    return np.array(values, dtype='f8')


@contextmanager
def text_stream(path):
    opener = gzip.open if path.suffix.lower() == '.gz' else open
    with opener(path, 'rt', encoding='utf-8-sig', errors='replace', newline='') as stream:
        yield stream


def table_rows(pool, stream, *, header=None, delimiter=None):

    def lines():
        in_header = False
        for line in stream:
            text = line.strip()
            if not text or text.startswith(('#', '/*', '//')) or in_header:
                pool.count('excluded_meta_or_dup')
                if text.startswith('/*'):
                    in_header = '*/' not in text
                elif in_header and '*/' in text:
                    in_header = False
                continue
            yield line

    lines = lines()
    first = next(lines, None)
    if first is None:
        return [], iter(())
    sep = delimiter or next((d for d in (';', '\t', ',') if d in first), None)
    rows = csv.reader(chain([first], lines), delimiter=sep) if sep else (line.split() for line in chain([first], lines))
    first_row = [c.strip() for c in next(rows)]
    if header is None:
        def data_token(t):
            try:
                number(t)
            except ValueError:
                try:
                    stamp(t)
                except ValueError:
                    return False
            return True
        header = not all(map(data_token, first_row))
    if header:
        pool.count('excluded_meta_or_dup')
        return first_row, rows
    return [f'value_{i + 1}' for i in range(len(first_row))], chain([first_row], rows)


def table_files(root):
    return [p for p in sorted(root.rglob('*')) if p.is_file() and
            (p.suffix.lower() in ('.csv', '.tsv', '.txt', '.data', '.gz') or not p.suffix)]


def column_indices(names, wanted):
    return [i for i, name in enumerate(names) if name.strip().lower() in wanted]


def _observation_column(data, index, sentinel, wide):
    observed = (row[index] for _, row in data if row[index] is not None)
    lo = hi = None
    for value in observed:
        if not isinstance(value, int):
            break
        lo = value if lo is None else min(lo, value)
        hi = value if hi is None else max(hi, value)
    else:
        if lo is not None:
            has_blanks = any(row[index] is None for _, row in data)
            if sentinel is None and has_blanks and (wide or max(abs(lo), abs(hi)) > 2**53):
                bounds = np.iinfo('i8' if lo < 0 else 'u8')
                if lo > bounds.min:
                    sentinel = int(bounds.min)
                elif hi < bounds.max:
                    sentinel = int(bounds.max)
                else:
                    occupied = {row[index] for _, row in data}
                    sentinel = next(i for i in range(int(bounds.min), int(bounds.max) + 1) if i not in occupied)
            if sentinel is not None or not has_blanks:
                if sentinel is not None:
                    lo, hi = min(lo, sentinel), max(hi, sentinel)
                dtype = infer_exact_int_dtype(lo, hi)
                if wide:
                    dtype = np.dtype('i8' if lo < 0 else 'u8')
                values = np.fromiter((sentinel if row[index] is None else row[index] for _, row in data),
                                     dtype=dtype, count=len(data))
                rule = {'kind': 'sentinel', 'value': sentinel} if sentinel is not None else {'kind': 'none'}
                return values, rule
    # Text sources without a declared sentinel encode absent floating values with NaN.
    values = np.fromiter((np.nan if row[index] is None or row[index] == sentinel else row[index]
                          for _, row in data), dtype='f8', count=len(data))
    return values, {'kind': 'nan' if np.isnan(values).any() else 'none'}


def emit_rows(pool, entity, names, data, *, files, timed=False, period=None, wide=False,
              joint=True, scalars=True, unique=False, max_rows=None, downstream=None,
              require_continuous=False, missing_rule=None, detect_gaps=False, count_rows=True, **metadata):
    """Classify columns and joint tables across the original observation range."""
    if not data:
        pool.record(files, 'excluded_empty_or_degenerate')
        return
    raw = len(data)
    if timed:
        metadata.update(timestamp_order_stats([t for t, _ in data]))
        data.sort(key=lambda rec: rec[0])
    if unique:
        seen = set()
        kept = []
        for t, row in data:
            if t not in seen:
                kept.append((t, row))
                seen.add(t)
        pool.count('excluded_meta_or_dup', len(data) - len(kept))
        data = kept
    if max_rows is not None and len(data) > max_rows:
        pool.count('excluded_meta_or_dup', len(data) - max_rows)
        data = data[:max_rows]
    if not data:
        pool.record(files, 'excluded_empty_or_degenerate')
        return
    if any(row is None for _, row in data):
        data = [(t, [None] * len(names) if row is None else row) for t, row in data]
    times = np.fromiter((t for t, _ in data), dtype='<i8', count=len(data)) if timed else None
    deltas = np.diff(times) if timed else np.empty(0, dtype='i8')
    gap_indices = np.flatnonzero(deltas > period) if period else np.empty(0, dtype=int)
    gap_count = len(gap_indices)
    max_gap = int((deltas[gap_indices].max() - 1) // period) if gap_count else 0
    sentinel = (missing_rule or {}).get('value')
    missing = sum(any(v is None or v == sentinel for v in row) for _, row in data)
    if count_rows:
        pool.count('missing_or_sentinel', missing)
        pool.count('retained_valid', len(data) - missing)
    if require_continuous and (missing or len(data) != raw or np.any(deltas != period)):
        raise ValueError(f'{entity}: expected consecutive complete observations')
    values, rules = zip(*(_observation_column(data, i, sentinel, wide) for i in range(len(names))))
    semantics = ('regular_with_gaps' if gap_count else 'regular_exact') if period and timed and (
        gap_count or np.all(deltas == period)) else None
    pool.series(entity, values, names, times=times, files=files, joint=joint, scalars=scalars,
                source_dtype='numeric_text', rate=1000 / period if period else None,
                semantics=semantics, raw=raw, gaps=gap_count, max_gap=max_gap, downstream=downstream,
                missing_rules=rules, gap_kind='time_gap_only' if detect_gaps and gap_count else None,
                time_gap_boundaries=(gap_indices + 1).tolist() if detect_gaps else [],
                transform='parse_exact_numeric' + ('; stable_sort_timestamp' if timed else '') +
                          ('; deduplicate_timestamp' if unique else ''), **metadata)


_DOMAIN_COLUMNS = {
    'Dodgers-loop': {'value_2', 'count', 'volume', 'traffic_count'},
    'Metro-Traffic': {'temp', 'rain_1h', 'snow_1h', 'clouds_all', 'traffic_volume'},
    'Bird-migration-Movebank': {'location-long', 'location-lat', 'longitude', 'latitude'},
    'POI': {'lat', 'lon', 'lng', 'longitude', 'latitude', 'latitude_radian', 'longitude_radian', 'value_1', 'value_2'},
    'City-lat-lon': {'lat', 'lon', 'lng', 'longitude', 'latitude'},
    'City-temp': {'avgtemperature', 'temperature', 'temp', 'value_8'},
    'Bitcoin-price': {'_value', 'value', 'price', 'close', 'value_2'},
}


def _calendar(names):
    lower = [n.lower() for n in names]
    if all(k in lower for k in ('year', 'month', 'day', 'hour')):
        indices = [lower.index(k) for k in ('year', 'month', 'day', 'hour')]
        return indices, lambda row: stamp(datetime(*(int(row[i]) for i in indices)).isoformat())
    if all(k in lower for k in ('year', 'month', 'day')):
        indices = [lower.index(k) for k in ('year', 'month', 'day')]
        return indices, lambda row: stamp(datetime(*(int(row[i]) for i in indices)).isoformat())
    if 'date' in lower and 'time' in lower:
        a, b = lower.index('date'), lower.index('time')
        return [a, b], lambda row: stamp(datetime.strptime(f'{row[a]} {row[b]}', '%d/%m/%Y %H:%M:%S').isoformat())
    for name in _TIME:
        if name in lower:
            i = lower.index(name)
            return [i], lambda row: stamp(row[i], 'unix_ms' if name == 'timestamp_ms' else None)
    return [], None


def generic_tables(pool, *, root=None, raw_archives=(), max_rows=None):
    key = pool.source.name
    concatenated = []
    root = root or pool.source
    files = table_files(root)
    for path in files:
        with pool.count_file(path, parser='generic_tables'), text_stream(path) as stream:
            if key == 'UCI-gas':
                header_line = next(stream, None)
                if header_line is None:
                    continue
                pool.count('excluded_meta_or_dup')
                rows = (line.split() for line in stream if line.strip())
                first = next(rows, None)
                if first is None:
                    continue
                names = (['time_s', 'conc_1', 'conc_2', *(f'sensor_{i}' for i in range(1, len(first) - 2))]
                         if len(first) >= 4 else [f'value_{i + 1}' for i in range(len(first))])
            else:
                names, rows = table_rows(pool, stream, delimiter=';' if key == 'Household-power' else None)
                first = next(rows, None)
                if first is None:
                    continue
            if key == 'City-temp' and len(names) == 3 and not any(c.lower() in _TIME for c in names):
                original = names
                names = ['city', 'date', 'temperature']
                rows = chain([first], rows)
                try:
                    stamp(original[1])
                    number(original[2])
                except ValueError:
                    pass
                else:
                    pool.counts['excluded_meta_or_dup'] -= 1
                    pool.raw -= 1
                    rows = chain([original], rows)
                first = next(rows)
            clock, to_time = _calendar(names)
            if key == 'UCI-gas':
                clock, to_time = [0], None
            if not clock and key in ('ATimeSeries-Alibaba', 'Dodgers-loop'):
                clock, to_time = [0], lambda row: stamp(row[0], 'unix_s' if key == 'ATimeSeries-Alibaba' else None)
            non_temporal = key in ('POI', 'SD-bench', 'City-lat-lon')
            if non_temporal:
                to_time = None
            groups = column_indices(names, {'station', 'city', 'country', 'state', 'region', '_field', '_measurement',
                                            'individual-local-identifier', 'individual_id', 'tag-local-identifier', 'bird_id', 'sensor_id'})
            if key in ('Air-sensor', 'Bitcoin-price', 'Bird-migration-InfluxDB'):
                groups += column_indices(names, {'id'})
            ignored = set(clock + groups + column_indices(names, {'', 'result', 'table', '_start', '_stop', 'no', 'id',
                                                                  'index', 'unnamed: 0', 'holiday', 'weather_main', 'weather_description'}))
            preview = list(islice(chain([first], rows), 64))
            wanted = _DOMAIN_COLUMNS.get(key)
            cols = []
            for i, name in enumerate(names):
                if i in ignored or wanted and name.lower() not in wanted:
                    continue
                for row in preview:
                    try:
                        if i < len(row):
                            number(row[i])
                            cols.append(i)
                            break
                    except ValueError:
                        continue
            if not cols:
                pool.count('excluded_meta_or_dup', len(preview) + sum(1 for _ in rows))
                continue
            batches = defaultdict(list)
            base = path.relative_to(root).with_suffix('').as_posix()
            fname_low = path.name.lower()
            if key == 'AMPds2':
                if 'billing' in fname_low or 'normals' in fname_low:
                    period = None
                elif 'hourly' in fname_low:
                    period = 3600000
                elif fname_low.startswith(('electricity_', 'water_', 'naturalgas_')):
                    period = 60000
                else:
                    period = None
            else:
                period = {'Household-power': 60000, 'Appliances-energy': 600000, 'Beijing-air': 3600000,
                          'Dodgers-loop': 300000, 'Metro-Traffic': 3600000}.get(key)
            wide = key in ('ATimeSeries-Alibaba', 'AMPds2')
            sentinel = {'City-temp': -99, 'Dodgers-loop': -1}.get(key)
            exact = {i for i in cols if key == 'ATimeSeries-Alibaba' or
                     key == 'AMPds2' and names[i].lower() in {'pt', 'qt', 'st', 'counter'}}

            for row in chain(preview, rows):
                try:
                    if [str(v).strip() for v in row] == names:
                        pool.count('excluded_meta_or_dup')
                        continue
                    group = tuple(str(row[i]) for i in groups)
                    t = to_time(row) if to_time else None
                    values = [number(row[i], force_float=key == 'UCI-gas', exact_integral=i in exact)
                              for i in cols]
                    if any(isinstance(value, int) and not -(1 << 63) <= value < 1 << 64 for value in values):
                        raise OverflowError('integer is outside the supported range')
                except (ValueError, IndexError, OverflowError):
                    pool.count('parse_error')
                    continue
                if key == 'City-temp' and values[0] is not None:
                    concatenated.append(values[0])
                batches[group].append((t, values))
            for group, data in batches.items():
                rule = {'kind': 'sentinel', 'value': sentinel} if sentinel is not None else None
                meta = {'condition': path.parent.name, 'drift_regime': 'operating_condition'} if key == 'N-BaIoT' else None
                emit_rows(pool, '__'.join((base, *group)), [names[i] for i in cols], data,
                          files=[*raw_archives, path], timed=to_time is not None, period=period, wide=wide, max_rows=max_rows,
                          downstream=meta, missing_rule=rule, unique=key in ('Metro-Traffic', 'Beijing-air', 'AMPds2'),
                          detect_gaps=key in ('Household-power', 'Beijing-air', 'Dodgers-loop'),
                          **({'source_missing_rule': rule, 'source_placeholder': sentinel} if rule else {}))
    if concatenated:
        pool.emit('all_cities', np.asarray(concatenated, dtype='f8'), view='legacy_repro', semantics='stitched_index',
                  transform='source_order_concatenation; retain_-99', files=files,
                  missing_policy='none', missing_rule={'kind': 'none'})


def online_retail(pool, *, max_rows=None):
    for path in sorted(pool.source.rglob('*.xlsx')):
        with pool.count_file(path):
            rows, names, data = iter_xlsx_rows(path), None, []
            for row in rows:
                lower = [str(v).strip().lower() for v in row]
                if 'quantity' in lower and ('unitprice' in lower or 'price' in lower):
                    names = lower
                    q, p = lower.index('quantity'), next(i for i, c in enumerate(lower) if c in ('unitprice', 'price'))
                    t = lower.index('invoicedate') if 'invoicedate' in lower else None
                    pool.count('excluded_meta_or_dup')
                    continue
                if names is None:
                    pool.count('parse_error')
                    continue
                try:
                    values = [number(row[q]), number(row[p], force_float=True)]
                    if t is not None and row[t] is None:
                        pool.count('missing_or_sentinel')
                        continue
                    time = stamp(row[t], 'excel') if t is not None else None
                except (ValueError, IndexError):
                    pool.count('parse_error')
                    continue
                data.append((time, values))
            if data:
                emit_rows(pool, path.stem, ['Quantity', 'UnitPrice'], data, files=[path],
                          timed=t is not None, max_rows=max_rows)


def basel(pool):
    signature, columns, data, paths = None, None, [], []
    for path in table_files(pool.source):
        with pool.count_file(path, skip_rows=9), text_stream(path) as stream:
            head = tuple(s.strip() for s in islice(stream, 9))
            pool.count('excluded_meta_or_dup', len(head))
            if len(head) != 9:
                raise ValueError(f'{path.name}: incomplete Basel metadata')
            # The date range in the metadata changes with the year.
            stable = tuple(line for line in head if not re.search(r'\b(?:19|20)\d{2}\b', line))
            names, rows = table_rows(pool, stream)
            if signature is None:
                signature, columns = stable, names
            if signature != stable or names != columns:
                raise ValueError(f'{path.name}: Basel location, variables or units differ')
            paths.append(path)
            for row in rows:
                try:
                    values = [number(v, force_float=True) for v in row[1:]]
                    tick = stamp(row[0])
                    complete = None not in values and len(row) == len(columns)
                    data.append((tick, values if complete else None))
                    pool.count('retained_valid' if complete else 'missing_or_sentinel')
                except (ValueError, IndexError):
                    pool.count('parse_error')
    if data:
        emit_rows(pool, 'Basel', columns[1:], data, files=paths, timed=True, period=3600000, require_continuous=True, count_rows=False)
