"""Adapters for scientific arrays and sampled instrument signals."""

from collections import defaultdict
from fractions import Fraction
from math import prod
import re

import numpy as np

from .decoders import read_mat_v5, read_miniseed, read_wfdb


def seismic(pool):
    gsn = pool.source.name == 'IRIS-GSN-Seismic'
    channels = defaultdict(list)
    for path in sorted(pool.source.rglob('*')):
        if path.suffix.lower() not in ('.mseed', '.miniseed', '.seed', '.ms'):
            continue
        with pool.count_file(path, count_unit='samples'):
            for r in read_miniseed(path):
                n = len(r['samples'])
                if (gsn and not r['cha'].startswith(('BH', 'LH', 'HH'))) or (
                        not gsn and (r['net'] != 'IU' or r['sta'] not in ('ANMO', 'HRV')
                                     or r['cha'] not in ('BHZ', 'BH1', 'BH2'))):
                    pool.count('excluded_meta_or_dup', n)
                    continue
                channels[r['net'], r['sta'], r['loc'], r['cha'], r['sampling_rate_hz']].append((r, path))
    aligned = defaultdict(dict)
    for (net, sta, loc, cha, rate), records in sorted(channels.items()):
        spans = []
        step = Fraction(1_000_000, 1) / Fraction(str(rate))
        for r, path in sorted(records, key=lambda item: item[0]['start_unix_us']):
            start, values = r['start_unix_us'], r['samples']
            if not len(values):
                continue
            if spans:
                last = spans[-1]
                difference = start - (last[0] + last[1] * step)
                if difference < -100:
                    overlap = min(len(values), round(-difference / step))
                    if overlap:
                        pool.count('excluded_meta_or_dup', overlap, path=path)
                        start += overlap * step
                        values = values[overlap:]
                    if not len(values):
                        continue
                if abs(start - (last[0] + last[1] * step)) <= 100:
                    last[1] += len(values)
                    last[2].append(values)
                    last[3].append(path)
                    last[4].add(r['encoding'])
                    pool.count('retained_valid', len(values), path=path)
                    continue
            spans.append([start, len(values), [values], [path], {r['encoding']}])
            pool.count('retained_valid', len(values), path=path)
        source_names = {3: 'int32', 10: 'int32_steim1', 11: 'int32_steim2'}
        entity = '.'.join((net, sta, loc, cha))
        station = dict(compact_stats=True, split_group=f'{pool.source.name}/{net}.{sta}',
                       source_time_unit='unix_us') if gsn else {}
        raw = sum(len(r['samples']) for r, _ in records)
        gaps = [max(0, round((b[0] - a[0]) / step) - a[1]) for a, b in zip(spans, spans[1:])]
        for i, (start, _, chunks, files, encodings) in enumerate(spans):
            data = np.concatenate(chunks)
            dtype = '+'.join(source_names[k] for k in sorted(encodings))
            common = dict(rate=rate, semantics='regular_exact', source_dtype=dtype, files=files,
                          origin='integer_native', start_unix_us=int(start), segment=i,
                          raw=raw, gaps=sum(g > 0 for g in gaps), max_gap=max(gaps, default=0), **station)
            pool.emit(entity, data.astype('<i4', copy=False), [cha], name=f'{entity}__seg{i}__i32',
                      transform='decode_miniseed', **common)
            aligned[net, sta, loc, rate].setdefault(cha, []).append((Fraction(start), data, files, dtype))
    for (net, sta, loc, rate), axes in aligned.items():
        if not gsn:
            names = ('BHZ', 'BH1', 'BH2')
            if all(c in axes for c in names):
                _seismic_axes(pool, net, sta, loc, rate, axes, names)
            continue
        for band in ('BH', 'LH', 'HH'):
            for components in ('Z12', 'ZNE', 'ZRT'):
                names = tuple(band + c for c in components)
                if all(c in axes for c in names):
                    _seismic_axes(pool, net, sta, loc, rate, axes, names, compact_stats=True,
                                  split_group=f'{pool.source.name}/{net}.{sta}', source_time_unit='unix_us')


