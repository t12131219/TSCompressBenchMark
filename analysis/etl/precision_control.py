"""Deterministic contract-aware derived precision controls for representative native arrays."""

import argparse
from collections import defaultdict, deque
from hashlib import file_digest
import json
from pathlib import Path
import re
import shutil

import numpy as np

from . import catalog, taxonomy

WIDEN_LADDER = {
    'int8': ('<i2', '<i4', '<i8'),
    'int16': ('<i4', '<i8'),
    'int32': ('<i8',),
    'uint8': ('<u2', '<u4', '<u8'),
    'uint16': ('<u4', '<u8'),
    'uint32': ('<u8',),
}
SIGNED_NARROW = ('int8', 'int16', 'int32')
UNSIGNED_NARROW = ('uint8', 'uint16', 'uint32')
MID_WIDEN_LADDER = {
    'int8': ('<i2', '<i4'),
    'int16': ('<i4',),
    'uint8': ('<u2', '<u4'),
    'uint16': ('<u4',),
}


def _round_robin_eligible(entries, predicate, *, bucket_key, limit=None):
    buckets = defaultdict(list)
    seen = set()
    for item in sorted(entries, key=lambda value: (
        value.get('domain', ''),
        value.get('source_dir', ''),
        value.get('size_tier', '') == 'S0_tiny',
        value['dataset_id'],
    )):
        if item.get('pool') != 'main' or item.get('view') != 'natural_continuous' or item.get('representation') != 'v':
            continue
        if item.get('layout') == '3d_temporal_tensor' or item['dataset_id'] in seen:
            continue
        if not predicate(item):
            continue
        seen.add(item['dataset_id'])
        buckets[bucket_key(item)].append(item)
    queues = [deque(buckets[k]) for k in sorted(buckets)]
    ordered = []
    while queues and (limit is None or len(ordered) < limit):
        next_queues = []
        for q in queues:
            ordered.append(q.popleft())
            if limit is not None and len(ordered) >= limit:
                break
            if q:
                next_queues.append(q)
        queues = next_queues
    return ordered


