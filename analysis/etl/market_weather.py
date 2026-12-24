"""Market exports and NEON monthly observations."""

from array import array
from collections import defaultdict
from contextlib import contextmanager
import csv
import io
from itertools import chain
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile

import numpy as np

from .pool import timestamp_order_stats
from .tables import emit_rows, number, stamp, table_files, table_rows, text_stream


_NEON = {
    'Air-pressure': ('1min', ('stapresmean', 'stapresmin', 'stapresmax')),
    'IR-bio-temp': ('1min', ('irbiotempmean', 'irbiotempmin', 'irbiotempmax')),
    'Wind-dir-and-speed': ('2min', ('winddirmean', 'windspeedmean', 'windspdmean')),
    'Dew-point-temp': ('1min', ('dewtempmean', 'dewpnttempmean', 'dewpointtempmean')),
    'PM10-dust': ('30min', ('pm10median', 'pm10mean', 'pm10dustmean')),
}


def neon(pool):
    preferred, columns = _NEON[pool.source.name]
    paths = table_files(pool.source)
    candidates = defaultdict(list)
    rates = {'1min': 60000, '2min': 120000, '30min': 1800000}
    for path in paths:
        text = path.relative_to(pool.source).as_posix()
        resolution = re.search(r'(?<!\d)(30|2|1)[_ -]*min(?:ute)?s?', text, re.I)
        if 'basic' not in text.lower() or not resolution:
            if 'expanded' in text.lower():
                with pool.count_file(path), text_stream(path) as stream:
                    pool.count('excluded_meta_or_dup', sum(1 for _ in stream))
            continue
        candidates[resolution[1] + 'min'].append(path)
    selected = preferred if preferred in candidates else next(iter(candidates), None)
    groups, files, names_by_group = defaultdict(list), defaultdict(list), {}
    legacy, legacy_files = [], []
    for resolution, paths in sorted(candidates.items()):
        for path in paths:
            with pool.count_file(path), text_stream(path) as stream:
                if resolution != selected:
                    pool.count('excluded_meta_or_dup', sum(1 for _ in stream))
                    continue
                names, rows = table_rows(pool, stream)
                lower = [c.lower() for c in names]
                if 'startdatetime' not in lower:
                    pool.count('excluded_meta_or_dup', sum(1 for _ in rows))
                    continue
                ti = lower.index('startdatetime')
                indices = [lower.index(c) for c in columns if c in lower]
                if not indices:
                    indices = [i for i, c in enumerate(lower) if c.endswith(('mean', 'minimum', 'maximum', 'min', 'max'))
                               and not any(x in c for x in ('flag', 'qf', 'time'))]
                if not indices:
                    pool.count('excluded_meta_or_dup', sum(1 for _ in rows))
                    continue
                match = re.search(r'\.([A-Z]{4})\.(\d{3})\.(\d{3})(?:\.(\d{3}))?\.', path.name)
                fallback = (match[1], '.'.join(v for v in match.groups()[1:] if v)) if match else (path.parent.name, 'position')
                site_idx = next((lower.index(c) for c in ('siteid', 'site_id') if c in lower), None)
                positions = [i for i, c in enumerate(lower) if c in {'hor.ver', 'horizontalposition', 'verticalposition'}]
                nameset = tuple(names[i] for i in indices)
                seen = set()
                for row in rows:
                    try:
                        site = row[site_idx] if site_idx is not None else fallback[0]
                        position = '.'.join(row[i] for i in positions) if positions else fallback[1]
                        t = stamp(row[ti])
                        values = [number(row[i], force_float=True) for i in indices]
                    except (IndexError, ValueError):
                        pool.count('parse_error')
                        continue
                    group = (site, position, resolution, nameset)
                    if group not in seen:
                        seen.add(group)
                        files[group].append(path)
                        names_by_group[group] = nameset
                    if values[0] is not None and len(legacy) < 1_000_000:
                        legacy.append(values[0])
                        if not legacy_files or legacy_files[-1] != path:
                            legacy_files.append(path)
                    groups[group].append((t, values, path))
    for group, rows in sorted(groups.items()):
        seen, retained = set(), []
        for tick, values, path in rows:
            if tick in seen:
                category = 'excluded_meta_or_dup'
            else:
                seen.add(tick)
                retained.append((tick, values))
                category = 'missing_or_sentinel' if None in values else 'retained_valid'
            pool.count(category, path=path)
        emit_rows(pool, '__'.join(group[:3]), names_by_group[group], retained, files=files[group], timed=True,
                  period=rates[group[2]], count_rows=False, detect_gaps=True)
    if legacy:
        pool.emit('alp', np.asarray(legacy), view='legacy_repro', files=legacy_files, semantics='stitched_index',
                  transform='filter_basic; drop_missing; concatenate_files_in_source_order')