def _seismic_axes(pool, net, sta, loc, rate, axes, names, **options):
    step = Fraction(1_000_000, 1) / Fraction(str(rate))
    pos = [0, 0, 0]
    segment = 0
    axis_name = '3axis_' + '_'.join(names) if options else '3axis'
    while all(j < len(axes[c]) for c, j in zip(names, pos)):
        chunks = [axes[c][j] for c, j in zip(names, pos)]
        start = max(c[0] for c in chunks)
        ends = [c[0] + len(c[1]) * step for c in chunks]
        offsets = [round((start - c[0]) / step) for c in chunks]
        count = min(len(c[1]) - i for c, i in zip(chunks, offsets))
        if count > 0 and all(abs(c[0] + i * step - start) <= 100 for c, i in zip(chunks, offsets)):
            mat = np.column_stack([c[1][i:i+count] for c, i in zip(chunks, offsets)])
            entity = '.'.join((net, sta, loc))
            pool.emit(entity, mat.astype('<i4', copy=False), names,
                      name=f'{entity}__{axis_name}__seg{segment}__i32', segment=segment,
                      rate=rate, semantics='regular_exact', start_unix_us=int(start),
                      files=[f for c in chunks for f in c[2]], source_dtype='+'.join(sorted({c[3] for c in chunks})),
                      origin='integer_native', transform='decode_miniseed; intersect_sample_grids', **options)
            segment += 1
        pos = [j + int(end == min(ends)) for j, end in zip(pos, ends)]


# Bearing Data Center record IDs, indexed by the published motor load (0–3 hp).
_BEARING_GROUPS = {
    12000: ((7, (105, 118, 130, 144, 156)), (14, (169, 185, 197)),
            (21, (209, 222, 234, 246, 258))),
    48000: ((7, (109, 122, 135, 148, 161)), (14, (174, 189, 201)),
            (21, (213, 226, 238, 250, 262))),
}
_BEARING_IDS = {i: ('normal', 0.0, i - 97, 48000) for i in range(97, 101)}
for _rate, _groups in _BEARING_GROUPS.items():
    for _diameter, _ids in _groups:
        for _kind, _first in zip(('inner', 'ball', 'outer', 'outer', 'outer'), _ids):
            _BEARING_IDS.update((_first + load, (_kind, _diameter / 1000, load, _rate)) for load in range(4))
for _diameter, _ids in ((7, (278, 282, 294, 298, 302)), (14, (274, 286)), (21, (270, 290))):
    for _kind, _first in zip(('inner', 'ball', 'outer', 'outer', 'outer'), _ids):
        _BEARING_IDS.update((_first + load, (_kind, _diameter / 1000, load, 12000)) for load in range(4))
for _diameter, _ids in ((14, (310, 309, 311, 312)), (21, (315, 316, 317, 318))):
    _BEARING_IDS.update((i, ('outer', _diameter / 1000, load, 12000)) for load, i in enumerate(_ids))
_BEARING_IDS[313] = ('outer', .014, 0, 12000)


def _bearing_labels(path):
    stem_num = re.match(r'^(\d+)', path.stem)
    if stem_num and int(stem_num[1]) in _BEARING_IDS:
        return _BEARING_IDS[int(stem_num[1])]
    text = str(path).lower().replace('/', ' ').replace('\\', ' ').replace('_', ' ').replace('-', ' ')
    channels = re.search(r'\b(de|fe)\s*(\d{3})([bir])?\b', text)
    short = re.search(r'\b(ir|or|b)\s*0?(007|014|021|028|040)\b', text)
    diameter = re.search(r'(?<!\d)(007|014|021|028|040)(?!\d)', text)
    fault = ('normal' if 'normal' in text or 'baseline' in text else
             'inner' if 'inner' in text or re.search(r'\bir\b', text) else
             'outer' if 'outer' in text or re.search(r'\bor\b', text) else
             'ball' if 'ball' in text or re.search(r'\bb\b', text) else None)
    if channels:
        fault = fault or {'b': 'ball', 'i': 'inner', 'r': 'outer'}.get(channels[3])
    rate = (48000 if re.search(r'48\s*k', text) or fault == 'normal' else
            12000 if re.search(r'12\s*k|fan end', text) else None)
    load = re.search(r'\b([0-3])\s*(?:hp|load)\b|(?:hp|load)\s*([0-3])\b|\s([0-3])(?:\.mat)$', text)
    diameter_in = int(diameter[1]) / 1000 if diameter else (0.0 if fault == 'normal' else None)
    motor_load = next(int(v) for v in load.groups() if v is not None) if load else None
    return fault, diameter_in, motor_load, rate