def _cast(root, item, mode, target, *, gate=False, quota_bucket=None):
    source = np.load(root / 'datasets_final' / item['path'], mmap_mode='r', allow_pickle=False)
    src_dtype = np.dtype(item['dtype'])
    target_dtype = np.dtype(target)
    suffix = f'{mode}_{target_dtype.name}' if mode == 'int_widened' else mode
    relpath = f'precision_control/{mode}/{item["dataset_id"]}__{suffix}.npy'
    destination = root / 'datasets_final' / relpath
    destination.parent.mkdir(parents=True, exist_ok=True)
    changed = overflow = underflow = 0
    max_abs = max_rel = 0.0
    if source.size <= 1_000_000:
        chunk = np.asarray(source)
        with np.errstate(over='ignore', under='ignore', invalid='ignore'):
            converted = chunk.astype(target_dtype)
        if mode != 'int_widened':
            restored = converted.astype(np.float64)
            original = chunk.astype(np.float64)
            finite = np.isfinite(original)
            delta = np.abs(restored - original)
            changed = int(np.count_nonzero(restored != original))
            overflow = int(np.count_nonzero(finite & ~np.isfinite(restored)))
            underflow = int(np.count_nonzero(finite & (original != 0) & (restored == 0)))
            if np.any(finite):
                max_abs = float(np.max(delta[finite]))
                nonzero = finite & (original != 0)
                if np.any(nonzero):
                    max_rel = float(np.max(delta[nonzero] / np.abs(original[nonzero])))
            if overflow or not (np.isfinite(max_abs) and np.isfinite(max_rel)):
                return None
            if gate and ((underflow / max(1, chunk.size)) >= .05 or max_rel >= .05):
                return None
        np.save(destination, converted, allow_pickle=False)
    else:
        output = np.lib.format.open_memmap(destination, mode='w+', dtype=target_dtype, shape=source.shape)
        flat_in, flat_out = source.reshape(-1), output.reshape(-1)
        for start in range(0, flat_in.size, 1_000_000):
            stop = min(start + 1_000_000, flat_in.size)
            chunk = np.asarray(flat_in[start:stop])
            with np.errstate(over='ignore', under='ignore', invalid='ignore'):
                converted = chunk.astype(target_dtype)
            if mode != 'int_widened':
                restored = converted.astype(np.float64)
                original = chunk.astype(np.float64)
                finite = np.isfinite(original)
                delta = np.abs(restored - original)
                changed += int(np.count_nonzero(restored != original))
                overflow += int(np.count_nonzero(finite & ~np.isfinite(restored)))
                underflow += int(np.count_nonzero(finite & (original != 0) & (restored == 0)))
                if np.any(finite):
                    max_abs = max(max_abs, float(np.max(delta[finite])))
                    nonzero = finite & (original != 0)
                    if np.any(nonzero):
                        max_rel = max(max_rel, float(np.max(delta[nonzero] / np.abs(original[nonzero]))))
            flat_out[start:stop] = converted
        output.flush()
        del output
        if mode != 'int_widened' and (overflow or not (np.isfinite(max_abs) and np.isfinite(max_rel))
                                      or (gate and ((underflow / max(1, flat_in.size)) >= .05 or max_rel >= .05))):
            destination.unlink()
            return None
    entry = dict(item)
    entry.update(dataset_id=f'{item["dataset_id"]}__{suffix}', path=relpath, dtype=target_dtype.name,
                 source_dtype=item['dtype'], parent_dataset_id=item['dataset_id'],
                 numeric_origin=('derived_cast_f32' if mode == 'float32' else 'derived_cast_f16' if mode == 'float16' else f'widened_from_{item["dtype"]}'),
                 view='precision_control',
                 pool='precision_control', variant=mode, representation='v',
                 precision_quota_bucket=quota_bucket or mode,
                 split_group=item.get('split_group', f'{item["source_dir"]}/{item["entity_id"]}'),
                 cast_changed_count=changed, cast_max_abs_err=max_abs, cast_max_rel_err=max_rel,
                 cast_overflow_count=overflow, underflow_to_zero_count=underflow,
                 effective_bitwidth=src_dtype.itemsize * 8 if mode == 'int_widened' else target_dtype.itemsize * 8,
                 bits_per_value=target_dtype.itemsize * 8,
                 value_bytes=target_dtype.itemsize * source.size, file_size_bytes=destination.stat().st_size)
    if 'shape' in entry:
        entry['storage_shape'] = entry['shape']
    taxonomy.apply_taxonomy(entry)
    return entry


def _stratum(item):
    return tuple(item.get(key, '') for key in ('domain', 'size_tier', 'source_dir', 'dtype'))


def _dtype_stratum(item):
    return tuple(item.get(key, '') for key in ('domain', 'dtype', 'source_dir', 'size_tier'))


def _is_1d(item):
    layout = item.get('layout')
    if layout is not None:
        return layout == '1d_values'
    cols = item.get('columns')
    return isinstance(cols, (list, tuple)) and len(cols) == 1


def _is_2col(item):
    cols = item.get('columns')
    return item.get('layout') == '2d_values' and isinstance(cols, (list, tuple)) and len(cols) == 2


