"""Named series, activity samples and classification archives."""

from collections import defaultdict, deque
from contextlib import ExitStack
import io
from itertools import zip_longest
from pathlib import Path
import re
from zipfile import ZipFile

import numpy as np

from .decoders import iter_tsf_series
from .metrics_p2 import infer_exact_int_dtype
from .pool import SEED, sprintz
from .tables import emit_rows, generic_tables, number, text_stream


_TSF_LONG = ('solar_4_seconds', 'wind_4_seconds', 'wind_farms_minutely', 'australian_electricity_demand', 'oikolab_weather',
             'sunspot', 'pedestrian_counts', 'solar_10_minutes', 'london_smart_meters', 'electricity_hourly',
             'saugeenday', 'traffic_hourly', 'elecdemand', 'kdd_cup_2018', 'weather_dataset',
             'us_births', 'm4_daily', 'bitcoin')
_TSF_JOINT = ('oikolab_weather', 'solar_10_minutes', 'electricity_hourly', 'traffic_hourly')
_FREQ = {'4_seconds': 1 / 4, 'minutely': 1 / 60, '10_minutes': 1 / 600,
         'half_hourly': 1 / 1800, 'hourly': 1 / 3600, 'daily': 1 / 86400, 'weekly': 1 / 604800}


def monash(pool):
    for path in sorted(pool.source.rglob('*.tsf')):
        key = path.stem.lower().replace('-', '_')
        long = any(token in key for token in _TSF_LONG)
        want_joint = any(token in key for token in _TSF_JOINT)
        rng = np.random.default_rng(SEED)
        samples = defaultdict(list)
        totals = defaultdict(int)
        joint = defaultdict(list)
        selected = []
        integer_family = any(k in key for k in ('pedestrian_counts', 'sunspot', 'us_births'))
        series = iter_tsf_series(path)
        missing = 0
        for name, start, values in series:
            if not len(values):
                pool.record([path], 'excluded_empty_or_degenerate')
                continue
            if integer_family and values.dtype.kind == 'f' and np.isfinite(values).all():
                if np.all(values == np.trunc(values)) and np.max(np.abs(values)) < 2**53:
                    values = values.astype('i8')
            if values.dtype.kind in 'iu':
                dt = infer_exact_int_dtype(values)
                if integer_family and dt.kind == 'u' and dt.itemsize < 4:
                    dt = np.dtype('uint32')
                values = values.astype(dt, copy=False)
            item = (f'{path.stem}__{name}', values, dict(files=[path], start_timestamp=start,
                    source_dtype='tsf_text', rate=_FREQ.get(series.metadata.get('frequency')),
                    semantics='implicit_uniform_index',
                    missing_rule={'kind': 'none' if np.isfinite(values).all() else 'nan'},
                    downstream=dict(task='forecasting', horizon=series.metadata.get('horizon'),
                                    frequency=series.metadata.get('frequency')), transform='parse_tsf_series'))
            if item[2]['missing_rule']['kind'] == 'nan':
                missing += 1
                pool.register_missing_candidate(item[0], values, **item[2])
                continue
            if want_joint and (start is not None or series.metadata.get('equallength')) and len(values) >= 1000:
                group = (start, len(values), values.dtype)
                if (group in joint or len(joint) < 16) and len(joint[group]) < 8:
                    joint[group].append(item)
            if long:
                if len(selected) < 8:
                    selected.append(item)
                else:
                    shortest = min(range(len(selected)), key=lambda i: len(selected[i][1]))
                    if len(values) > len(selected[shortest][1]):
                        selected[shortest] = item
            else:
                n = len(values)
                bucket = 0 if n < 100 else 1 if n < 1000 else 2
                limit = (34, 33, 33)[bucket]
                totals[bucket] += 1
                if len(samples[bucket]) < limit:
                    samples[bucket].append(item)
                else:
                    j = int(rng.integers(totals[bucket]))
                    if j < limit:
                        samples[bucket][j] = item
        valid = series.raw_records - series.parse_errors - missing
        # Count source series once, including those used in both scalar and joint exports.
        chosen = selected if long else [item for bucket in sorted(samples) for item in samples[bucket]]
        joint_groups = [(k, items) for k, items in joint.items() if len(items) > 1]
        chosen_names = {i[0] for i in chosen}
        for _, items in joint_groups:
            chosen_names.update(i[0] for i in items)
        pool.parsed(path, len(chosen_names) + missing, missing=missing,
                    excluded=valid - len(chosen_names), errors=series.parse_errors,
                    parser='monash_tsf', format='tsf', delimiter=':', decimal='.', missing_tokens=['?'])
        for entity, values, options in chosen:
            pool.emit(entity, values, **options)
        for (start, _, _), items in joint_groups:
            names, cols, opts = zip(*items)
            common = dict(opts[0], transform='align_equal_start_frequency_and_length')
            common.pop('missing_rule')
            pool.series(f'{path.stem}__{start}__joint', cols, names, **common)