def bearing(pool):
    for path in sorted(pool.source.rglob('*.mat')):
        with pool.count_file(path, count_unit='samples'):
            arrays = read_mat_v5(path)
            channels = {}
            for key, values in arrays.items():
                for name in ('DE_time', 'FE_time', 'BA_time'):
                    if key.endswith(name):
                        channels[name] = values.ravel(order='F').astype('f8')
            if 'DE_time' not in channels:
                pool.notes.append(f'{path.name}: no DE_time signal')
                continue
            names = [c for c in ('DE_time', 'FE_time', 'BA_time') if c in channels]
            fault, diameter, load, rate = _bearing_labels(path.relative_to(pool.source))
            if fault is None or load is None or rate is None or diameter is None:
                pool.notes.append(f'{path.name}: incomplete bearing record metadata')
            meta = dict(sampling_rate_hz=rate, fault_class=fault, fault_diameter_in=diameter, motor_load_hp=load)
            if fault is not None and diameter is not None:
                meta.update(task='classification', fault_class_10=f'{fault}_{diameter:.3f}' if fault != 'normal' else fault)
            entity = path.relative_to(pool.source).with_suffix('').as_posix()
            opts = dict(rate=rate, downstream=meta, origin='calibrated_adc', source_dtype='float64', files=[path])
            pool.count('retained_valid', np.isfinite(channels['DE_time']).sum().item())
            pool.count('missing_or_sentinel', (~np.isfinite(channels['DE_time'])).sum().item())
            pool.emit(entity, channels['DE_time'], ['DE_time'], **opts)
            if len(names) > 1:
                n = min(len(channels[c]) for c in names)
                pool.emit(entity, np.column_stack([channels[c][:n] for c in names]), names,
                          name=f'{entity}__channels', transform='decode_mat; select_common_sample_extent', **opts)


def physionet(pool):
    is_mit = pool.source.name == 'PhysioNet-MIT-BIH'
    for path in sorted(pool.source.rglob('*.hea')):
        if is_mit and path.stem not in {'100', '101', '106', '109', '118', '119', '200', '201', '202', '207', '208', '231'}:
            continue
        if not is_mit and not path.with_suffix('.dat').is_file():
            continue
        with pool.count_file(path, count_unit='header_lines'):
            record = read_wfdb(path)
            pool.count('excluded_meta_or_dup', record['header_lines'])
        adc, phys = record['adc'], record['physical']
        n = len(adc)
        complete = int(np.count_nonzero(np.isfinite(phys).all(axis=1)))
        pool.count('retained_valid', complete)
        pool.count('missing_or_sentinel', n - complete)
        signal_paths = []
        for filename, columns in record['signal_files'].items():
            signal_path = path.parent / filename
            signal_paths.append(signal_path)
            valid = int(np.isfinite(phys[:, columns]).all(axis=1).sum())
            pool.file_counts(signal_path, {'retained_valid': valid, 'missing_or_sentinel': n - valid},
                             count_unit='samples', parser='read_wfdb')
        names = record['channel_names']
        bases = np.array([-2048 if code == 212 else -32768 for code in record['formats']], dtype='i4')
        subject = '201' if is_mit and path.stem == '202' else path.stem
        shared = dict(rate=record['sampling_rate_hz'], semantics='implicit_uniform_index',
                      downstream={'subject_id': subject}, files=[path, *sorted(signal_paths)],
                      split_group=f'{pool.source.name}/{subject}', observation_group_id=path.stem)
        clean = np.flatnonzero(np.isfinite(phys).all(axis=0) & (adc != bases).all(axis=0))
        if len(clean) >= 2:
            options = dict(shared, source_dtype='+'.join(sorted({f'wfdb_{record["formats"][i]}' for i in clean})))
            for key, materialize, origin, transform in (
                ('adc_i16', lambda: adc[:, clean], 'integer_adc', 'decode_wfdb'),
                ('adc_u16', lambda: (adc[:, clean].astype('i4') - bases[clean]).astype('u2'), 'offset_integer_adc',
                 'decode_wfdb; subtract_channel_adc_minimum'),
                ('phys_f64', lambda: phys[:, clean], 'calibrated_adc', 'decode_wfdb; subtract_baseline; divide_gain'),
            ):
                data = materialize()
                pool.emit(path.stem, data, [names[i] for i in clean], name=f'{path.stem}__{key}',
                          origin=origin, transform=transform, compact_stats=data.nbytes > 16_000_000, **options)
        for i, name in enumerate(names):
            entity = f'{path.stem}__{name}'
            base = int(bases[i])
            opts = dict(shared, source_dtype=f'wfdb_{record["formats"][i]}', derived_from_multivariate=len(names) > 1)
            shifted = (adc[:, i].astype('i4') - base).astype('u2')
            for key, data, origin, transform, sentinel in (
                ('adc_i16', adc[:, i], 'integer_adc', 'decode_wfdb', base),
                ('adc_u16', shifted, 'offset_integer_adc', f'decode_wfdb; subtract {base}', 0),
                ('phys_f64', phys[:, i], 'calibrated_adc', 'decode_wfdb; subtract_baseline; divide_gain', None),
            ):
                rule = {'kind': 'nan'} if sentinel is None else {'kind': 'reserved-in-band-integer', 'value_decimal': str(sentinel)}
                valid = np.isfinite(data) if sentinel is None else data != sentinel
                complete = bool(valid.all())
                pool.emit(entity, data, [name], name=f'{entity}__{key}', origin=origin, transform=transform,
                          missing_rule={'kind': 'none'} if complete else rule, valid_mask=None if complete else valid,
                          compact_stats=data.nbytes > 16_000_000, **opts)


