"""Publish real and controlled missing observations using the typed input engine."""

from collections import defaultdict
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
import struct

import numpy as np

from tscb.inputs.typed_input import (
    CODES, checked_rule, constant_value, float_word, floating_fill_word,
    integer_bounds, missing_mask, require,
)

from .metrics_p2 import classify_size_tier, valid_mask_for_values
from . import taxonomy
from .pool import ROOTS, sampled_value_stats, save_array, value_metadata, value_stats, write_tv


METHODS = dict(raw_missing='raw_missing', linear='impute_linear', forward_fill='impute_forward_fill',
               backward_fill='impute_backward_fill', zero='impute_zero', median='impute_median',
               drop_missing='drop_missing', constant='constant_diagnostic')
RATES = (0.01, 0.05, 0.10, 0.20)
PATTERNS = ('random_point', 'contiguous_block', 'multi_burst')
SEEDS = (0, 1, 2, 3, 4)
LARGE_SYNTHETIC_BYTES = 512_000
ULTRALONG_SYNTHETIC_BYTES = 4_000_000
FAST_LINEAR_MISSING_THRESHOLD = 50_000


def unused_integer(values):
    bounds = np.iinfo(values.dtype)
    for candidate in (bounds.min, bounds.max, 0):
        if not np.any(values == candidate):
            return candidate
    unique = np.unique(values)
    # Unsigned subtraction also handles the distance between int64 endpoints.
    gaps = np.flatnonzero(np.diff(unique.astype('u8')) > 1)
    if gaps.size:
        return int(unique[gaps[0]]) + 1
    raise ValueError(f'no unused integer sentinel in {values.dtype.name}')


def _array(value):
    return np.load(value, mmap_mode='r', allow_pickle=False) if isinstance(value, Path) else value


def _representative_real(candidates):
    grouped = defaultdict(dict)
    for item in candidates:
        e = item[0]
        if e.get('publish_all_missing'):
            yield item
            continue
        subset = e['entity_id'].lower() if e['source_dir'] == 'AMPds2' else ''
        category = next((kind for kind in ('weather', 'billing') if kind in subset), '')
        key = (e['gap_kind'], e['layout'], e['dtype'], e['time_semantics'], category)
        group = grouped[e['source_dir']]
        rank = (e['valid_row_count'] == 0, e['row_count'] > 100_000,
                -min(e['row_count'], 100_000), e['dataset_id'])
        if key not in group or rank < group[key][0]:
            group[key] = rank, item
    for groups in grouped.values():
        yield from (item for _, item in sorted(groups.values(), key=lambda choice: choice[0]))


def _crosses_gap(mask, boundaries, method):
    for at in boundaries:
        before, after = mask[at - 1], mask[at]
        if method in ('backward_fill', 'linear') and before.any():
            return True
        if method in ('forward_fill', 'linear') and after.any():
            return True
    return False


def _drop_rows(path, values, keep):
    path.parent.mkdir(parents=True, exist_ok=True)
    result = np.lib.format.open_memmap(path, mode='w+', dtype=values.dtype,
                                       shape=(int(np.count_nonzero(keep)), *values.shape[1:]))
    start = 0
    for offset in range(0, len(values), 65536):
        batch = values[offset:offset + 65536][keep[offset:offset + 65536]]
        result[start:start + len(batch)] = batch
        start += len(batch)
    result.flush()
    return result



def _diagnostic_constant(entry, values, mask):
    if entry.get('source_placeholder') is not None:
        return entry['source_placeholder']
    observed = values[~mask.reshape(values.shape)]
    if not observed.size:
        raise ValueError('no observed values for the diagnostic constant')
    integer = values.dtype.kind in 'iu'
    cast = int if integer else float
    lo, hi = cast(observed.min()), cast(observed.max())
    span = hi - lo
    if not span:
        raise ValueError('observed values have zero span')
    fill = lo - span
    if values.dtype.kind == 'u' and fill < 0:
        fill = hi + span
    bounds = np.iinfo(values.dtype) if integer else np.finfo(values.dtype)
    if not bounds.min <= fill <= bounds.max or (not integer and lo <= values.dtype.type(fill) <= hi):
        raise ValueError('diagnostic constant is not representable outside the observed range')
    return fill

