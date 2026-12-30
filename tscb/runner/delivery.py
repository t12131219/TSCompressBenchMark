from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
import ctypes as C
from dataclasses import dataclass, replace
import json
import multiprocessing
import os
import time

from . import parallel
from .native import bind, library, measure
from ..inputs.assessment import SourceInputReject
from ..inputs.typed_input import WIDTH, missing_mask
from ..metrics.stages import adapter_stage, input_preparation_stages

FORMAT = 'tscb-table-v1'


class Layout:
    def __init__(self, root, requested):
        if requested not in ('auto', 'scalar', 'avx2'):
            raise ValueError('execution.layout_simd must be auto, scalar or avx2')
        lib = library(root, 'layout', 'libtscb_layout.so')
        supported = bind(lib, 'bb_layout_avx2', [], C.c_int)()
        if requested == 'avx2' and not supported:
            raise ValueError('framework AVX2 layout is unavailable on this CPU')
        self.requested = requested
        self.simd = int(requested != 'scalar' and supported)
        ptr, size = C.c_void_p, C.c_size_t
        self.copy = bind(lib, 'bb_layout_copy', [ptr, ptr, size, C.c_int], size)
        self.column = bind(lib, 'bb_layout_column', [ptr, ptr, size, size, size, C.c_int], size)
        self.insert = bind(lib, 'bb_layout_insert', [ptr, ptr, size, size, size], None)
        self.pair = bind(lib, 'bb_layout_pair', [ptr, ptr, ptr, size, size, size, C.c_int], size)

    @staticmethod
    def stage(name, direction, observation, count, vector, input_bytes=None):
        stage = adapter_stage(name, direction,
                              [(observation.wall_ns, observation.cpu_ns,
                                count if input_bytes is None else input_bytes, count, count)],
                              copied_bytes=count, in_place=False)
        Layout.annotate(stage, [vector])
        return stage

    @staticmethod
    def annotate(stage, vectors):
        stage.update(scope='framework_layout', in_place=False)
        for sample, vector in zip(stage['samples'], vectors, strict=True):
            sample.update(vector_bytes=vector, scalar_bytes=sample['output_bytes'] - vector,
                          backend='avx2' if vector else 'scalar')
        stage.update({key: stage['samples'][-1][key] for key in ('vector_bytes', 'scalar_bytes', 'backend')})

    def split(self, raw, rows, widths, *, direction='forward'):
        if len(widths) == 1:
            return (raw,), None
        stride = sum(widths)
        def split_columns():
            address = C.cast(C.c_char_p(raw), C.c_void_p).value
            parts, offset, vectors = [], 0, 0
            for width in widths:
                part = C.create_string_buffer(rows * width)
                vectors += self.column(address + offset, part, rows, stride, width, self.simd)
                parts.append(part.raw)
                offset += width
            return tuple(parts), vectors
        (columns, vectors), timing = measure(split_columns)
        return columns, self.stage('table_split_columns', direction, timing, len(raw), vectors)

    def pack(self, blobs, *, direction='forward', name='table_pack_frames'):
        count = sum(map(len, blobs))
        def copy_buffers():
            target = C.create_string_buffer(count)
            offset = vector = 0
            for blob in blobs:
                vector += self.copy(blob, C.byref(target, offset), len(blob), self.simd)
                offset += len(blob)
            return target.raw, vector
        (result, vector), timing = measure(copy_buffers)
        return result, self.stage(name, direction, timing, count, vector)

    def join(self, columns, rows, widths, *, direction='reverse', name='table_interleave_columns'):
        if len(widths) == 1:
            return columns[0], None
        stride = sum(widths)
        def interleave():
            target = C.create_string_buffer(rows * stride)
            offset = vector = i = 0
            while i < len(widths):
                width = widths[i]
                dest = C.byref(target, offset)
                if i + 1 < len(widths) and widths[i + 1] == width:
                    vector += self.pair(columns[i], columns[i + 1], dest, rows, stride, width, self.simd)
                    offset += 2 * width
                    i += 2
                else:
                    self.insert(columns[i], dest, rows, stride, width)
                    offset += width
                    i += 1
            return target.raw, vector
        (result, vector), timing = measure(interleave)
        return result, self.stage(name, direction, timing, len(result), vector)