_SDR = {'SDR-CESM-ATM': ((1800, 3600), '<f4'), 'SDR-Hurricane-ISABEL': ((100, 500, 500), '<f4'),
        'SDR-Miranda': ((256, 384, 384), '<f8'), 'SDR-NYX': ((512, 512, 512), '<f4'),
        'SDR-SCALE-LETKF': ((98, 1200, 1200), '<f4'), 'SDR-QMCPack': ((115, 69, 69, 288), '<f4')}


def scientific(pool):
    shape, dtype = _SDR[pool.source.name]
    for path in sorted(pool.source.rglob('*')):
        if not path.is_file() or path.suffix.lower() not in ('.f32', '.d64', '.f64', '.dat', '.bin', '.raw'):
            continue
        size = path.stat().st_size
        if size != prod(shape) * np.dtype(dtype).itemsize:
            pool.parsed(path, 0, errors=max(1, size // np.dtype(dtype).itemsize), parser='raw_spatial_field')
            pool.record([path], 'error', f'byte count {size} does not match {shape} {dtype}')
            continue
        field = np.memmap(path, dtype=dtype, mode='r', shape=shape)
        pool.parsed(path, field.size, field.size, parser='raw_spatial_field', format=path.suffix[1:],
                    shape=list(shape), source_dtype=dtype, byte_order='little', order='C')
        entity = path.relative_to(pool.source).as_posix()
        opts = dict(files=[path], origin='binary_ieee754', field=True, semantics='spatial_grid', domain_axis='spatial',
                    source_format=path.suffix[1:], compact_stats=True)
        if field.ndim == 4:
            opts['zfp_field_shape'] = list(reversed(shape))
        parent = pool.emit(entity, field, **opts)
        if field.ndim == 3:
            pool.emit(entity, field[len(field) // 2], name=f'{entity}__midplane', spatial_view='2d_slice',
                      parent_field_shape=list(field.shape), parent_dataset_id=parent['dataset_id'],
                      slice_axis=0, slice_index=len(field) // 2, transform='decode_field; select_middle_plane', **opts)
        elif field.ndim == 4:
            opts.pop('zfp_field_shape')
            pool.emit(entity, field[len(field) // 2], name=f'{entity}__central_3d', spatial_view='central_3d_slice',
                      parent_field_shape=list(field.shape), parent_dataset_id=parent['dataset_id'],
                      slice_axis=0, slice_index=len(field) // 2, transform='decode_field; select_central_3d_slice', **opts)


def particle_stream(pool):
    name = pool.source.name
    for path in sorted(pool.source.rglob('*')):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if name == 'SDR-EXAFEL' and suffix not in ('.u16', '.raw', '.bin'):
            continue
        if name != 'SDR-EXAFEL' and suffix not in ('.f32', '.bin', '.raw', '.dat'):
            continue
        dtype = '<u2' if name == 'SDR-EXAFEL' else '<f4'
        if not path.stat().st_size or path.stat().st_size % np.dtype(dtype).itemsize:
            pool.parsed(path, 0, errors=1, parser='raw_particle_stream')
            pool.record([path], 'error', 'invalid file size for source dtype')
            continue
        values = np.memmap(path, dtype=dtype, mode='r')
        missing = sum(int((~np.isfinite(values[start:start + 1_000_000])).sum())
                      for start in range(0, values.size, 1_000_000)) if values.dtype.kind == 'f' else 0
        pool.parsed(path, values.size, values.size, missing=missing, parser='raw_particle_stream',
                    shape=list(values.shape), source_dtype=dtype, byte_order='little')
        pool.emit(path.relative_to(pool.source).as_posix(), values, [path.stem], files=[path],
                  source_dtype=np.dtype(dtype).name, origin='binary_integer' if dtype == '<u2' else 'binary_ieee754',
                  transform='read_native_particle_stream', semantics='non_temporal',
                  source_format=suffix[1:], compact_stats=True)
