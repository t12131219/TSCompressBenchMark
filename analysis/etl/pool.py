"""Canonical output and source observation accounting."""

from collections import Counter, defaultdict
from contextlib import contextmanager
from pathlib import Path
import json
import re

import numpy as np

from . import metrics_p2 as metrics
from . import taxonomy


VERSION = '5.0.0'
TICKS_PER_MS = dict(unix_ms=1, unix_us=1000, unix_ns=1_000_000)
TEMPORAL_FOLDERS = dict(time_series_timestamped='timestamped', time_series_indexed='indexed',
                        non_temporal_table='non_temporal', spatial_field='spatial_field')
SEED = 42
ROOTS = dict(v='datasets_final', tv='datasets_final_with_timestamp',
             spatial='datasets_final_scientific', missing_suite='datasets_final_missing')
COUNT_FIELDS = ('retained_valid', 'excluded_meta_or_dup', 'missing_or_sentinel', 'parse_error')


def slug(value):
    return re.sub(r'[^a-zA-Z0-9._-]+', '_', str(value)).strip('._') or 'unnamed'


def save_array(path, values):
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, values, allow_pickle=False)
    return path.stat().st_size


def write_tv(path, values, times, columns, *, time_unit='unix_ms'):
    if time_unit not in TICKS_PER_MS:
        raise ValueError(f'unsupported time unit: {time_unit}')
    matrix = values.reshape(len(values), len(columns))
    dtype = np.dtype([('timestamp', '<i8'), *[(c, values.dtype) for c in columns]])
    path.parent.mkdir(parents=True, exist_ok=True)
    stored = np.lib.format.open_memmap(path, mode='w+', dtype=dtype, shape=(len(matrix),))
    step = max(1, (8 * 1024**2) // dtype.itemsize)
    for start in range(0, len(matrix), step):
        stop = start + step
        stored['timestamp'][start:stop] = times[start:stop]
        for i, column in enumerate(columns):
            stored[column][start:stop] = matrix[start:stop, i]
    stored.flush()
    del stored
    published = np.load(path, mmap_mode='r', allow_pickle=False, max_header_size=65536)
    for start in range(0, len(matrix), step):
        batch = published[start:start + step]
        recovered = batch.view('u1').reshape(len(batch), dtype.itemsize)[:, 8:]
        if recovered.tobytes() != matrix[start:start + step].tobytes():
            raise ValueError(f'{path}: timestamped values differ from the value-only array')


def value_metadata(values, columns, valid, *, field=False):
    rows = len(values)
    counts = ([int(np.count_nonzero(valid))] if field else
              np.count_nonzero(valid.reshape(rows, len(columns)), axis=0).tolist())
    complete = int(np.count_nonzero(valid if field or values.ndim == 1 else valid.all(axis=1)))
    return dict(shape=list(values.shape), dtype=values.dtype.name, row_count=rows,
                slice_offset=0, slice_rows=rows, slice_length=rows, value_bytes=values.nbytes,
                n_elements=values.size, valid_row_count=complete,
                valid_count_by_column=dict(zip(columns, counts, strict=True)),
                has_missing=not bool(valid.all()), missing_rate=float(1 - np.count_nonzero(valid) / valid.size))


def value_stats(values, valid_mask, *, table=False, ordered=True):
    values_1d = values[:, 0] if table else values
    mask_1d = valid_mask[:, 0] if table else valid_mask
    return dict(
        acf1=metrics.compute_acf1(values_1d, valid_mask=mask_1d) if ordered else None,
        **metrics.compute_beta_stats(values, valid_mask=valid_mask),
        **metrics.compute_zero_run_stats(values_1d, valid_mask=mask_1d),
        **(metrics.compute_multivariate_pc1(values, valid_mask=valid_mask) if table else
           dict(pc1_var_ratio=None, mean_abs_col_corr=None, coupling_regime=None)))


def timestamp_order_stats(times):
    ticks = np.asarray(times)
    pairs = max(0, len(ticks) - 1)
    count = int(np.count_nonzero(ticks[1:] < ticks[:-1]))
    return dict(raw_out_of_order_count=count, raw_out_of_order_ratio=count / pairs if pairs else 0.0)


def sampled_value_stats(values, *, table, ordered, row_budget, rule=None):
    blocks = min(16, max(1, len(values) // 4096), row_budget)
    length = min(4096, len(values) // blocks, row_budget // blocks)
    edges = np.linspace(0, len(values), blocks + 1, dtype=np.int64)
    rng = np.random.default_rng(SEED)
    starts = rng.integers(edges[:-1], edges[1:] - length + 1)
    sample = np.concatenate([values[start:start + length] for start in starts])
    signal = sample[:, 0] if table else sample.ravel()
    # Invalid separators keep each sampled block's runs and adjacent pairs independent.
    separated = np.zeros((blocks, length + 1), dtype=signal.dtype)
    separated[:, :length] = signal.reshape(blocks, length)
    sample_valid = metrics.valid_mask_for_values(sample, rule)
    valid = np.zeros(separated.shape, dtype=bool)
    valid[:, :length] = (sample_valid[:, 0] if table else sample_valid.ravel()).reshape(blocks, length)
    return dict(stats_sample_rows=len(sample),
                acf1=metrics.compute_acf1(separated, sample_limit=separated.size, valid_mask=valid) if ordered else None,
                **metrics.compute_zero_run_stats(separated, valid_mask=valid),
                **metrics.compute_beta_stats(sample, valid_mask=sample_valid),
                **(metrics.compute_multivariate_pc1(sample, sample_rows=len(sample), valid_mask=sample_valid) if table else
                   dict(pc1_var_ratio=None, mean_abs_col_corr=None, coupling_regime=None)))


class Pool:
    def __init__(self, source, root, domain, *, extracted_cache=None, staging=None):
        self.source, self.root, self.domain = Path(source), Path(root), domain
        self.cache, self.staging = extracted_cache, staging
        self.prefer_forecast = True
        self.entries = []
        self.candidates = []
        self.keys = set()
        self.counts = dict.fromkeys(COUNT_FIELDS, 0)
        self.raw = 0
        self.notes = []
        self.source_stats = defaultdict(Counter)
        self.file_notes = defaultdict(list)
        self.parse_stats = defaultdict(dict)

    def count(self, category, n=1, *, path=None):
        self.raw += n
        self.counts[category] += n
        if path is not None:
            self.file_counts(path, {category: n})

    def write_downstream_label(self, rel_subpath, data):
        path = Path('downstream_labels') / rel_subpath
        if isinstance(data, np.ndarray) and path.suffix == '.npy':
            save_array(self.root / path, data)
        elif isinstance(data, (dict, list)) and path.suffix == '.json':
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(json.dumps(data, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')
        else:
            raise ValueError('labels must be a NumPy array (.npy), dict or list (.json)')
        return path.as_posix()

    def extracted_source(self, name):
        path = Path(self.cache) / name if self.cache is not None else None
        return path if path is not None and path.is_dir() else None

    def relative(self, paths):
        result = []
        for path in map(Path, paths):
            if path.is_relative_to(self.source):
                path = Path(self.source.name) / path.relative_to(self.source)
            elif self.cache is not None and path.is_relative_to(self.cache):
                path = path.relative_to(self.cache)
            elif not path.is_absolute() and path.parts[0] != self.source.name:
                path = Path(self.source.name) / path
            result.append(path.as_posix())
        return list(dict.fromkeys(result))

    def record(self, paths, status, note=None):
        for path in self.relative(paths):
            self.source_stats[path][status] += 1
            if note and note not in self.file_notes[path]:
                self.file_notes[path].append(note)

    def file_counts(self, path, counts, *, member=None, **details):
        for rel in self.relative([path]):
            keys = (rel,) if member is None else (rel, (rel, member))
            for key in keys:
                record = self.parse_stats[key]
                for field, count in counts.items():
                    record[field] = record.get(field, 0) + int(count)
            if member is not None:
                self.parse_stats[rel]['archive_total'] = True
            record.update(details)

    @contextmanager
    def count_file(self, path, *, member=None, **details):
        initial = self.counts.copy()
        try:
            yield
        except Exception as exc:
            details.update(status='error', notes=str(exc))
            raise
        finally:
            counts = {key: self.counts[key] - initial[key] for key in COUNT_FIELDS}
            self.file_counts(path, counts, member=member, **details)

    def parsed(self, path, rows, values=0, *, missing=0, excluded=0, errors=0, member=None, **details):
        counts = dict(retained_valid=int(rows) - int(missing), missing_or_sentinel=int(missing),
                      excluded_meta_or_dup=int(excluded), parse_error=int(errors))
        for category, count in counts.items():
            self.count(category, count)
        self.file_counts(path, dict(counts, parsed_rows=rows, parsed_values=values), member=member, **details)

    def register_missing_candidate(self, entity, values, columns=None, *, gap_kind='value_missing', **kwargs):
        return self.emit(entity, values, columns, gap_kind=gap_kind, **kwargs)

    def emit(self, entity, values, columns=None, *, name=None, times=None, rate=None,
             semantics=None, origin=None, source_dtype=None, files=(), view='natural_continuous',
             field=False, temporal_index=False, tensor_shape=None, compact_stats=False, raw=None, gaps=0, max_gap=0, missing_policy='none',
             missing_rule=None, valid_mask=None, downstream=None, transform='decode', gap_kind=None,
             time_unit='unix_ms', raw_out_of_order_count=0, raw_out_of_order_ratio=0.0, label_path=None, **extra):
        values = np.asarray(values)
        if not values.size:
            self.record(files, 'excluded_empty_or_degenerate')
            return
        field_shape = list(values.shape) if field else None
        if times is not None:
            if time_unit not in TICKS_PER_MS:
                raise ValueError(f'unsupported time unit: {time_unit}')
            transform += f'; separate_{time_unit}'
        if field and values.ndim > 2:
            original_ndim = values.ndim
            values = values.ravel(order='C')
            extra.setdefault('spatial_view', f'full_{original_ndim}d')
            extra.setdefault('order', 'C')
            transform += '; flatten_c_order'
        values = np.ascontiguousarray(values, dtype=values.dtype.newbyteorder('<'))
        columns = list(columns or [f'value_{i + 1}' for i in range(values.shape[1] if values.ndim == 2 and not field else 1)])
        base = f'{slug(self.source.name)}__{slug(name or entity)}'
        key, ordinal = base, 1
        while key in self.keys:
            ordinal += 1
            key = f'{base}__{ordinal}'
        self.keys.add(key)
        rule = missing_rule or {'kind': 'none'}
        ordered = not field and semantics != 'non_temporal' and (
            semantics is not None or not taxonomy.is_non_temporal_source(self.source.name))
        compact_stats = compact_stats and values.nbytes > 16_000_000 and valid_mask is None
        if compact_stats:
            table = values.ndim == 2 and not field
            width = len(columns)
            step = max(1, 8_000_000 // (values.nbytes // len(values)))
            complete_rows = 0
            valid_counts = np.zeros(width, dtype='i8')
            if values.dtype.kind in 'iu' and rule['kind'] == 'none':
                valid_counts[:] = values.size if field else len(values)
                complete_rows = int(valid_counts[0])
            else:
                copied = False
                for start in range(0, len(values), step):
                    batch = values[start:start + step].reshape(-1, width)
                    valid = metrics.valid_mask_for_values(batch, rule)
                    valid_counts += valid.sum(axis=0)
                    complete_rows += int(valid.all(axis=1).sum()) if width > 1 else int(valid.sum())
                    if batch.dtype.kind == 'f' and not valid.all():
                        rule = {'kind': 'nan'}
                        inf = np.isinf(batch)
                        if inf.any():
                            if not copied:
                                values = values.copy()
                                copied = True
                                batch = values[start:start + step].reshape(-1, width)
                            batch[inf] = np.nan
            missing = values.size - int(valid_counts.sum())
            sample = values.ravel() if field else values
            stats = sampled_value_stats(sample, table=table, ordered=ordered,
                                        row_budget=8_000_000 // (sample.nbytes // len(sample)), rule=rule)
            metadata = dict(shape=list(values.shape), dtype=values.dtype.name, row_count=len(values),
                            slice_offset=0, slice_rows=len(values), slice_length=len(values),
                            value_bytes=values.nbytes, n_elements=values.size, valid_row_count=complete_rows,
                            valid_count_by_column=dict(zip(columns, valid_counts.tolist(), strict=True)),
                            has_missing=bool(missing), missing_count=missing, missing_rate=missing / values.size)
        if not compact_stats:
            valid = metrics.valid_mask_for_values(values, rule)
            if valid_mask is not None:
                valid &= valid_mask
            if values.dtype.kind == 'f' and not np.isfinite(values).all():
                rule = {'kind': 'nan'}
                if np.isinf(values).any():
                    values = values.copy()
                    values[np.isinf(values)] = np.nan
            metadata = value_metadata(values, columns, valid, field=field)
            stats = value_stats(values, valid, table=values.ndim == 2 and not field,
                                ordered=ordered)
        if times is not None:
            times = np.asarray(times, dtype='<i8')
            if times.shape != (len(values),):
                raise ValueError(f'{entity}: timestamps must match the observation range')
            if semantics is None:
                diffs = np.diff(times)
                uniform = len(diffs) > 0 and diffs[0] > 0 and np.all(diffs == diffs[0])
                semantics = 'regular_exact' if uniform else 'irregular_event'
                rate = rate or (1000 * TICKS_PER_MS[time_unit] / int(diffs[0]) if uniform else None)
        semantics = semantics or ('spatial_grid' if field else 'non_temporal' if taxonomy.is_non_temporal_source(self.source.name)
                                  else 'implicit_uniform_index' if rate is not None else 'ordered_index')
        n = len(values)
        raw = n if raw is None else raw
        tier = 'spatial_field' if field else metrics.classify_size_tier(n)
        layout = '3d_temporal_tensor' if tensor_shape else 'scientific_field' if field else '2d_values' if values.ndim == 2 else '1d_values'
        tracks = ['feature_catalog']
        if view == 'natural_continuous' and not field:
            tracks.append('short_record' if n < 1000 else 'core_cr')
            if n >= 100000:
                tracks.append('long_stream_throughput')
            if downstream and downstream.get('task') in ('classification', 'forecasting'):
                tracks.append('downstream_' + downstream['task'])
        entry = dict(dataset_id=key, view=view, pool='main' if view == 'natural_continuous' else view,
                     source_dir=self.source.name, entity_id=str(entity), source_files=self.relative(files),
                     domain=self.domain, format='npy', layout=layout, field_shape=field_shape, columns=columns,
                     source_dtype=source_dtype or values.dtype.name,
                     numeric_origin=origin or ('integer_native' if values.dtype.kind in 'iu' else 'decimal_native'),
                     time_semantics=semantics, sampling_rate_hz=rate, time_unit=None, has_time_axis=False,
                     source_time_unit=time_unit if times is not None else None, label_path=label_path,
                     raw_out_of_order_count=raw_out_of_order_count, raw_out_of_order_ratio=raw_out_of_order_ratio,
                     missing_policy=missing_policy, missing_rule=rule,
                     raw_row_count=raw, gap_count=gaps, max_gap_steps=max_gap, segment_id=0,
                     size_tier=tier, eligible_tracks=tracks, downstream_meta=downstream or {},
                     provenance_transform=transform, etl_version=VERSION,
                     **metadata, **stats)
        observation = extra.get('observation_group_id', str(entity))
        entry.update(observation_id=f'{self.source.name}/{observation}',
                     split_group=f'{self.source.name}/{observation}', source_has_timestamp=times is not None,
                     retention_ratio=entry['valid_row_count'] / raw if raw else None)
        entry.update(extra)
        entry.setdefault('derived_from_multivariate', False)
        taxonomy.apply_taxonomy(entry)
        temporal = entry['temporal_class'] = TEMPORAL_FOLDERS[entry['temporal_nature']]
        if not field and view == 'natural_continuous' and (gap_kind or entry['has_missing']):
            entry.update(gap_kind=gap_kind or 'value_missing', missing_policy='preserve')
            self.record(files, 'missing_candidates')
            if self.staging is None:
                candidate = (entry, values, times)
            else:
                value_path = Path(self.staging) / f'{key}.npy'
                time_path = Path(self.staging) / f'{key}.time.npy' if times is not None else None
                save_array(value_path, values)
                if time_path is not None:
                    save_array(time_path, times)
                candidate = (entry, value_path, time_path)
            self.candidates.append(candidate)
            return entry
        representation = 'spatial' if field else 'v'
        if field:
            folder = Path('Spatial_Field') / ('volumes_4d' if len(field_shape) == 4 else
                                              'volumes_3d' if len(field_shape) == 3 else
                                              'planes_2d' if 'parent_dataset_id' in extra else 'fields_2d')
        elif view == 'natural_continuous':
            folder = Path(view) / temporal / ('tensor_3d' if tensor_shape else
                                              'multivariate' if values.ndim == 2 else 'univariate') / tier
        else:
            folder = Path(view)
        relpath = (folder / f'{key}.npy').as_posix()
        path = self.root / ROOTS[representation] / relpath
        if tensor_shape:
            values = values.reshape(tensor_shape)
            entry['shape'] = list(tensor_shape)
        size = save_array(path, values)
        entry.update(representation=representation, path=relpath, file_size_bytes=size)
        self.entries.append(entry)
        self.record(files, {'main': 'published_clean', 'legacy_repro': 'published_legacy_repro',
                            'shuffled_control': 'published_control'}[entry['pool']] if not field else 'published_spatial')
        if times is not None:
            write_tv(self.root / ROOTS['tv'] / relpath, np.load(path, mmap_mode='r', allow_pickle=False), times, columns,
                     time_unit=time_unit)
            self.entries.append(dict(entry, representation='tv', layout='structured_tv', has_time_axis=True,
                                     time_unit=time_unit, time_bytes=times.nbytes, v_bytes_verified=True,
                                     provenance_transform=transform + f'; attach_{time_unit}; verify_v_bytes'))
        return entry

    def series(self, entity, values, columns, *, times=None, joint=True, scalars=True,
               missing_rules=None, gap_kind=None, **kwargs):
        """Publish complete columns and compatible joint tables over the same rows."""
        rules = missing_rules or [{'kind': 'none'}] * len(columns)
        groups = defaultdict(list)
        for name, col, rule in zip(columns, values, rules, strict=True):
            groups[col.dtype, () if col.dtype.kind == 'f' else tuple(sorted(rule.items()))].append((name, col, rule))
        common = dict(kwargs, observation_group_id=str(entity), times=times)

        def publish(array, names, rule, **options):
            missing = gap_kind and not metrics.valid_mask_for_values(array, rule).all()
            self.emit(entity, array, names, missing_rule=rule, gap_kind='value_missing' if missing else gap_kind, **common, **options)

        if scalars or len(columns) == 1:
            for name, col, rule in zip(columns, values, rules, strict=True):
                publish(col, [name], rule, name=f'{entity}__{name}', physical_quantity=name,
                        derived_from_multivariate=len(columns) > 1)
        if not joint or len(columns) < 2:
            return
        dtype = np.result_type(*(c.dtype for c in values))
        # Only combine numeric columns when a homogeneous array preserves their values.
        if dtype.kind == 'f' and any(c.dtype.kind in 'iu' and c.size and
                                     max(abs(int(c.min())), abs(int(c.max()))) > 2**53 for c in values):
            compatible = groups.values()
        elif any(r['kind'] in ('sentinel', 'reserved-in-band-integer') for r in rules) and (
                dtype.kind == 'f' or any(r != rules[0] for r in rules)):
            # A float joint can encode per-column integer sentinels as NaN.
            if any(c.dtype.kind in 'iu' and max(abs(int(c.min())), abs(int(c.max()))) > 2**53 for c in values):
                compatible = groups.values()
            else:
                converted = []
                for name, col, rule in zip(columns, values, rules, strict=True):
                    array = col.astype('f8')
                    array[~metrics.valid_mask_for_values(col, rule)] = np.nan
                    converted.append((name, array, {'kind': 'nan'}))
                compatible = [converted]
        else:
            compatible = [list(zip(columns, values, rules, strict=True))]
        for group in compatible:
            if len(group) > 1:
                names, cols, rules_group = zip(*group)
                matrix = np.column_stack(cols)
                rule = ({'kind': 'nan'} if matrix.dtype.kind == 'f' and any(r['kind'] == 'nan' for r in rules_group)
                        else rules_group[0] if all(r == rules_group[0] for r in rules_group) else {'kind': 'none'})
                publish(matrix, list(names), rule, name=f'{entity}__{matrix.dtype}', derived_from_multivariate=False)


def sprintz(pool, entity, sequences, files):
    if len(sequences) < 2:
        return
    pieces = [sequences[0]]
    for left, right in zip(sequences, sequences[1:]):
        pieces.extend((np.linspace(left[-1], right[0], 7)[1:-1], right))
    values = np.concatenate(pieces).astype('f8')
    common = dict(view='legacy_repro', files=files, semantics='stitched_index')
    pool.emit(entity, values, name=f'{entity}__sprintz_bridge', transform='concatenate_with_5_linear_points', **common)
    lo, hi = float(values.min()), float(values.max())
    for bits in (8, 16):
        span = (1 << bits) - 1
        step = (hi - lo) / span
        q = np.rint((values - lo) / step).clip(0, span).astype(f'uint{bits}') if step else np.zeros(len(values), f'uint{bits}')
        error = float(np.max(np.abs(q.astype('f8') * step + lo - values)))
        pool.emit(entity, q, name=f'{entity}__sprintz_u{bits}', source_dtype='float64',
                  origin='quantized_float', transform=f'concatenate_with_5_linear_points; minmax_quantize_uint{bits}',
                  quantization={'min': lo, 'max': hi, 'levels': span + 1, 'step': step, 'max_abs_error': error}, **common)