def _check_array_no_sentinel(arr, is_float, rule):
    if is_float:
        require(bool(np.all(np.isfinite(arr))), 'imputation result collides with missing sentinel')
    elif rule['kind'] != 'none':
        goal = rule['value'] if rule['kind'] == 'sentinel' else rule['sentinel']
        require(not bool(np.any(arr == goal)), 'imputation result collides with missing sentinel')


def _fast_impute(values, mask, canonical_rule, method, rounding, before_sha, *, fill_value=None):
    n, width = mask.shape
    dtype_name = values.dtype.name
    is_float = dtype_name.startswith('float')
    word_struct = struct.Struct('<' + CODES[dtype_name])
    counts = np.count_nonzero(mask, axis=0).tolist()
    needs_fill = any(counts)
    fixed_method = method in ('constant', 'median', 'zero')
    resolved = [None] * width
    out = values.copy() if needs_fill else values
    if needs_fill or fixed_method:
        src = values.reshape(n, width)
        mat = out.reshape(n, width)
        for j, count in enumerate(counts):
            if not (count or fixed_method):
                continue
            col_mask = mask[:, j]
            col = src[:, j]
            fixed = None
            if method == 'zero':
                fixed = word_struct.pack(0)
            elif method == 'constant':
                cval = constant_value(fill_value)
                if is_float:
                    fixed = floating_fill_word(cval, dtype_name)
                else:
                    lo, hi = integer_bounds(dtype_name)
                    require(lo <= cval <= hi and cval == int(cval),
                            'constant fill_value must be an exact integer within dtype range')
                    fixed = word_struct.pack(int(cval))
            elif method == 'median':
                obs = col[~col_mask]
                require(obs.size > 0, 'median cannot fill an all-missing column')
                mid = obs.size // 2
                if obs.size % 2:
                    mid_val = np.partition(obs, mid)[mid].item()
                    fixed = word_struct.pack(mid_val)
                else:
                    part = np.partition(obs, (mid - 1, mid))
                    val_frac = (Fraction(part[mid - 1].item()) + Fraction(part[mid].item())) / 2
                    if is_float:
                        fixed = floating_fill_word(val_frac, dtype_name)
                    else:
                        require(rounding != 'exact' or val_frac.denominator == 1,
                                'integer median requires explicit rounding')
                        lo, hi = integer_bounds(dtype_name)
                        rounded = round(val_frac)
                        require(lo <= rounded <= hi, 'integer median is outside dtype range')
                        fixed = word_struct.pack(rounded)
            if fixed is not None:
                if count or method == 'constant':
                    require(not any(missing_mask(fixed, dtype_name, canonical_rule)),
                            'imputation result collides with missing sentinel')
                scalar = word_struct.unpack(fixed)[0]
                if count:
                    mat[col_mask, j] = scalar
                resolved[j] = scalar
                continue
            if method == 'forward_fill':
                require(not col_mask[0], 'forward_fill has no preceding valid value')
                idx = np.maximum.accumulate(np.where(~col_mask, np.arange(n, dtype=np.intp), 0))
                filled = col[idx[col_mask]]
                _check_array_no_sentinel(filled, is_float, canonical_rule)
                mat[col_mask, j] = filled
            elif method == 'backward_fill':
                require(not col_mask[-1], 'backward_fill has no following valid value')
                rev_idx = np.maximum.accumulate(np.where(~col_mask[::-1], np.arange(n, dtype=np.intp), 0))
                idx = (n - 1) - rev_idx[::-1]
                filled = col[idx[col_mask]]
                _check_array_no_sentinel(filled, is_float, canonical_rule)
                mat[col_mask, j] = filled
            elif method == 'linear':
                require(count < n, 'linear cannot fill an all-missing column')
                padded = np.empty(n + 2, dtype=np.int8)
                padded[0] = 0
                padded[-1] = 0
                padded[1:-1] = col_mask
                diffs = np.diff(padded)
                starts = np.flatnonzero(diffs == 1)
                ends = np.flatnonzero(diffs == -1)
                use_fast_float = is_float and count > FAST_LINEAR_MISSING_THRESHOLD
                for first, last in zip(starts.tolist(), ends.tolist()):
                    if first == 0:
                        val = col[last]
                        _check_array_no_sentinel(val, is_float, canonical_rule)
                        mat[first:last, j] = val
                    elif last == n:
                        val = col[first - 1]
                        _check_array_no_sentinel(val, is_float, canonical_rule)
                        mat[first:last, j] = val
                    else:
                        start = col[first - 1].item()
                        stop = col[last].item()
                        if start == stop:
                            val = col[first - 1]
                            _check_array_no_sentinel(val, is_float, canonical_rule)
                            mat[first:last, j] = val
                            continue
                        span = last - first + 1
                        if not is_float and rounding == 'exact':
                            delta = stop - start
                            require(delta % span == 0, 'integer interpolation requires explicit rounding')
                            step = delta // span
                            vals = np.array([start + step * k for k in range(1, span)], dtype=values.dtype)
                            _check_array_no_sentinel(vals, False, canonical_rule)
                            mat[first:last, j] = vals
                        elif use_fast_float:
                            steps = np.arange(1, span, dtype=np.float64)
                            vals = (((span - steps) * float(start) + steps * float(stop)) / float(span)).astype(values.dtype)
                            _check_array_no_sentinel(vals, True, canonical_rule)
                            mat[first:last, j] = vals
                        else:
                            f_start, f_stop = Fraction(start), Fraction(stop)
                            buf = bytearray((last - first) * word_struct.size)
                            for offset_i, pos in enumerate(range(first, last)):
                                val_frac = (f_start * (last - pos) + f_stop * (pos - first + 1)) / span
                                if is_float:
                                    word = float_word(float(val_frac), dtype_name, lambda: val_frac)
                                else:
                                    require(rounding != 'exact' or val_frac.denominator == 1,
                                            'integer interpolation requires explicit rounding')
                                    word = word_struct.pack(round(val_frac))
                                require(not any(missing_mask(word, dtype_name, canonical_rule)),
                                        'imputation result collides with missing sentinel')
                                at = offset_i * word_struct.size
                                buf[at:at + word_struct.size] = word
                            mat[first:last, j] = np.frombuffer(buf, dtype=values.dtype)
    after_sha = sha256(memoryview(np.ascontiguousarray(out))).hexdigest() if needs_fill else before_sha
    provenance = dict(
        fill_rules=[method] * width,
        resolved_fill_values=resolved,
        valid_counts=[n - c for c in counts],
        before_values_sha256=before_sha,
        after_values_sha256=after_sha,
    )
    return out, provenance


