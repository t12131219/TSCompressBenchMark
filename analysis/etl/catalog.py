"""Top-level physical publication catalog and summaries."""

import csv
import json
import shutil
from collections import defaultdict
from pathlib import Path

from .pool import ROOTS

COLUMNS = ('dataset_id parent_dataset_id observation_id split_group source_dataset entity_id domain subdomain downstream_task temporal_nature etl_version '
           'publish_root relpath artifact_role representation view_type variant layout size_tier format source_format '
           'source_dtype dtype numeric_origin byte_order columns shape storage_shape field_shape axis_order length '
           'n_elements has_timestamp source_has_timestamp time_semantics time_unit sampling_rate_hz value_bytes '
           'time_bytes file_size_bytes missing_origin missing_kind source_missing_rule file_missing_rule input_slots '
           'input_missing_count input_missing_rate missing_count missing_rate missing_count_by_column gap_count method '
           'mask_path truth_dataset_id target_missing_rate label_path raw_out_of_order_count raw_out_of_order_ratio '
           'license reproducibility_tier open_reproducible_core').split()


def _json(value):
    if value is None:
        return ''
    if isinstance(value, (bool, dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
    return value


def _licenses(root, raw_root):
    target = root / 'publication_records' / 'DATA_LICENSES_AND_REPRODUCIBILITY.csv'
    if raw_root is not None:
        source = Path(raw_root) / target.name
        if source.is_file() and source.resolve() != target.resolve():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
    if not target.is_file():
        return {}
    with target.open(encoding='utf-8-sig', newline='') as stream:
        rows = {}
        for record in csv.DictReader(stream):
            core = (record.get('open_reproducible_core') or '').strip().lower() in ('1', 'true', 'yes', 'y')
            rows[record['dataset_dir']] = dict(license=record.get('license', ''), open_reproducible_core=core,
                                               reproducibility_tier='open_reproducible_core' if core else 'auth_or_manual')
    return rows


def generate(root, *, raw_root=None):
    root = Path(root)
    licenses = _licenses(root, raw_root)
    rows = []
    seen_paths = set()
    for representation, publish_root in ROOTS.items():
        manifest_path = root / publish_root / 'canonical_manifest.json'
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        for item in manifest['datasets']:
            physical = []
            if item.get('path'):
                physical.append((item['path'], 'data'))
            if representation == 'v' and item.get('csv_path'):
                physical.append((item['csv_path'], 'csv_mirror'))
            mask_path = item.get('mask_path')
            if mask_path and representation == 'missing_suite':
                physical.append((mask_path, 'mask'))
            for relpath, role in physical:
                identity = (publish_root, relpath)
                if identity in seen_paths:
                    continue
                seen_paths.add(identity)
                path = root / publish_root / relpath
                if not path.is_file():
                    continue
                row = {name: '' for name in COLUMNS}
                row.update(item)
                row.update(licenses.get(item.get('source_dir'), {}))
                has_timestamp = role == 'data' and item.get('has_time_axis', False)
                row.update(publish_root=publish_root, relpath=relpath, artifact_role=role,
                           format='csv' if role == 'csv_mirror' else 'npy',
                           observation_id=item.get('observation_id', item.get('observation_group_id', item.get('parent_observation_id', ''))),
                           source_dataset=item.get('source_dir', ''), view_type=item.get('view', ''),
                           source_format=item.get('source_format', item.get('format', '')),
                           file_missing_rule=item.get('missing_rule', ''),
                           source_missing_rule=item.get('raw_missing_rule', item.get('source_missing_rule', '')),
                           missing_origin=item.get('origin', ''),
                           length=None if item.get('field_shape') else item.get('row_count'),
                           has_timestamp=has_timestamp, source_has_timestamp=item.get('source_has_timestamp', False),
                           time_bytes=item.get('time_bytes', 0) if has_timestamp else 0,
                           byte_order='not_applicable' if role != 'data' or item['dtype'] in ('int8', 'uint8') else 'little',
                           file_size_bytes=item[{'data': 'file_size_bytes', 'mask': 'mask_file_size_bytes',
                                                 'csv_mirror': 'csv_file_size_bytes'}[role]])
                if role == 'mask':
                    shape = item['mask_shape']
                    row.update(dataset_id=item['experiment_window_id'], dtype='bool', shape=shape, storage_shape=shape,
                               layout='missing_mask', length=shape[0], n_elements=shape[0] * shape[1],
                               value_bytes=shape[0] * shape[1], time_unit=None, missing_count=None, missing_rate=None,
                               missing_count_by_column=None, method=None, file_missing_rule=None)
                elif role == 'csv_mirror':
                    row['storage_shape'] = None
                rows.append({column: _json(row.get(column)) for column in COLUMNS})
    rows.sort(key=lambda row: (row['publish_root'], row['relpath']))
    with (root / 'dataset_catalog.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    _summary(root / 'dataset_catalog.csv', root / 'DATASET_SUMMARY.md')
    return rows


def _summary(catalog_path, output_path):
    with Path(catalog_path).open(encoding='utf-8', newline='') as stream:
        rows = list(csv.DictReader(stream))
    with Path(output_path).open('w', encoding='utf-8') as stream:
        def line(text=''):
            print(text, file=stream)
        line('# Dataset summary')
        line('\n## Publish-root subtotals\n')
        line('| Publish root | Files | Datasets | Observations | Split groups |\n|---|---:|---:|---:|---:|')
        roots = ROOTS.values()
        for root in roots:
            group = [row for row in rows if row['publish_root'] == root]
            line(f"| {root} | {len(group)} | {len({r['dataset_id'] for r in group if r['dataset_id']})} | {len({r['observation_id'] for r in group if r['observation_id']})} | {len({r['split_group'] for r in group if r['split_group']})} |")
        pivots = (
            ('publish_root × representation × view_type', ('publish_root', 'representation', 'view_type')),
            ('domain × source_dataset × dtype × numeric_origin', ('domain', 'source_dataset', 'dtype', 'numeric_origin')),
            ('layout × logical_dimensions × size_tier × has_timestamp', ('layout', 'logical_dimensions', 'size_tier', 'has_timestamp')),
            ('missing_origin × missing_kind × method', ('missing_origin', 'missing_kind', 'method')),
            ('domain × subdomain × temporal_nature × downstream_task', ('domain', 'subdomain', 'temporal_nature', 'downstream_task')),
        )
        data_rows = [row for row in rows if row['artifact_role'] == 'data']
        for title, dimensions in pivots:
            line(f'\n## {title}\n')
            line('| ' + ' | '.join(dimensions) + ' | Files | Datasets | Observations | Split groups | Bytes |\n'
                 + '|' + '|'.join(['---'] * (len(dimensions) + 5)) + '|')
            groups = defaultdict(list)
            for row in data_rows:
                if 'logical_dimensions' in dimensions:
                    try:
                        shape = json.loads(row['shape']) if row['shape'] else []
                    except json.JSONDecodeError:
                        shape = []
                    values = dict(row, logical_dimensions=str(len(shape)))
                else:
                    values = row
                groups[tuple(values.get(key, '') or '(empty)' for key in dimensions)].append(row)
            for keys, group in sorted(groups.items()):
                unique = lambda key: len({item[key] for item in group if item.get(key)})
                line('| ' + ' | '.join(keys) + f' | {len(group)} | {unique("dataset_id")} | {unique("observation_id")} | {unique("split_group")} | {sum(int(item["file_size_bytes"] or 0) for item in group)} |')