def pamap(pool):
    sensors = ('hand', 'chest', 'ankle')
    names = [f'{body}_{sensor}_{axis}' for body in sensors
             for sensor in ('acceleration', 'gyroscope', 'magnetometer') for axis in 'xyz']
    inputs = [4 + 17 * i + j for i in range(3) for j in (0, 1, 2, 6, 7, 8, 9, 10, 11)]
    for path in sorted(pool.source.rglob('*.dat')):
        with pool.count_file(path, delimiter='whitespace'):
            heart = []
            with text_stream(path) as stream:
                activity, start, data = None, 0, []

                def flush():
                    if activity == 0:
                        pool.count('excluded_meta_or_dup', len(data))
                    else:
                        emit_rows(pool, f'{path.stem}__activity{activity}__{start}', names, data, files=[path],
                                  period=10, source_time_unit='elapsed_ms',
                                  downstream=dict(task='classification', label=activity, subject_id=path.stem))

                for i, row in enumerate(map(str.split, stream)):
                    try:
                        label = int(row[1])
                        rate = number(row[2], force_float=True)
                        values = [number(row[j], force_float=True) for j in inputs]
                    except (IndexError, ValueError, OverflowError):
                        pool.count('parse_error')
                        continue
                    heart.append(rate)
                    if data and label != activity:
                        flush()
                        data, start = [], i
                    activity = label
                    data.append((None, values))
                if data:
                    flush()
            if heart:
                values = np.asarray(heart, dtype='f8')
                options = dict(files=[path], source_time_unit='elapsed_ms', semantics='irregular_event')
                if not np.isfinite(values).all():
                    pool.register_missing_candidate(path.stem, values, ['heart_rate'], name=f'{path.stem}__heart_rate',
                                                    gap_kind='asynchronous_channel', missing_rule={'kind': 'nan'},
                                                    transform='retain_original_heart_rate_observations; strip_elapsed_ms', **options)
                observed = values[np.isfinite(values)]
                if len(observed):
                    pool.emit(path.stem, observed, ['heart_rate'], name=f'{path.stem}__heart_rate_events',
                              transform='select_native_heart_rate_events; strip_elapsed_ms', **options)


def nbaiot(pool):
    generic_tables(pool)
    archives = sorted(pool.source.rglob('*.rar'))
    cache = pool.extracted_source('N-BaIoT')
    if cache is None:
        pool.record(archives, 'skipped_unextracted', 'N-BaIoT extracted cache is unavailable')
        return
    pool.record(archives, 'extracted_from_cache')
    pool.record((p for p in cache.rglob('*') if p.is_file()), 'extracted_from_cache')
    generic_tables(pool, root=cache, raw_archives=archives)


def har(pool):
    for labels in sorted(pool.source.rglob('y_*.txt')):
        split = labels.stem[2:]
        folder = labels.parent / 'Inertial Signals'
        axes = ('body_acc_x', 'body_acc_y', 'body_acc_z', 'body_gyro_x', 'body_gyro_y', 'body_gyro_z',
                'total_acc_x', 'total_acc_y', 'total_acc_z')
        names = [c for c in axes if (folder / f'{c}_{split}.txt').is_file()]
        if len(names) < 3:
            continue
        paths = [folder / f'{c}_{split}.txt' for c in names]
        subject = labels.with_name(f'subject_{split}.txt')
        has_subject = subject.is_file()
        windows = defaultdict(lambda: defaultdict(deque))
        input_paths = [labels, *paths, *([subject] if has_subject else [])]
        for path in input_paths:
            pool.file_counts(path, {}, delimiter='whitespace')

        def count_window(category, present):
            pool.count(category)
            for path in present:
                pool.file_counts(path, {category: 1})

        with ExitStack() as stack:
            inputs = [stack.enter_context(p.open()) for p in input_paths]
            for i, line in enumerate(zip_longest(*inputs)):
                if None in line:
                    count_window('parse_error', [p for p, row in zip(input_paths, line) if row is not None])
                    continue
                try:
                    label = int(line[0])
                    person = int(line[-1]) if has_subject else None
                    values = np.array([x.split() for x in line[1:1 + len(names)]], dtype='f8').T
                    if not len(values) or not np.isfinite(values).all():
                        raise ValueError('invalid activity window')
                except ValueError:
                    count_window('parse_error', input_paths)
                    continue
                windows[label][person].append((i, values))

        for label, subjects in sorted(windows.items()):
            queues = deque(subjects.items())
            for _ in range(max(12, len(queues))):
                if not queues:
                    break
                person, records = queues.popleft()
                i, values = records.popleft()
                if records:
                    queues.append((person, records))
                count_window('retained_valid', input_paths)
                entity = f'{split}__activity{label}__{i:05}'
                metadata = dict(task='classification', label=label, split=split, subject_id=person)
                label_path = pool.write_downstream_label(f'classification/{pool.source.name}/{entity}.json', metadata)
                group = f'{pool.source.name}/subject_{person}' if person is not None else f'{pool.source.name}/{entity}'
                pool.emit(entity, values, names, rate=50., source_dtype='decimal_text', files=input_paths,
                          downstream=metadata, label_path=label_path, split_group=group,
                          transform='read_original_window; retain_synchronized_axes')
            excluded = sum(len(records) for _, records in queues)
            if excluded:
                pool.count('excluded_meta_or_dup', excluded)
                for path in input_paths:
                    pool.file_counts(path, {'excluded_meta_or_dup': excluded})