def workers_for(count, native_threads, requested, budget):
    if type(requested) is not int or requested < 1:
        raise ValueError('external_workers must be a positive integer')
    if native_threads > budget:
        raise ValueError(f'codec requires {native_threads} native threads with CPU budget {budget}')
    return min(count, requested, budget // native_threads)


@dataclass
class Plan:
    document: dict
    prepared: object
    groups: list
    stages: list
    layout: Layout
    workers: int
    budget: int
    native_threads: int
    shared_axis: bytes | None
    independent_rows: int | None

    def info(self, load_ns):
        p = self.prepared
        first = self.groups[0][3]
        return {**first, 'shape': p.shape, 'columns': p.columns,
                'dtype': p.dtypes[0] if len(set(p.dtypes)) == 1 else p.dtypes, 'column_dtypes': p.dtypes,
                'load_ns': load_ns, 'provenance': p.provenance,
                'time_mode': 'tv' if p.time_axis is not None else 'only-v',
                'time_delivery': 'T+ST+V' if p.start_axis is not None else 'T+V' if p.time_axis is not None else 'V',
                'time_mode_requested': self.document.get('delivery', {}).get('time_mode', 'auto'),
                'time_mode_origin': 'framework-axis' if self.shared_axis is not None else first['time_mode_origin'],
                'time_axis': p.time_axis is not None, 'time_axis_bytes': len(p.time_axis or b''),
                'value_bytes': sum(map(len, p.value_buffers)),
                'input_bytes': sum(map(len, p.value_buffers)) + len(p.time_axis or b'') + len(p.start_axis or b'') + len(p.coordinate_axis or b''),
                'column_delivery': {'format': FORMAT, 'origin': 'framework',
                                    'requested': self.document.get('delivery', {}).get('columns', 'auto'),
                                    'groups': [columns for columns, *_ in self.groups],
                                    'independent_rows': self.independent_rows},
                'execution': {**first['execution'], 'cpu_budget': self.budget,
                              'native_threads': self.native_threads, 'external_tasks': len(self.groups),
                              'external_workers': self.workers, 'external_workers_requested': self.document.get('execution', {}).get('external_workers', 1),
                              'reserved_threads': self.workers * self.native_threads,
                              'layout_simd_requested': self.layout.requested}}


def describe_selection(selection):
    from .execute import (BYTE_SELECTIONS, CAMEL_SELECTIONS, DUAL_TIME_SELECTIONS, FPZIP_SELECTIONS,
                          MGARDX_SELECTIONS, NATIVE_MULTICOLUMN, SZ_FAMILIES, SZ_SELECTIONS)

    if selection == '88':
        joint = 'native-pair'
        single = 'framework-zero-padded-pair'
    else:
        joint = ('native' if selection in NATIVE_MULTICOLUMN else
                 'configured-row-major-serialization' if selection in BYTE_SELECTIONS else
                 'configured-pair-layout' if selection == '79' else None)
        single = 'native-entry'
    modes = {'single_column': single, 'joint_columns': joint, 'separate_columns': 'framework-using-codec-entries',
            'external_parallelism': ['independent-column-groups', 'independent-row-blocks'], 'layout_simd': ['auto', 'scalar', 'avx2'],
            'table_frame': FORMAT}

    if selection in FPZIP_SELECTIONS:
        modes.update(time_modes=['auto', 'only-v'], only_v={'entry': 'fpzip', 'origin': 'existing-codec-operation', 'limitations': 'Homogeneous float32 or float64 columns; no timestamps'})
    elif selection in CAMEL_SELECTIONS:
        modes.update(time_modes=['auto', 'only-v'], only_v={
            'entry': 'CML1', 'origin': 'existing-codec-operation',
            'limitations': 'One float64 value column per native call; no timestamps'})
    elif selection in SZ_SELECTIONS | MGARDX_SELECTIONS:
        entry = (SZ_FAMILIES[selection].CODECS[selection] if selection in SZ_SELECTIONS else
                 'MGARD' if selection == '93' else 'MDR1')
        limits = ('Homogeneous float32 or float64 columns; no timestamps or coordinates' if selection in MGARDX_SELECTIONS else
                  'Homogeneous floating-point or integer columns; no timestamps or coordinates')
        modes.update(time_modes=['auto', 'only-v'], only_v={
            'entry': entry, 'origin': 'existing-codec-operation', 'limitations': limits})
    elif selection in DUAL_TIME_SELECTIONS:
        if selection in ('7', '8', '17'):
            entry = {'7': 'GOV1', '8': 'X2V1', '17': 'TSV1'}[selection]
            origin = 'derived-value-stream'
            limits = ('float64 values; at most 65535 rows per chunk; time-based seek and append require T+V'
                      if selection != '17' else 'float64 values; block_timestamp and online operations require T+V')
        else:
            origin = 'existing-codec-operation'
            if selection in ('60', '62'):
                entry = 'TSF2'
                limits = 'One float64 series at row coordinates; Swing requires at least two rows'
            elif selection in ('63', '64') or 73 <= int(selection) <= 78:
                entry = ('plr-model-v1 / PLRXY2' if selection in ('63', '64') else 'piecewise-model-v1 / PLX2')
                limits = ('One float64 value series; uses row coordinates or preserves input.coordinate_column '
                          '(a numeric float64 coordinate, not a timestamp)')
            elif selection in ('83', '84'):
                entry = 'ms_c_encode / ms_c_decode'
                limits = 'One float64 series at row indices; model values must fit in float32/int32'
            else:
                entry = 'ACTS without a time field'
                limits = 'Two float32 lanes per native call; auto partitions wider tables and zero-pads an unpaired lane'
        modes.update(time_modes=['auto', 'tv', 'only-v'],
                     only_v={'entry': entry, 'origin': origin, 'limitations': limits})
    return modes


def direct_info(doc, result):
    delivery = doc.get('delivery', {})
    execution = doc.get('execution', {})
    stages = result.get('performance', {}).get('stages', ())
    layouts = [stage for stage in stages if stage['scope'] == 'framework_layout']
    if not layouts and 'columns' not in delivery and not {'external_workers', 'layout_simd'} & execution.keys():
        return result
    result['column_delivery'] = {'origin': 'direct', 'requested': delivery.get('columns', 'auto')}
    result['execution'].update(external_workers=0, external_workers_observed=0,
                               external_workers_requested=execution.get('external_workers', 1),
                               layout_simd_requested=execution.get('layout_simd', 'auto'),
                               layout_backends=sorted({stage['backend'] for stage in layouts}),
                               layout_vector_bytes=sum(stage['vector_bytes'] for stage in layouts))
    return result


def _row_block(part, start, stop, indices):
    widths = tuple(WIDTH[d] for d in part.dtypes)
    def cut(data, width):
        return None if data is None else data[start * width:stop * width]
    values = (cut(part.values, sum(widths)) if isinstance(part.values, bytes) else
              tuple(cut(data, width) for data, width in zip(part.values, widths, strict=True)))
    block = replace(part, values=values, shape=(stop - start, part.shape[1]),
                    time_axis=cut(part.time_axis, 8), start_axis=cut(part.start_axis, 8),
                    coordinate_axis=cut(part.coordinate_axis, 8))
    missing = dict(part.missing)
    if masks := missing.get('mask'):
        missing['mask'] = tuple(cut(mask, 1) for mask in masks)
        missing['before'] = tuple(mask.count(1) for mask in missing['mask'])
    if any(missing['after']):
        missing['after'] = tuple(missing_mask(block.column(i), dtype, rule, floating_bit_patterns=True).count(1)
                                 for i, (dtype, rule) in enumerate(zip(part.dtypes, missing['rules'], strict=True)))
        if 'mask' not in missing:
            missing['before'] = missing['after']
    elif 'mask' not in missing and any(missing['before']):
        positions = part.provenance.get('imputation', {}).get('positions')
        if positions is None:
            missing['before'] = missing['after']
        else:
            missing['before'] = tuple(sum(start <= pos < stop for pos in positions[i]) for i in indices)
            missing['before'] += (0,) * (part.shape[1] - len(indices))
    return replace(block, missing=missing)


def plan(root, doc, prepared, check_prepared):
    from .execute import BYTE_SELECTIONS, DUAL_TIME_SELECTIONS, NATIVE_MULTICOLUMN, SPRINTZ_SELECTIONS, sprintz, word

    delivery = doc.get('delivery', {})
    execution = doc.get('execution', {})
    requested = delivery.get('columns', 'auto')
    if requested not in ('auto', 'joint', 'separate'):
        raise ValueError('delivery.columns must be auto, joint or separate')
    independent = delivery.get('independent_rows')
    if 'independent_rows' in delivery and (type(independent) is not int or independent < 1):
        raise ValueError('delivery.independent_rows must be a positive integer')
    selection = str(doc.get('selection', ''))
    rows, cols = prepared.shape
    raw_bytes = prepared.provenance.get('format') == 'bytes'
    if raw_bytes and (requested == 'separate' or independent is not None):
        raise SourceInputReject('raw bytes do not have table rows or value columns to partition')
    parameters = doc.get('params', {})
    acd_pair = selection == '79' and parameters.get('pair_layout') is not None
    paired = selection == '88' or (acd_pair and requested != 'separate')
    byte_joint = selection in BYTE_SELECTIONS and parameters.get('serialization') == 'row-major'
    if paired:
        limit = 2
    elif selection in SPRINTZ_SELECTIONS:
        if len(set(prepared.dtypes)) != 1 or prepared.dtypes[0] not in sprintz.WIDTHS:
            raise SourceInputReject(f'{sprintz.CODECS[selection]} requires homogeneous uint8 or uint16 columns')
        limit = sprintz.column_limit(prepared.dtypes[0], parameters, selection)
    else:
        limit = cols if selection in NATIVE_MULTICOLUMN or byte_joint else 1
    native_shape = cols == 2 if paired else cols <= limit
    if requested == 'joint' and not native_shape:
        detail = ('exactly two value columns' if paired else f'at most {limit} value columns')
        raise SourceInputReject(f'the requested shape does not have a joint codec entry (requires {detail})')
    execution_options = 'external_workers' in execution or 'layout_simd' in execution
    worker_request = execution.get('external_workers', 1)
    if type(worker_request) is not int or worker_request < 1:
        raise ValueError('external_workers must be a positive integer')
    shared = prepared.time_axis if selection not in DUAL_TIME_SELECTIONS else None
    if independent is None and requested != 'separate' and native_shape and (
            shared is None or not ('columns' in delivery or execution_options)):
        return None
    if prepared.start_axis is not None and selection != '8':
        raise SourceInputReject('an independent start_time column requires Gorilla XOR2')
    if acd_pair and requested == 'separate' and any(d not in ('int64', 'float64') for d in prepared.dtypes):
        raise SourceInputReject('ACD separate delivery uses the single-column int64 or float64 entry; use columns=auto for float32 pair_layout')
    if acd_pair and paired and cols % 2:
        word.check_pair_padding(parameters)

    layout = Layout(root, execution.get('layout_simd', 'auto'))
    budget = parallel.cpu_budget(execution.get('cpu_budget'))
    if prepared.coordinate_axis is not None and cols != 1:
        raise SourceInputReject('a numeric coordinate column requires one value series')

    stages = []
    child = dict(doc)
    child.pop('delivery', None)
    child['execution'] = {key: value for key, value in execution.items() if key != 'external_workers'}
    if acd_pair and not paired:
        child['params'] = {key: value for key, value in parameters.items() if key not in {'pair_layout', 'pair_bits'}}
    child_input = replace(prepared, time_axis=None) if shared is not None else prepared
    if (requested != 'separate' and native_shape) or (cols == 1 and not paired):
        parts = [(tuple(range(cols)), child_input)]
    else:
        if isinstance(prepared.values, bytes):
            columns, split = layout.split(prepared.values, rows, tuple(WIDTH[d] for d in prepared.dtypes))
            if split:
                stages.append(split)
        else:
            columns = prepared.values
        step = 1 if requested == 'separate' else limit
        if selection in SPRINTZ_SELECTIONS and requested == 'auto':
            indices = sprintz.column_groups(cols, step, prepared.dtypes[0], parameters)
        else:
            indices = [tuple(range(i, min(i + step, cols))) for i in range(0, cols, step)]
        parts = []
        for group in indices:
            ds = tuple(prepared.dtypes[i] for i in group)
            names = tuple(prepared.columns[i] for i in group)
            bands = tuple(columns[i] for i in group)
            missing = {key: tuple(items[i] for i in group) for key, items in prepared.missing.items()}
            if paired and len(group) == 1:
                ds += (ds[0],)
                names += ('__tscb_zero',)
                bands += (bytes(len(bands[0])),)
                missing = {key: items + ((bytes(len(items[0])) if key == 'mask' else 0),) for key, items in missing.items()}
            if len(bands) == 1:
                values = bands[0]
            else:
                values, joined = layout.join(bands, rows, tuple(WIDTH[d] for d in ds),
                                             direction='forward', name='table_prepare_native_group')
                stages.append(dict(joined, column_group=group))
            part = replace(child_input, values=values, dtypes=ds, shape=(rows, len(ds)), columns=names, missing=missing)
            parts.append((group, part))

    if independent is not None and rows > independent:
        parts, timing = measure(lambda: [(indices, _row_block(part, start, min(start + independent, rows), indices), start)
                                         for start in range(0, rows, independent) for indices, part in parts])
        copied = sum(sum(map(len, part.value_buffers)) + len(part.time_axis or b'') +
                     len(part.start_axis or b'') + len(part.coordinate_axis or b'') +
                     sum(map(len, part.missing.get('mask', ()))) for _, part, _ in parts)
        stages.append(Layout.stage('table_partition_rows', 'forward', timing, copied, 0))
    else:
        parts = [(indices, part, 0) for indices, part in parts]
    groups = [(indices, child, part, check_prepared(root, child, part, 0), start) for indices, part, start in parts]
    threads = max(info['execution']['native_threads'] for _, _, _, info, _ in groups)
    return Plan(doc, prepared, groups, stages, layout, workers_for(len(groups), threads, worker_request, budget),
                budget, threads, shared, independent)


def _encode_job(args):
    from .execute import _run_prepared
    root, doc, prepared = args
    return os.getpid(), _run_prepared(root, doc, prepared)


def _decode_job(args):
    from .execute import _decode_frame
    root, child, frame, layers, target_epsilon, layout_simd = args
    return os.getpid(), _decode_frame(root, child, frame, layers=layers, target_epsilon=target_epsilon, layout_simd=layout_simd)


def _dispatch(workers, fn, args):
    enqueued = time.perf_counter_ns()
    if workers == 1:
        submitted = enqueued
        results = list(map(fn, args))
    else:
        with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context('spawn')) as pool:
            futures = [pool.submit(fn, arg) for arg in args]
            submitted = time.perf_counter_ns()
            results = [future.result() for future in futures]
    pids, values = zip(*results, strict=True)
    return values, time.perf_counter_ns() - enqueued, submitted - enqueued, len(set(pids)) if workers > 1 else 0


