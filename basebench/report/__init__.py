from __future__ import annotations

import csv
import json
from pathlib import Path


TABLE_METRICS = (
    'table_run_wall_ns', 'table_run_bytes_per_second', 'table_group_execution_wall_ns',
    'table_recovery_wall_ns', 'table_recovery_bytes_per_second',
    'table_child_encode_median_ns_sum', 'table_child_decode_median_ns_sum',
    'table_framework_forward_ns_sum', 'table_framework_validation_reverse_ns_sum',
    'table_framework_recovery_reverse_ns_sum',
)


COLUMNS = ("case", "status", "selection", "version", "codec", "dtype", "rows", "columns", "native_threads", "backend",
           "time_delivery", "time_mode", "time_mode_origin", "input_bytes", "payload_bytes", "complete_delivery_bytes", "compression_ratio_complete_delivery",
           "encode_ns_median", "decode_ns_median", "encode_bytes_per_second", "decode_bytes_per_second",
           "window_to_first_frame_ns", "encode_window_ns_median", "decode_frame_ns_median",
           "frame_delivery_ns", "window_to_validated_delivery_ns",
           *TABLE_METRICS,
           "external_workers", "external_workers_observed", "layout_backends", "layout_vector_bytes",
           "recovery_exact", "max_abs_error", "reason")


LABEL_COLUMNS = ("family_group", "family_subgroup", "type_group", "type_subgroup", "domain",
                 "mechanism", "input_dtype", "processing_input", "first_output", "metric", "control")


def label_row(tags):
    family, kind, processing = (tags.get(key, {}) for key in ("family", "type", "processing"))
    return {"family_group": family.get("group"), "family_subgroup": family.get("subgroup"),
            "type_group": kind.get("group"), "type_subgroup": kind.get("subgroup"), "domain": tags.get("domain"),
            "processing_input": processing.get("input"), "first_output": processing.get("first_output"),
            "input_dtype": ";".join(tags.get("input", {}).get("dtype", ())),
            **{key: ";".join(tags.get(key, ())) for key in ("mechanism", "metric", "control")}}


STAGE_FIELDS = ("name", "scope", "direction", "measurement", "calls", "wall_ns", "cpu_ns",
                "input_bytes", "output_bytes", "copied_bytes", "allocated_bytes", "temporary_peak_bytes",
                "in_place", "native_threads", "backend", "source_format", "output_layout", "reused_by", "includes", "filled_value_bytes",
                "column_group", "row_start", "vector_bytes", "scalar_bytes")
STAGE_COLUMNS = ("case", "status", "selection", "version", "codec", *STAGE_FIELDS, "reason")


def stage_rows(case, result, *, samples=False):
    identity = {key: result.get(key) for key in ("status", "selection", "version", "codec", "reason")}
    identity["case"] = case
    stages = result.get("performance", {}).get("stages", ())
    if not stages:
        yield identity
    for stage in stages:
        row = {key: stage.get(key) for key in STAGE_FIELDS}
        row["column_group"] = ";".join(map(str, stage.get("column_group", ())))
        row["includes"] = ";".join(stage.get("includes", ()))
        if not samples:
            yield {**identity, **row}
            continue
        observations = stage.get("samples")
        if not observations:
            yield {**identity, **row}
            continue
        tags = {key: row[key] for key in ("name", "scope", "direction", "in_place", "native_threads", "backend",
                                         "source_format", "output_layout", "reused_by", "includes", "column_group", "row_start")}
        tags["backend_lanes"] = stage.get("backend_lanes")
        for sample in observations:
            fields = {key: sample[key] for key in (*STAGE_FIELDS, "repetition", "backend_lanes") if key in sample}
            yield {**identity, **tags, "measurement": "sample", **fields}


METRICS = {
    **{field: (field, 1) for field in TABLE_METRICS},
    'cr': ('compression_ratio_complete_delivery', 1),
    'encode_ms': ('encode_ns_median', 1_000_000), 'decode_ms': ('decode_ns_median', 1_000_000),
    'encode_mb_s': ('encode_bytes_per_second', 1_000_000), 'decode_mb_s': ('decode_bytes_per_second', 1_000_000),
    'payload_bytes': ('payload_bytes', 1), 'delivery_bytes': ('complete_delivery_bytes', 1),
    'max_abs': ('max_abs_error', 1), 'rmse': ('rmse', 1), 'mae': ('mae', 1), 'acf_mae': ('acf_mae', 1),
    'stage_layout_ms': ('stage_layout_ns', 1_000_000),
    'stage_layout_encode_ms': ('stage_layout_encode_ns', 1_000_000),
    'stage_layout_decode_ms': ('stage_layout_decode_ns', 1_000_000),
}
COMPARE = ('case', 'selection', 'algorithm', 'config', 'dataset', 'dtype', 'status',
           'time_delivery', 'quality_type', 'recovery_target', 'reason')