def _variants(root, entry, values, times, mask, *, key, origin, rule, metadata, constant, unavailable_raw=None):
    n, width = mask.shape
    columns = entry['columns']
    mask_path = f'masks/{key}.npy'
    save_array(root / mask_path, mask)
    missing_counts = np.count_nonzero(mask, axis=0).tolist()
    missing_kind = entry.get('gap_kind', 'value_missing')
    common = dict(entry, origin=origin, parent_dataset_id=entry['dataset_id'],
                  parent_observation_id=entry.get('observation_group_id', entry['dataset_id']),
                  experiment_window_id=key, split_group=entry['split_group'],
                  input_rows=n, mask_path=mask_path, mask_shape=[n, width], missing_count_by_column=dict(zip(columns, missing_counts)),
                  missing_counts=missing_counts, input_slots=int(mask.size),
                  input_missing_count=int(sum(missing_counts)),
                  input_missing_rate=float(sum(missing_counts) / mask.size) if mask.size else 0.0,
                  actual_missing_rate=sum(missing_counts) / mask.size, missing_kind=missing_kind,
                  raw_missing_rule=rule, time_gap_boundaries=entry.get('time_gap_boundaries', []),
                  view=origin, pool='missing_suite', csv_path=None, csv_round_trip_verified=False, **metadata)
    common.pop('path', None)
    if origin == 'synthetic':
        common['provenance_transform'] += '; generate_missing_mask; encode_missing_values' if unavailable_raw is None else '; generate_missing_mask'
    canonical_rule = None
    before_sha = None
    if missing_kind != 'time_gap_only':
        canonical_rule = checked_rule(rule, values.dtype.name)
        before_sha = sha256(memoryview(np.ascontiguousarray(values))).hexdigest()
    for method, folder in METHODS.items():
        if method == 'constant' and not constant:
            continue
        options = {'method': method, 'integer_rounding': 'exact'}
        row = dict(common, dataset_id=f'{key}__{folder}', representation='v', variant=folder,
                   method=method, status='ok', has_time_axis=False, time_unit=None,
                   integer_rounding='exact' if method not in ('raw_missing', 'drop_missing') else None,
                   keep_rows_source='mask_complete_rows' if method == 'drop_missing' else 'identity')
        taxonomy.apply_taxonomy(row)
        relpath = f'{origin}/{folder}/{row["dataset_id"]}.npy'
        try:
            if method == 'raw_missing':
                if unavailable_raw:
                    raise ValueError(unavailable_raw)
                result, ticks, file_rule, valid = values, times, rule, ~mask.reshape(values.shape)
            elif missing_kind == 'time_gap_only':
                raise ValueError('time gaps do not have value positions to fill or drop')
            elif method == 'drop_missing':
                row['label_path'] = None
                keep = ~mask.any(axis=1)
                if not keep.any():
                    raise ValueError('no complete rows remain after dropping missing values')
                result = _drop_rows(root / relpath, values, keep)
                ticks = None if times is None else times[keep]
                file_rule, valid = {'kind': 'none'}, np.ones(result.shape, dtype=bool)
            else:
                if method == 'constant':
                    options['fill_value'] = _diagnostic_constant(entry, values, mask)
                if method in ('linear', 'forward_fill', 'backward_fill') and _crosses_gap(mask, row['time_gap_boundaries'], method):
                    raise ValueError('imputation would cross an observation time gap')
                result, provenance = _fast_impute(
                    values, mask, canonical_rule, method, options['integer_rounding'], before_sha,
                    fill_value=options.get('fill_value'),
                )
                row.update(impute=options, **provenance)
                ticks, file_rule, valid = times, {'kind': 'none'}, np.ones(values.shape, dtype=bool)
        except ValueError as exc:
            yield dict(row, status='not_applicable', reason=str(exc), path=None)
            continue
        if method != 'drop_missing':
            save_array(root / relpath, result)
        if origin == 'synthetic' or method != 'raw_missing':
            ordered = entry['time_semantics'] != 'non_temporal'
            if result.nbytes > 1_000_000 and len(result) > 4096:
                row.update(sampled_value_stats(result, table=result.ndim == 2, ordered=ordered,
                                               row_budget=16 * 4096, rule=file_rule))
            else:
                row.update(value_stats(result, valid, table=result.ndim == 2, ordered=ordered))
        row.update(value_metadata(result, columns, valid.reshape(result.shape)))
        observed = mask.size - sum(missing_counts)
        row.update(original_slot_count=mask.size, observed_value_count=observed,
                   observed_retention=(result.size / observed if method == 'drop_missing' else 1.0)
                   if observed else None)
        after_missing = int(result.size - np.count_nonzero(valid))
        row.update(path=relpath, missing_rule=file_rule, missing_count=after_missing,
                   missing_rate=float(after_missing / result.size) if result.size else 0.0,
                   retention_ratio=row['valid_row_count'] / n, size_tier=classify_size_tier(len(result)),
                   missing_policy=method, provenance_transform=entry['provenance_transform'] + f'; apply_{folder}')
        yield row
        if ticks is not None:
            tv_path = f'{origin}/{folder}/tv/{row["dataset_id"]}.npy'
            unit = entry.get('source_time_unit') or 'unix_ms'
            write_tv(root / tv_path, result, ticks, columns, time_unit=unit)
            yield dict(row, representation='tv', path=tv_path, layout='structured_tv', has_time_axis=True,
                       time_unit=unit, time_bytes=ticks.nbytes, v_bytes_verified=True,
                       provenance_transform=row['provenance_transform'] + f'; attach_{unit}; verify_v_bytes')
        del result, ticks, valid