def _stock_day(path):
    match = re.search(r'20\d\d[-_]?[01]\d[-_]?[0-3]\d', str(path))
    return re.sub(r'[-_]', '', match[0]) if match else ''


def _stock_symbol(name, path=None):
    token = Path(name).stem
    token = re.sub(r'^stocks[ _-]+(?:usa|uk|de)[ _-]+', '', token, flags=re.I)
    token = re.sub(r'(?:^|[_.-])20\d\d(?:[-_]?[01]\d(?:[-_]?[0-3]\d)?)?(?:$|[_.-])', '_', token).strip('_-.')
    token = re.sub(r'(?:^|[_-])(history|quotes?|1min|tick)(?:$|[_-])', '_', token, flags=re.I).strip('_-.')
    return (token or (path.parent.name if path else Path(name).parent.name)).upper()


def stocks(pool, *, root=None, archives=(), infore_format=False):
    source = root or pool.source
    _STOCK_EXTS = {'.csv', '.txt', '.tsv', '.his', '.quo'}
    for kind in ('history', 'quotes'):
        folder = source / kind
        if not folder.is_dir():
            continue
        # Index by archive/file name first so 60k+ quote zips are not all opened upfront.
        zip_refs = defaultdict(list)
        plain_refs = defaultdict(list)
        for path in sorted(folder.rglob('*')):
            if not path.is_file():
                continue
            if infore_format and _infore_duplicate(path.relative_to(source).as_posix()):
                continue
            if path.suffix.lower() == '.zip':
                zip_refs[_stock_symbol(path.name, path)].append(path)
            elif path.is_file() and path.suffix.lower() in (_STOCK_EXTS | {'.gz'}):
                plain_refs[_stock_symbol(path.name.removesuffix('.gz'), path)].append(path)
        all_symbols = sorted(set(zip_refs) | set(plain_refs))
        if not all_symbols:
            continue
        active = sorted(sorted(all_symbols, key=lambda s: (-(len(zip_refs[s]) + len(plain_refs[s])), s))[:12])
        if infore_format:
            if kind == 'history':
                active = all_symbols
            else:
                by_category = defaultdict(list)
                for s in sorted(all_symbols, key=lambda s: (-(len(zip_refs[s]) + len(plain_refs[s])), s)):
                    by_category[s.split('·', 1)[0]].append(s)
                active = sorted(sym for syms in by_category.values() for sym in syms[:2])
        active_set = set(active)
        all_days = sorted({_stock_day(p) for s in all_symbols for p in chain(zip_refs[s], plain_refs[s]) if _stock_day(p)})
        legacy_days = set() if infore_format else set(all_days[:4])

        # Expand members only for active tickers or first-4-day legacy quotes (cap legacy zips for speed).
        refs = defaultdict(list)
        legacy_zip_budget = 400
        for symbol in all_symbols:
            is_active = symbol in active_set
            for path in plain_refs[symbol]:
                if is_active or (kind == 'quotes' and _stock_day(path) in legacy_days):
                    refs[symbol].append((path, None))
                elif infore_format:
                    pool.file_counts(path, {}, status='not_selected')
            for path in zip_refs[symbol]:
                is_legacy = kind == 'quotes' and _stock_day(path) in legacy_days and legacy_zip_budget > 0
                if not is_active and not is_legacy:
                    if infore_format:
                        pool.file_counts(path, {}, status='not_selected')
                    continue
                if is_legacy and not is_active:
                    legacy_zip_budget -= 1
                try:
                    with ZipFile(path) as archive:
                        for member in sorted(info.filename for info in archive.infolist() if not info.is_dir()):
                            if infore_format and _infore_duplicate(member):
                                pool.file_counts(path, {}, member=member, status='skipped_duplicate')
                                pool.record([path], 'skipped_duplicate', member)
                                continue
                            extensions = ({'.his'} if kind == 'history' else {'.txt'}) if infore_format else _STOCK_EXTS
                            if Path(member).suffix.lower() in extensions:
                                ticker = _stock_symbol(member, path) if infore_format else symbol
                                refs[ticker].append((path, member))
                            else:
                                pool.file_counts(path, {}, member=member, status='not_parsed')
                except (BadZipFile, OSError) as exc:
                    pool.file_counts(path, {}, status='error')
                    pool.record([path], 'error', str(exc))

        legacy = []
        legacy_paths = []
        legacy_rows = []
        legacy_size = 0

        @contextmanager
        def opened(path, member):
            if member is None:
                with text_stream(path) as stream:
                    yield stream
            else:
                with ZipFile(path) as archive, archive.open(member) as raw, io.TextIOWrapper(raw, encoding='utf-8-sig', errors='replace') as stream:
                    yield stream

        if infore_format:
            active = set(refs)
        for symbol in sorted(refs):
            batches = defaultdict(list)
            files, members = defaultdict(list), defaultdict(list)
            for path, member in refs[symbol]:
                legacy_member = kind == 'quotes' and _stock_day(path) in legacy_days
                if symbol not in active and not legacy_member:
                    continue
                with pool.count_file(path, member=member), opened(path, member) as stream:
                    names, rows = table_rows(pool, stream, header=False if infore_format else None)
                    lower = [c.strip('<>').lower() for c in names]
                    headerless = all(c.startswith('value_') for c in lower)
                    if headerless and len(names) >= 4:
                        # INFORE headerless format: date(0), time(1), ...
                        date, time_idx = 0, 1
                        p = 5 if kind == 'history' and len(names) >= 7 else (4 if kind == 'history' and len(names) >= 5 else 2)
                        v = 6 if kind == 'history' and len(names) >= 7 else (3 if kind == 'quotes' and len(names) >= 4 else None)
                    else:
                        time_idx = next((lower.index(c) for c in ('timestamp', 'datetime', 'time', 'date') if c in lower), 0)
                        date = lower.index('date') if 'date' in lower and 'time' in lower else None
                        p = next((lower.index(c) for c in ('close', 'price', 'bid', 'last', 'ask') if c in lower),
                                 4 if kind == 'history' and len(names) >= 5 else 2 if len(names) >= 3 else 1)
                        v = next((lower.index(c) for c in ('volume', 'vol', 'size') if c in lower),
                                 5 if kind == 'history' and len(names) == 6 and not any(c == 'close' for c in lower) else None)
                    price_cols = ('open', 'high', 'low', 'close') if headerless and kind == 'history' and len(names) == 7 else (
                        'close' if kind == 'history' else 'price',)
                    price_indices = range(2, 6) if len(price_cols) == 4 else (p,)
                    cols = price_cols + (('volume',) if v is not None else ())
                    files[cols].append(path)
                    if member is not None:
                        members[cols].append({'archive': pool.relative([path])[0], 'member': member})
                    local = []
                    for row in rows:
                        if legacy_member and len(row) >= 3:
                            try:
                                x = number(row[2], force_float=True)
                                if x is not None:
                                    local.append(x)
                            except ValueError:
                                pass
                        if symbol not in active:
                            pool.count('excluded_meta_or_dup')
                            continue
                        try:
                            token = row[time_idx] if date is None else f'{row[date]} {row[time_idx]}'
                            if ':' in token and not re.search(r'\d{4}[-/]?\d\d[-/]?\d\d|\d\d/\d\d/\d{4}', token):
                                token = f'{_stock_day(path)} {token}'
                            t = stamp(token)
                            prices = [number(row[i], force_float=True) for i in price_indices]
                            volume = number(row[v], exact_integral=True) if v is not None else None
                            if volume is not None and not isinstance(volume, int):
                                raise ValueError('fractional volume')
                            values = prices if v is None else [*prices, volume]
                            batches[cols].append((t, values))
                            pool.count('missing_or_sentinel' if None in values else 'retained_valid')
                        except (ValueError, IndexError):
                            pool.count('parse_error')
                    if local:
                        legacy_rows.append((path, member or '', np.asarray(local, dtype='f8')))
            for cols, rows in batches.items():
                emit_rows(pool, f'{kind}__{symbol}', cols, rows, files=[*archives, *files[cols]], timed=True,
                          period=60000 if kind == 'history' else None, wide=True, source_members=members[cols], count_rows=False)
        for path, _, values in sorted(legacy_rows, key=lambda item: item[:2]):
            if legacy_size >= 1_000_000:
                break
            legacy.append(values[:1_000_000 - legacy_size])
            legacy_size += len(legacy[-1])
            legacy_paths.append(path)
        if legacy:
            pool.emit('alp_quotes', np.concatenate(legacy)[:1_000_000], view='legacy_repro', files=legacy_paths,
                      semantics='stitched_index', transform='first_four_quote_days; third_column; concatenate_in_file_order')