def _execution_stage(name, direction, elapsed, scope):
    return {'name': name, 'direction': direction, 'scope': scope, 'wall_ns': elapsed,
            'measurement': 'wall_time_only', 'calls': 1}


def run(root, output, plan, load_ns, input_stages, started):
    base = plan.info(load_ns)
    returned, elapsed, scheduling, observed = _dispatch(plan.workers, _encode_job,
            [(root, doc, part) for _, doc, part, _, _ in plan.groups])
    records, directory, chunks = [], [], []
    offset = 0
    for (columns, _, part, info, start), (record, child, packed) in zip(plan.groups, returned, strict=True):
        if child.get('recovered_rows', child['rows']) != part.shape[0]:
            raise SourceInputReject('codec recovery row count differs from the required entire-table row count')
        directory.append({'columns': columns, 'offset': offset, 'length': len(packed), 'frame': child,
                          'native_threads': info['execution']['native_threads']})
        part_metrics = {k: record[k] for k in ('payload_bytes', 'recovery_exact', 'max_abs_error', 'encode_ns_median', 'decode_ns_median')}
        part_metrics['input_bytes'] = (part.shape[0] * sum(WIDTH[plan.prepared.dtypes[i]] for i in columns) +
                                       sum(len(axis or b'') for axis in (part.time_axis, part.start_axis, part.coordinate_axis)))
        if 'encode_ns_total' in record['performance']:
            part_metrics.update(repetitions=record['repetitions'], encode_ns_total=record['performance']['encode_ns_total'],
                                decode_ns_total=record['performance']['decode_ns_total'])
        for key in ('codec_options', 'quality', 'serf_quality', 'sz_quality', 'mgard_quality',
                    'error_bound', 'bound_met'):
            if key in record:
                part_metrics[key] = record[key]
        if 'native_queries' in record['performance']:
            part_metrics['native_queries'] = record['performance']['native_queries']
        if plan.independent_rows is not None:
            directory[-1]['row_start'] = start
            part_metrics.update(row_start=start, rows=part.shape[0])
        records.append({'columns': columns, **part_metrics})
        chunks.append(packed)
        offset += len(packed)
    axis_bytes = len(plan.shared_axis or b'')
    if plan.shared_axis is not None:
        chunks.append(plan.shared_axis)
    frame, frame_stage = plan.layout.pack(chunks)
    meta = {'format': FORMAT, 'selection': base['selection'], 'version': base['version'], 'codec': base['codec'],
            'dtype': base['dtype'], 'column_dtypes': base['column_dtypes'], 'rows': base['shape'][0],
            'columns': base['columns'], 'payload_bytes': len(frame), 'groups': directory,
            'shared_time_bytes': axis_bytes if plan.shared_axis is not None else None,
            'time_delivery': base['time_delivery']}
    if plan.independent_rows is not None:
        meta['independent_rows'] = plan.independent_rows
    metadata = (json.dumps(meta, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode()
    output.mkdir(parents=True, exist_ok=False)
    (output / 'frame.bin').write_bytes(frame)
    (output / 'frame.json').write_bytes(metadata)
    total_bytes = len(frame) + len(metadata)
    stages = input_preparation_stages(load_ns, base['input_bytes'], input_stages) + [*plan.stages,
              _execution_stage('table_submit_jobs', 'forward', scheduling, 'framework_scheduling'),
              _execution_stage('table_execute_groups', 'forward', elapsed, 'framework_execution'), frame_stage]
    for part, (record, _, _) in zip(records, returned, strict=True):
        stages.extend(dict(stage, column_group=part['columns'], **({'row_start': part['row_start']} if 'row_start' in part else {})) for stage in record['performance']['stages']
                      if stage['scope'] != 'input')
    layout_stages = [stage for stage in stages if stage['scope'] == 'framework_layout']
    base['execution'].update(external_workers_observed=observed, layout_backends=sorted({stage['backend'] for stage in layout_stages}),
                             layout_vector_bytes=sum(stage['vector_bytes'] for stage in layout_stages))
    duration = time.perf_counter_ns() - started
    result = {**base, 'status': 'passed', 'payload_bytes': len(frame), 'frame_metadata_bytes': len(metadata),
              'complete_delivery_bytes': total_bytes, 'compression_ratio_complete_delivery': base['input_bytes'] / total_bytes,
              'compression_ratio_payload': base['input_bytes'] / len(frame) if frame else None,
              'recovery_exact': all(group['recovery_exact'] for group in records),
              'max_abs_error': max((group['max_abs_error'] for group in records if group['max_abs_error'] is not None), default=None),
              'column_groups': records, 'output_directory': str(output.resolve()),
              'performance': {'stages': stages, 'table_run_wall_ns': duration,
                              'table_run_bytes_per_second': base['input_bytes'] * 1e9 / duration,
                              'table_group_execution_wall_ns': elapsed}}
    (output / 'records.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return result


def recover(root, output, meta, frame, started, *, layers, target_epsilon, layout_simd, external_workers, cpu_budget):
    from .execute import _write_recovery
    layout = Layout(root, 'auto' if layout_simd is None else layout_simd)
    rows = meta['rows']
    widths = tuple(WIDTH[dtype] for dtype in meta['column_dtypes'])
    budget = parallel.cpu_budget(cpu_budget)
    groups = meta['groups']
    threads = max(group['native_threads'] for group in groups)
    workers = workers_for(len(groups), threads, 1 if external_workers is None else external_workers, budget)
    independent = meta.get('independent_rows')
    blocks = {start: (min(independent, rows - start), set(), [])
              for start in range(0, max(rows, 1), independent)} if independent is not None else {0: (rows, set(), [])}
    unpack_start = time.perf_counter_ns()
    offset, jobs = 0, []
    for group in groups:
        child = group['frame']
        length = group['length']
        indices = group['columns']
        start = group.get('row_start', 0)
        if start not in blocks:
            raise ValueError('invalid entire-table row block')
        block_rows, seen, jobs_in_block = blocks[start]
        if (offset != group['offset'] or length != child['payload_bytes'] or offset + length > len(frame)
                or child['rows'] != block_rows or not indices or seen.intersection(indices)
                or any(not 0 <= i < len(widths) for i in indices)):
            raise ValueError('invalid entire-table frame directory')
        seen.update(indices)
        jobs_in_block.append(len(jobs))
        jobs.append((root, child, frame[offset:offset + length], layers, target_epsilon, layout.requested))
        offset += length
    axis_size = meta['shared_time_bytes']
    expected_columns = set(range(len(widths)))
    if (any(seen != expected_columns for _, seen, _ in blocks.values()) or
            offset + (axis_size or 0) != len(frame)):
        raise ValueError('incomplete entire-table frame directory')
    shared = frame[offset:] if axis_size is not None else None
    stages = [_execution_stage('table_unpack_frames', 'reverse', time.perf_counter_ns() - unpack_start, 'framework_framing')]
    returned, elapsed, scheduling, observed = _dispatch(workers, _decode_job, jobs)
    stages.extend((_execution_stage('table_submit_jobs', 'reverse', scheduling, 'framework_scheduling'),
                   _execution_stage('table_execute_groups', 'reverse', elapsed, 'framework_execution')))
    def merge_axis(current, new):
        if current is not None and new is not None and current != new:
            raise ValueError('child recovery axes differ')
        return current if current is not None else new

    restored_blocks = []
    for start, (block_rows, _, jobs_in_block) in blocks.items():
        columns = [None] * len(widths)
        time_axis = start_axis = coordinate = data = None
        tags = {'row_start': start} if independent is not None else {}
        for job in jobs_in_block:
            group = groups[job]
            value, axis, st, coord, record = returned[job]
            indices = group['columns']
            child = group['frame']
            native_width = WIDTH[child['dtype']]
            if record['rows'] != block_rows or len(value) != block_rows * native_width * len(child['columns']):
                raise ValueError('child recovery shape differs from the entire-table frame')
            if len(jobs_in_block) == 1 and indices == list(range(len(widths))) and len(indices) == len(child['columns']):
                data = value
            else:
                bands, split = layout.split(value, block_rows, (native_width,) * len(child['columns']), direction='reverse')
                if split:
                    stages.append(dict(split, column_group=indices, **tags))
                for index, values in zip(indices, bands):
                    columns[index] = values
            time_axis = merge_axis(time_axis, axis)
            start_axis = merge_axis(start_axis, st)
            coordinate = merge_axis(coordinate, coord)
            stages.extend(dict(stage, column_group=indices, **tags) for stage in record['performance'].get('stages', ()))
        if data is None:
            data, joined = layout.join(columns, block_rows, widths)
            if joined:
                stages.append(dict(joined, **tags))
        restored_blocks.append((data, time_axis, start_axis, coordinate))

    def join_blocks(blobs, name):
        if all(blob is None for blob in blobs):
            return None
        if any(blob is None for blob in blobs):
            raise ValueError('row blocks do not restore the same axis fields')
        if len(blobs) == 1:
            return blobs[0]
        combined, stage = layout.pack(blobs, direction='reverse', name=name)
        stages.append(stage)
        return combined

    fields = ('values', 'time', 'start_time', 'coordinates')
    data, time_axis, start_axis, coordinate = (join_blocks(blobs, 'table_join_row_blocks_' + name)
        for name, blobs in zip(fields, zip(*restored_blocks, strict=True), strict=True))
    time_axis = merge_axis(shared, time_axis)
    if meta['time_delivery'] in ('T+V', 'T+ST+V') and (time_axis is None or len(time_axis) != 8 * rows):
        raise ValueError('entire-table recovery has no complete time axis')
    if meta['time_delivery'] == 'T+ST+V' and (start_axis is None or len(start_axis) != 8 * rows):
        raise ValueError('entire-table recovery has no complete start time axis')
    duration = time.perf_counter_ns() - started
    logical_bytes = sum(len(value or b'') for value in (data, time_axis, start_axis, coordinate))
    result = {'bytes': len(data), 'rows': rows, 'dtype': meta['dtype'], 'column_dtypes': meta['column_dtypes'],
              'columns': meta['columns'], 'layout': 'row-major', 'time_delivery': meta['time_delivery'],
              'execution': {'external_workers': workers, 'external_workers_observed': observed, 'native_threads': threads, 'cpu_budget': budget,
                            'reserved_threads': workers * threads,
                            'layout_simd_requested': layout.requested,
                            'layout_backends': sorted({stage['backend'] for stage in stages if stage['scope'] == 'framework_layout'}),
                            'layout_vector_bytes': sum(stage.get('vector_bytes', 0) for stage in stages)},
              'performance': {'stages': stages, 'table_recovery_wall_ns': duration,
                              'table_recovery_bytes_per_second': logical_bytes * 1e9 / duration}}
    return _write_recovery(output, data, time_axis, start_axis, coordinate, result, started)