def _mask(shape, rate, pattern, seed, sync):
    rows, width = shape
    # Keep both endpoints valid in the standard comparison.
    lower, upper = (1, rows - 1) if rows > 2 else (0, rows)
    count = max(1, min(rows - 1, upper - lower, round(rows * rate)))
    rng = np.random.default_rng(seed)
    mask = np.zeros(shape, dtype=bool)
    channels = slice(None) if sync == 'synchronous' else seed % width
    block = None
    if pattern == 'random_point':
        mask[rng.choice(upper - lower, count, replace=False) + lower, channels] = True
    elif pattern == 'multi_burst':
        max_blocks = min(8, count, upper - lower - count + 1)
        if max_blocks < 5:
            return None, None
        blocks = int(rng.integers(5, max_blocks + 1))
        cuts = sorted(rng.choice(count - 1, blocks - 1, replace=False) + 1)
        lengths = np.diff([0, *cuts, count])
        spare = upper - lower - count - (blocks - 1)
        gaps = rng.multinomial(spare, np.full(blocks + 1, 1 / (blocks + 1)))
        block = []
        start = lower + int(gaps[0])
        for length, gap in zip(lengths, gaps[1:]):
            length = int(length)
            mask[start:start + length, channels] = True
            block.append(dict(start=start, rows=length))
            start += length + int(gap) + 1
    else:
        start = int(rng.integers(lower, upper - count + 1))
        mask[start:start + count, channels] = True
        block = dict(start=start, rows=count)
    return mask, block