def publish(root, entries, *, f32_limit=400, f32_2col_limit=250, f16_limit=200,
            int64_limit=250, uint64_limit=250, int_mid_limit=150, int_limit=None):
    output = []

    # 1a. Dedicated 2-column float32 bucket for #88 ACTSD and #79 ACD pairs.
    f64_2col = _round_robin_eligible(
        entries,
        lambda item: item['dtype'] == 'float64' and _is_2col(item),
        bucket_key=lambda item: (item.get('domain', ''), item.get('source_dir', ''), item.get('size_tier', '')),
        limit=None,
    )
    seen_f32 = set()
    accepted_f32_2col = 0
    for item in f64_2col:
        if f32_2col_limit is not None and accepted_f32_2col >= f32_2col_limit:
            break
        result = _cast(root, item, 'float32', '<f4', quota_bucket='float32_2col')
        if result:
            output.append(result)
            seen_f32.add(item['dataset_id'])
            accepted_f32_2col += 1

    # 1b. General float32 bucket across all domains, size tiers, and layouts.
    f64_candidates = _round_robin_eligible(
        entries,
        lambda item: item['dtype'] == 'float64',
        bucket_key=_stratum,
        limit=None,
    )
    accepted_f32 = 0
    for item in f64_candidates:
        if f32_limit is not None and accepted_f32 >= f32_limit:
            break
        if item['dataset_id'] in seen_f32:
            continue
        result = _cast(root, item, 'float32', '<f4', quota_bucket='float32_general')
        if result:
            output.append(result)
            seen_f32.add(item['dataset_id'])
            accepted_f32 += 1

    # 2. Quality-gated float16 bucket for #11 pcodec.
    accepted_f16 = 0
    for item in f64_candidates:
        if f16_limit is not None and accepted_f16 >= f16_limit:
            break
        result = _cast(root, item, 'float16', '<f2', gate=True, quota_bucket='float16_gated')
        if result:
            output.append(result)
            accepted_f16 += 1

    # 3. Integer lossless widening buckets.
    if int_limit is not None:
        narrow_ints = _round_robin_eligible(
            entries,
            lambda item: item['dtype'] in WIDEN_LADDER,
            bucket_key=_stratum,
            limit=None,
        )
        widened_count = 0
        for rank in range(max(map(len, WIDEN_LADDER.values()))):
            for item in narrow_ints:
                ladder = WIDEN_LADDER[item['dtype']]
                if rank >= len(ladder):
                    continue
                if widened_count >= int_limit:
                    return output
                result = _cast(root, item, 'int_widened', ladder[rank], quota_bucket='int_widened')
                if result:
                    output.append(result)
                    widened_count += 1
        return output

    seen_widened = set()

    # 3a. Intermediate widening ladder (int8->i16/i32, int16->i32, uint8->u16/u32, uint16->u32) + 2D widening.
    mid_candidates = _round_robin_eligible(
        entries,
        lambda item: item['dtype'] in MID_WIDEN_LADDER or (item['dtype'] in WIDEN_LADDER and item.get('layout') == '2d_values'),
        bucket_key=_dtype_stratum,
        limit=None,
    )
    accepted_mid = 0
    for rank in range(max(map(len, WIDEN_LADDER.values()))):
        for item in mid_candidates:
            ladder = MID_WIDEN_LADDER.get(item['dtype'], WIDEN_LADDER[item['dtype']])
            if rank >= len(ladder):
                continue
            target = ladder[rank]
            if (item['dataset_id'], target) in seen_widened:
                continue
            if int_mid_limit is not None and accepted_mid >= int_mid_limit:
                break
            result = _cast(root, item, 'int_widened', target, quota_bucket='int_widened_mid')
            if result:
                output.append(result)
                seen_widened.add((item['dataset_id'], target))
                accepted_mid += 1
        if int_mid_limit is not None and accepted_mid >= int_mid_limit:
            break

    # 3b. Dedicated 1D signed -> int64 bucket for #14 NeaTS, #15 LeaTS, #79 ACD.
    signed_1d = _round_robin_eligible(
        entries,
        lambda item: item['dtype'] in SIGNED_NARROW and _is_1d(item),
        bucket_key=_dtype_stratum,
        limit=None,
    )
    accepted_i64 = 0
    for item in signed_1d:
        if int64_limit is not None and accepted_i64 >= int64_limit:
            break
        if (item['dataset_id'], '<i8') in seen_widened:
            continue
        result = _cast(root, item, 'int_widened', '<i8', quota_bucket='int_widened_to_int64')
        if result:
            output.append(result)
            seen_widened.add((item['dataset_id'], '<i8'))
            accepted_i64 += 1

    # 3c. Dedicated 1D unsigned -> uint64 bucket for #85 Titchy.
    unsigned_1d = _round_robin_eligible(
        entries,
        lambda item: item['dtype'] in UNSIGNED_NARROW and _is_1d(item),
        bucket_key=_dtype_stratum,
        limit=None,
    )
    accepted_u64 = 0
    for item in unsigned_1d:
        if uint64_limit is not None and accepted_u64 >= uint64_limit:
            break
        if (item['dataset_id'], '<u8') in seen_widened:
            continue
        result = _cast(root, item, 'int_widened', '<u8', quota_bucket='int_widened_to_uint64')
        if result:
            output.append(result)
            seen_widened.add((item['dataset_id'], '<u8'))
            accepted_u64 += 1
    return output