def _infore_duplicate(path):
    return re.search(r'stocks[ _·-]+(?:usa|united[ _·-]+kingdom|germany)(?=[/ ._·-]|$)', path, re.I)


def infore(pool):
    archives = sorted(pool.source.rglob('*.rar'))
    cache = pool.extracted_source('INFORE-2019')
    if cache is None:
        pool.record(archives, 'skipped_unextracted', 'INFORE-2019 extracted cache is unavailable')
        return
    pool.record(archives, 'extracted_from_cache')
    roots = sorted({p.parent for p in cache.rglob('*') if p.is_dir() and p.name in ('history', 'quotes')})
    for path in sorted(cache.rglob('*')):
        if not path.is_file():
            continue
        if path.name.lower().endswith('.zip-min') or _infore_duplicate(path.relative_to(cache).as_posix()):
            pool.record([path], 'skipped_duplicate')
        else:
            pool.record([path], 'extracted_from_cache')
    for root in roots:
        if not _infore_duplicate(root.relative_to(cache).as_posix()):
            stocks(pool, root=root, archives=archives, infore_format=True)


_BLOCK_UINT = ('input_total', 'output_total', 'fee', 'size', 'weight', 'fee_total')


def blockchair(pool):
    for kind in ('transactions', 'blocks'):
        files = [p for p in sorted(pool.source.rglob('*.tsv.gz')) if re.search(rf'(?:^|_){kind}_', p.name)]
        if not files:
            continue
        chunk, last_output, retained = 0, None, 0
        row_budget = 4_000_000
        buffers = defaultdict(lambda: None)
        used_files = []

        def append(key, code, value):
            if buffers[key] is None:
                buffers[key] = array(code)
            buffers[key].append(value)

        def flush():
            nonlocal chunk, last_output
            if not buffers:
                return
            times = np.asarray(buffers.pop('timestamp'))
            ordering = timestamp_order_stats(times)
            indices = np.argsort(times, kind='stable')
            times = times[indices]
            names = list(buffers)
            values = [np.asarray(buffers[name])[indices] for name in names]
            entity = f'{kind}__{chunk:03}'
            common = dict(files=used_files, semantics='irregular_event', source_dtype='decimal_tsv')
            pool.series(entity, values, names, times=times,
                        transform='parse_satoshi_as_uint64; exact_net_flow; stable_sort_timestamp', **common, **ordering)
            if 'output_total' in names:
                current = values[names.index('output_total')]
                has_previous = last_output is not None and last_output[0] <= times[0]
                first = 0 if has_previous else 1
                if has_previous:
                    previous = chain((last_output[1],), current[:-1])
                else:
                    previous = current[:-1]
                try:
                    differences = np.fromiter((int(b) - int(a) for a, b in zip(previous, current[first:])),
                                              dtype='i8', count=len(current) - first)
                except OverflowError:
                    pool.notes.append(f'{entity}: output_total_delta is outside the int64 range')
                else:
                    if len(differences):
                        pool.series(entity + '__delta', [differences], ['output_total_delta'], times=times[first:],
                                    transform='stable_sort_timestamp; difference_adjacent_output_total', **common)
                last_output = (times[-1], current[-1])
            else:
                last_output = None
            buffers.clear()
            used_files.clear()
            chunk += 1

        for path in files:
            with pool.count_file(path, delimiter='\t'), text_stream(path) as stream:
                reader = csv.DictReader(stream, delimiter='\t')
                header = reader.fieldnames or []
                pool.count('excluded_meta_or_dup', bool(header))
                clock = next((k for k in ('time', 'timestamp', 'block_time', 'date') if k in header), None)
                names = [c for c in _BLOCK_UINT if c in header]
                usd = 'output_total_usd' in header
                for row in reader:
                    if retained >= row_budget:
                        pool.count('excluded_meta_or_dup')
                        continue
                    try:
                        vals = {c: int(row[c]) for c in names}
                        if not clock or not vals or not all(0 <= v < 2**64 for v in vals.values()):
                            raise ValueError('invalid Blockchair time or unsigned value')
                        t = stamp(row[clock])
                        float_value = number(row['output_total_usd'], force_float=True) if usd else 0.0
                        if float_value is None:
                            pool.count('missing_or_sentinel')
                            continue
                        signed = {}
                        if 'output_total' in vals and 'input_total' in vals:
                            signed['net_flow'] = vals['output_total'] - vals['input_total']
                        if 'fee_total' in vals:
                            vals['fee'] = vals.pop('fee_total')
                        if any(not -2**63 <= v < 2**63 for v in signed.values()):
                            raise OverflowError('signed difference exceeds int64')
                    except (ValueError, TypeError, KeyError, OverflowError):
                        pool.count('parse_error')
                        continue
                    keys = set(vals) | set(signed) | {'timestamp'} | ({'output_total_usd'} if usd else set())
                    if buffers and set(buffers) != keys:
                        flush()
                    if not used_files or used_files[-1] != path:
                        used_files.append(path)
                    append('timestamp', 'q', t)
                    for col, value in vals.items():
                        append(col, 'Q', value)
                    for col, value in signed.items():
                        append(col, 'q', value)
                    if usd:
                        append('output_total_usd', 'd', float_value)
                    pool.count('retained_valid')
                    retained += 1
                    if len(buffers['timestamp']) >= 1_000_000:
                        flush()
        flush()
        if retained == row_budget:
            pool.notes.append(f'{kind}: retained the first {row_budget:,} valid rows in source file order')