GROUP_FIELDS = set(COMPARE) | set(LABEL_COLUMNS) | {'delivery', 'quality', 'recovery_exact'}
LAYOUT_STAGES = {'column_major_layout', 'pair_lane_layout', 'restore_row_major_layout', 'restore_pair_lane_layout',
                 'native_sample_layout_encode', 'native_sample_layout_decode'}


def _stage_sum(stages, direction, matches):
    selected = [stage for stage in stages if stage.get('direction') == direction
                and stage.get('wall_ns') is not None and matches(stage)]
    included = {(name, tuple(stage.get('column_group', ())), stage.get('row_start'))
                for stage in selected for name in stage.get('includes', ())}
    times = [stage['wall_ns'] for stage in selected
             if (stage['name'], tuple(stage.get('column_group', ())), stage.get('row_start')) not in included]
    return sum(times) if times else None


def _table_metrics(result, recovery):
    performance = result.get('performance', {})
    groups = result.get('column_groups', ())
    metrics = {field: performance.get(field) for field in TABLE_METRICS[:3]}
    metrics.update({field: recovery.get(field) for field in TABLE_METRICS[3:5]})
    if groups:
        for direction in ('encode', 'decode'):
            times = [group.get(f'{direction}_ns_median') for group in groups]
            metrics[f'table_child_{direction}_median_ns_sum'] = sum(times) if None not in times else None
        def framework(stage):
            return stage.get('scope') in {'framework_layout', 'framework_framing'}
        stages = performance.get('stages', ())
        metrics.update(table_framework_forward_ns_sum=_stage_sum(stages, 'forward', framework),
                       table_framework_validation_reverse_ns_sum=_stage_sum(stages, 'reverse', framework),
                       table_framework_recovery_reverse_ns_sum=_stage_sum(recovery.get('stages', ()), 'reverse', framework))
    return metrics


def _recovery_performance(case, read, run):
    path = run / Path(case.get('record', 'records.json')).parent / 'recovery.json'
    return read(path).get('performance', {}) if path.is_file() else {}


def _base_row(case, result, recovery):
    performance = result.get('performance', {})
    row = {key: result.get(key, performance.get(key)) for key in COLUMNS}
    row.update(_table_metrics(result, recovery))
    shape = result.get('shape', (None, None))
    execution = result.get('execution', {})
    for field in ('external_workers', 'external_workers_observed', 'layout_vector_bytes'):
        row[field] = execution.get(field)
    row['layout_backends'] = ';'.join(execution.get('layout_backends', ()))
    return dict(row, case=case['name'], rows=shape[0], columns=shape[1],
                native_threads=execution.get('native_threads'), backend=execution.get('backend'))


def _comparison(case, result, read, run):
    recovery = _recovery_performance(case, read, run)
    row = _base_row(case, result, recovery)
    row.update(label_row(case.get('tags', {})))
    provenance = result.get('provenance', {})
    files = provenance.get('files', ())
    basis = provenance.get('dtype_basis')
    dataset = basis.get('dataset') if isinstance(basis, dict) else None
    if dataset is None and files:
        dataset = Path(files[0]['path']).name
    saved_config = run / 'configs' / f"{case['name']}.json"
    row.update(algorithm=case.get('algorithm') or result.get('codec'),
               config=case.get('config') or (str(saved_config) if saved_config.is_file() else None),
               dataset=case.get('dataset', dataset))
    dtypes = row['dtype'] or case.get('tags', {}).get('input', {}).get('dtype')
    row['dtype'] = ';'.join(dtypes) if isinstance(dtypes, list) else dtypes
    if row['time_delivery'] is None:
        row['time_delivery'] = case.get('delivery', {}).get('time_fields')
    quality_type = row['type_subgroup'] or row['type_group']
    if not quality_type and result.get('recovery_exact') is not None:
        quality_type = 'exact' if result['recovery_exact'] else 'observed-error'
    target = {k: v for k, v in case.get('recovery', {}).items() if k != 'operation'}
    bound = case.get('tags', {}).get('error_bound', {})
    if 'maximum' in bound:
        target['max_abs_bound'] = bound['maximum']
    row.update(delivery=row['time_delivery'], quality=quality_type, quality_type=quality_type,
               recovery_target=', '.join(f'{k}={v}' for k, v in sorted(target.items())) or None)
    if result.get('status') != 'passed':
        return row
    fields = {**result.get('serf_quality', {}), **result.get('quality', {}), **result}
    if quality_type == 'byte-exact' or provenance.get('format') == 'bytes':
        fields['max_abs_error'] = None
    stages = result.get('performance', {}).get('stages', ())
    recovery_stages = recovery.get('stages', ())
    def layout(stages, direction):
        return _stage_sum(stages, direction, lambda stage:
                          stage.get('scope') == 'framework_layout' or stage.get('name') in LAYOUT_STAGES)

    encode = layout(stages, 'forward')
    decode = layout(recovery_stages, 'reverse')
    if decode is None:
        decode = layout(stages, 'reverse')
    fields.update(stage_layout_encode_ns=encode, stage_layout_decode_ns=decode,
                  stage_layout_ns=sum(v for v in (encode, decode) if v is not None) if encode is not None or decode is not None else None)
    for name, (field, scale) in METRICS.items():
        value = row.get(field) if field in TABLE_METRICS else fields.get(field)
        row[name] = value / scale if value is not None and scale != 1 else value
    return row