def _trace_record(root_folder, item):
    path = item['path']
    with (root_folder / path).open('rb') as stream:
        sha = file_digest(stream, 'sha256').hexdigest()
    record = dict(
        raw_merged_paths=item['source_files'],
        dataset_id=item['dataset_id'],
        representation='v',
        variant=item.get('variant', item['view']),
        output_root=root_folder.name,
        output_relpath=path,
        output_path=path,
        sha256=sha,
        steps=item['provenance_transform'].split('; '),
        inputs=dict(
            raw_merged_paths=item['source_files'],
            entity_id=item['entity_id'],
            columns=item['columns'],
            source_members=item.get('source_members', item.get('source_member')),
        ),
        outputs=dict(dtype=item['dtype'], shape=item['shape'], length=item['row_count']),
    )
    for key in ('parent_dataset_id', 'parent_relpath', 'split_group', 'observation_id',
                'row_count', 'dtype', 'shape', 'source_dtype', 'precision_quota_bucket'):
        if key in item:
            record[key] = item[key]
    return record


def refresh_published(root, *, raw_root=None, **publish_kwargs):
    """Hot-refresh precision_control/, v manifest, transformation trace, audit, and catalog in place."""
    root = Path(root).resolve()
    v_dir = root / 'datasets_final'
    manifest_path = v_dir / 'canonical_manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    keep = [e for e in manifest['datasets'] if e.get('pool') != 'precision_control']
    clean = [e for e in keep if e.get('pool') == 'main']

    pc_dir = v_dir / 'precision_control'
    if pc_dir.exists():
        shutil.rmtree(pc_dir)
    new_pc = publish(root, clean, **publish_kwargs)
    for e in new_pc:
        e['file_size_bytes'] = (v_dir / e['path']).stat().st_size
        e['storage_shape'] = e['shape']

    manifest['datasets'] = sorted([*keep, *new_pc], key=lambda e: (e['dataset_id'], e['representation']))
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2) + '\n',
        encoding='utf-8',
    )

    records_dir = root / 'publication_records'
    trace_path = records_dir / 'transformation_trace.jsonl'
    if trace_path.is_file():
        tmp_trace = records_dir / '.transformation_trace.jsonl.tmp'
        with trace_path.open('r', encoding='utf-8') as src, tmp_trace.open('w', encoding='utf-8') as dst:
            for line in src:
                if '"precision_control/' in line:
                    try:
                        rec = json.loads(line)
                        if rec.get('output_relpath', '').startswith('precision_control/'):
                            continue
                    except json.JSONDecodeError:
                        pass
                dst.write(line)
            for item in sorted(new_pc, key=lambda e: e['dataset_id']):
                dst.write(json.dumps(_trace_record(v_dir, item), ensure_ascii=False, allow_nan=False) + '\n')
        tmp_trace.replace(trace_path)

    audit_path = records_dir / 'COVERAGE_AUDIT.md'
    if audit_path.is_file():
        text = audit_path.read_text(encoding='utf-8')
        v_count = len(manifest['datasets'])
        v_phys = sum(bool(e.get('path')) for e in manifest['datasets'])
        updated = re.sub(r'^\| v \| \d+ \| \d+ \|$', f'| v | {v_count} | {v_phys} |', text, count=1, flags=re.M)
        audit_path.write_text(updated, encoding='utf-8')

    catalog.generate(root, raw_root=raw_root)
    return new_pc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--raw-root', type=Path)
    args = parser.parse_args(argv)
    created = refresh_published(args.output_root, raw_root=args.raw_root)
    counts = defaultdict(int)
    for item in created:
        counts[item.get('precision_quota_bucket', item['variant'])] += 1
    print(f'Refreshed {len(created)} precision_control arrays: ' +
          ', '.join(f'{k}={v}' for k, v in sorted(counts.items())))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