def publish(root, candidates, parents, timestamped):
    out = root / ROOTS['missing_suite']
    for item, values, times in _representative_real(candidates):
        values, times = _array(values), _array(times)
        missing = ~valid_mask_for_values(values, item['missing_rule'])
        yield from _variants(out, item, values, times, missing.reshape(len(values), -1), key=item['dataset_id'],
                             origin='real', rule=item['missing_rule'], metadata={},
                             constant=True)
    for parent in parents:
        values = np.load(root / ROOTS['v'] / parent['path'], mmap_mode='r', allow_pickle=False)
        times = None
        if parent['dataset_id'] in timestamped:
            times = np.load(root / ROOTS['tv'] / parent['path'], mmap_mode='r', allow_pickle=False, max_header_size=65536)['timestamp']
        n, width = len(values), len(parent['columns'])
        key = parent['dataset_id']
        truth = dict(truth_dataset_id=key, truth_window=[0, n], parent_relpath=parent['path'], parent_root=ROOTS['v'])
        yield dict(parent, dataset_id=f'{key}__control_0', parent_dataset_id=key, origin='synthetic',
                   view='synthetic', pool='missing_suite', method='control', variant='control', status='ok', path=None,
                   csv_path=None, csv_round_trip_verified=False,
                   input_rows=n, mask_path=None, mask_shape=None, target_missing_rate=0.0, actual_missing_rate=0.0,
                   missing_rate=0.0, parent_observation_id=parent.get('observation_group_id', key),
                   experiment_window_id=key, split_group=parent['split_group'], **truth)
        unavailable_raw = None
        try:
            if values.dtype.kind == 'f':
                sentinel, rule = np.nan, {'kind': 'nan'}
            else:
                sentinel = unused_integer(values)
                rule = {'kind': 'sentinel', 'value': sentinel}
        except ValueError as exc:
            unavailable_raw, rule = str(exc), {'kind': 'none'}
        seeds = (0,) if values.nbytes > LARGE_SYNTHETIC_BYTES else SEEDS
        modes = ('synchronous', 'single_channel') if width > 1 and values.nbytes <= ULTRALONG_SYNTHETIC_BYTES else ('synchronous',)
        for rate in RATES:
            for pattern in PATTERNS:
                for seed in seeds:
                    for mode in modes:
                        mask, block = _mask((n, width), rate, pattern, seed, mode)
                        if mask is None:
                            continue
                        raw = values
                        if unavailable_raw is None:
                            raw = values.copy()
                            raw.reshape(n, width)[mask] = sentinel
                        experiment = f'{key}__{round(rate * 100)}pct__{pattern}__{seed}'
                        if mode != 'synchronous':
                            experiment += '__single_channel'
                        metadata = dict(truth, target_missing_rate=rate, missing_pattern=pattern, seed=seed,
                                        block_spec=block, channel_sync=mode)
                        yield from _variants(out, parent, raw, times, mask, key=experiment, origin='synthetic',
                                             rule=rule, metadata=metadata, unavailable_raw=unavailable_raw,
                                             constant=seed == 0)