def _fields(value, valid, option):
    fields = [field.strip() for field in value.split(',')]
    for field in fields:
        if field not in valid:
            raise ValueError(f'unknown {option} field: {field!r}')
    return list(dict.fromkeys(fields))


def _markdown(handle, columns, groups, group_fields):
    def cell(value):
        if value is None:
            return ''
        return str(value).replace('\\', '\\\\').replace('|', r'\|').replace('\r', '').replace('\n', '<br>')

    for key, rows in groups.items():
        if len(groups) > 1:
            handle.write('### ' + ', '.join(f'{field}: {cell(value)}' for field, value in zip(group_fields, key)) + '\n\n')
        handle.write('| ' + ' | '.join(columns) + ' |\n')
        handle.write('| ' + ' | '.join('---' for _ in columns) + ' |\n')
        for row in rows:
            handle.write('| ' + ' | '.join(cell(row.get(field)) for field in columns) + ' |\n')
        handle.write('\n')


def write(run: Path, output: Path, *, stages=False, samples=False, time_delivery=None,
          metrics=None, sort_by=None, group_by=None, format='csv'):
    def read(path):
        return json.loads(path.read_text(encoding='utf-8'))

    enhanced = metrics is not None or sort_by is not None or group_by is not None or format != 'csv'
    if enhanced and (stages or samples):
        raise ValueError('comparison options cannot be combined with --stages or --stage-samples')
    selected = _fields(metrics, METRICS, 'metric') if metrics is not None else []
    if 'stage_layout_ms' in selected:
        selected = list(dict.fromkeys([*selected, 'stage_layout_encode_ms', 'stage_layout_decode_ms']))
    grouping = _fields(group_by, GROUP_FIELDS, 'group-by') if group_by is not None else []
    if format not in ('csv', 'md'):
        raise ValueError(f'unknown report format: {format!r}')
    if sort_by is not None:
        field, sep, order = sort_by.partition(':')
        if field not in set(COLUMNS) | GROUP_FIELDS | METRICS.keys():
            raise ValueError(f'unknown sort-by field: {field!r}')
        if sep and order not in ('asc', 'desc'):
            raise ValueError('sort order must be asc or desc')
    record = read(run / 'records.json')
    cases = record.get('cases', [{'name': run.name, 'record': 'records.json'}])
    show_labels = not (stages or samples) and any('tags' in case for case in cases)
    columns = (*STAGE_COLUMNS[:-1], 'repetition', 'backend_lanes', 'reason') if samples else STAGE_COLUMNS if stages else COLUMNS
    if show_labels:
        columns = (*columns, *LABEL_COLUMNS)
    if not enhanced:
        count = 0
        with output.open('x', encoding='utf-8', newline='') as handle:
            writer = csv.DictWriter(handle, fieldnames=columns)
            writer.writeheader()
            for case in cases:
                result = read(run / case['record']) if 'record' in case else case
                if time_delivery is not None and result.get('time_delivery') != time_delivery:
                    continue
                if stages or samples:
                    rows = stage_rows(case['name'], result, samples=samples)
                else:
                    row = _base_row(case, result, _recovery_performance(case, read, run))
                    if show_labels:
                        row.update(label_row(case.get('tags', {})))
                    rows = (row,)
                for row in rows:
                    writer.writerow(row)
                    count += 1
        return {'status': record['status'], 'rows': count, 'report': str(output.resolve())}
    columns = tuple(dict.fromkeys((*COMPARE, *(selected if metrics is not None else columns), *grouping)))
    grouping = list(dict.fromkeys([*grouping, 'time_delivery', 'quality_type', 'recovery_target']))
    groups = {}
    for case in cases:
        result = read(run / case['record']) if 'record' in case else case
        row = _comparison(case, result, read, run)
        if time_delivery is not None and row['time_delivery'] != time_delivery:
            continue
        key = tuple(row.get(field) for field in grouping)
        groups.setdefault(key, []).append(row)
    if sort_by is not None:
        for rows in groups.values():
            with_value = [row for row in rows if row.get(field) is not None]
            with_value.sort(key=lambda row: (isinstance(row[field], str), row[field]), reverse=order == 'desc')
            rows[:] = with_value + [row for row in rows if row.get(field) is None]
    with output.open('x', encoding='utf-8', newline='') as handle:
        if format == 'md':
            _markdown(handle, columns, groups or {(): []}, grouping)
        else:
            writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore')
            writer.writeheader()
            for rows in groups.values():
                writer.writerows(rows)
    return {'status': record['status'], 'rows': sum(map(len, groups.values())), 'report': str(output.resolve())}