_UCR_CURATED = frozenset((
    'ECG5000', 'ECG200', 'ECGFiveDays', 'FordA', 'FordB', 'Wafer', 'ElectricDevices', 'ACSF1',
    'StarLightCurves', 'Earthquakes', 'GunPoint', 'ItalyPowerDemand', 'MoteStrain', 'SonyAIBORobotSurface1',
    'TwoLeadECG', 'CricketX', 'UWaveGestureLibraryAll', 'Beef', 'Coffee', 'FreezerRegularTrain',
    'HouseTwenty', 'InsectWingbeatSound', 'Lightning2', 'MelbournePedestrian', 'Plane', 'PowerCons',
    'Strawberry', 'Chinatown',
))
_UCR_SPLIT = re.compile(r'(.*)_(TRAIN|TEST)(?:\.(?:tsv|txt|csv))?$', re.I)


def _ucr_members(pool):
    root = pool.source
    extracted = [p for p in sorted(root.rglob('*')) if p.is_file() and _UCR_SPLIT.fullmatch(p.name)]
    members = [(path, path.name) for path in extracted]
    if not members:
        for path in sorted(root.rglob('*.zip')):
            with ZipFile(path) as archive:
                for name in sorted(info.filename for info in archive.infolist() if not info.is_dir()):
                    if _UCR_SPLIT.fullmatch(Path(name).name):
                        members.append((path, name))
                    else:
                        pool.file_counts(path, {}, member=name, status='not_parsed')
    names = {_UCR_SPLIT.fullmatch(Path(member).name)[1].lower() for _, member in members}
    selected = names & {name.lower() for name in _UCR_CURATED}
    if selected and len(selected) < len(_UCR_CURATED) and 'trace' in names:
        selected.add('trace')
    if not selected:
        selected = set(sorted(names)[:28])
    for path, member in members:
        name, split = _UCR_SPLIT.fullmatch(Path(member).name).groups()
        keep = name.lower() in selected
        if extracted:
            with text_stream(path) as stream:
                yield path, member, stream, name, split.lower(), keep
            continue
        with ZipFile(path) as archive:
            for pwd in (None, b'something', b'lin', b'someone'):
                try:
                    raw = archive.open(member, pwd=pwd)
                except RuntimeError:
                    continue
                with raw, io.TextIOWrapper(raw, encoding='utf-8-sig') as stream:
                    yield path, member, stream, name, split.lower(), keep
                break
            else:
                pool.file_counts(path, {}, member=member, status='error', notes='Unable to open encrypted member')


def ucr(pool):
    if any(pool.source.rglob('*.rar')):
        pool.record(sorted(pool.source.rglob('*.rar')), 'skipped_unextracted', 'RAR archives require extraction')
    for path, member, stream, name, split, keep in _ucr_members(pool):
        with pool.count_file(path, member=member if path.suffix.lower() == '.zip' else None):
            if not keep:
                pool.count('excluded_meta_or_dup', sum(1 for _ in stream))
                continue
            retained, controls = defaultdict(int), []
            for i, line in enumerate(stream):
                if not line.strip():
                    pool.count('excluded_meta_or_dup')
                    continue
                tokens = re.split(r'[,\s]+', line.strip())
                try:
                    label = float(tokens[0])
                    if not np.isfinite(label):
                        raise ValueError('missing class label')
                    values = np.array([np.nan if x == '?' else x for x in tokens[1:]], 'f8')
                except ValueError:
                    pool.count('parse_error')
                    continue
                if not len(values) or not np.isfinite(values).all():
                    pool.count('missing_or_sentinel')
                    continue
                if retained[label] >= 16 or sum(retained.values()) >= 100:
                    pool.count('excluded_meta_or_dup')
                    continue
                pool.count('retained_valid')
                retained[label] += 1
                entity = f'{name}__{split}__{i:05}'
                metadata = dict(task='classification', label=int(label) if label.is_integer() else label, split=split)
                label_path = pool.write_downstream_label(f'classification/{pool.source.name}/{entity}.json', metadata)
                pool.emit(entity, values, files=[path], source_member=member,
                          source_dtype='decimal_text', semantics='implicit_uniform_index',
                          downstream=metadata, label_path=label_path, transform='parse_original_labeled_sample')
                if split == 'train' and len(controls) < 16:
                    controls.append(values)
            if controls:
                sprintz(pool, f'{name}__{split}', controls, [path])
