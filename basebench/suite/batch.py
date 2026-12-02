from __future__ import annotations

import json
import os
from pathlib import Path

from .. import catalog
from ..runner.execute import resolve_external_axis


LABELS = {
    'family': ('family', 'subgroup'), 'family_group': ('family', 'group'),
    'type': ('type', 'group'), 'type_subgroup': ('type', 'subgroup'),
    'domain': ('domain',), 'mechanism': ('mechanism',), 'control': ('control',), 'metric': ('metric',),
    'processing_input': ('processing', 'input'), 'first_output': ('processing', 'first_output'),
    'dtype': ('input', 'dtype'), 'input_format': ('input', 'format'),
    'error_bound_at_most': ('error_bound', 'at_most'),
}
OVERRIDES = {
    'max_rows': ('input', 'max_rows'), 'value_column': ('input', 'value_column'),
    'time_column': ('input', 'time_column'), 'delivery_columns': ('delivery', 'columns'),
    'time_mode': ('delivery', 'time_mode'), 'cpu_budget': ('execution', 'cpu_budget'),
    'native_threads': ('execution', 'native_threads'), 'external_workers': ('execution', 'external_workers'),
    'layout_simd': ('execution', 'layout_simd'), 'params_json': ('params',), 'repetitions': ('repetitions',),
    'min_encode_ms': ('min_encode_ms',), 'min_decode_ms': ('min_decode_ms',),
}
CHOICES = {
    'delivery_columns': ('auto', 'joint', 'separate'), 'time_mode': ('auto', 'only-v', 'tv'),
    'layout_simd': ('auto', 'scalar', 'avx2'), 'incompatible': ('record', 'fail'),
}
REPEAT = set(LABELS) | {'selection', 'data', 'data_dir', 'data_manifest'}
FLAGS = {'recursive', 'all', 'all_variants'}
OPTIONS = (*LABELS, 'selection', 'all', 'all_variants', 'data', 'data_dir', 'recursive', 'data_manifest',
           'incompatible', *OVERRIDES)
FORMATS = ('csv', 'txt', 'npy', 'bytes')


def add_arguments(parser):
    for name in OPTIONS:
        options = {'default': None, 'help': f'environment: BASEBENCH_{name.upper()}'}
        if name in CHOICES:
            options['choices'] = CHOICES[name]
        if name in FLAGS:
            options['action'] = 'store_true'
        elif name in REPEAT:
            options['action'] = 'append'
        parser.add_argument('--' + name.replace('_', '-'), **options)


def _boolean(value):
    if value.lower() in ('1', 'true', 'yes'):
        return True
    if value.lower() in ('0', 'false', 'no'):
        return False
    raise ValueError('expected 1/0, true/false or yes/no')


def _column(value):
    return int(value) if value.isdecimal() else value


def _params(value):
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError('expected a JSON object')
    if 'model' in result:
        if not isinstance(result['model'], str) or not result['model']:
            raise ValueError('model must be a file path')
        result['model'] = str(Path(result['model']).resolve())
    return result


def _options(args):
    values, origins = {}, {}
    for name in OPTIONS:
        value = getattr(args, name)
        variable = f'BASEBENCH_{name.upper()}'
        origin = 'cli' if value is not None else variable
        if value is None:
            value = os.environ.get(variable)
            if not value:
                continue
            if name in REPEAT:
                value = [item.strip() for item in value.split(',')]
        try:
            if name in FLAGS and isinstance(value, str):
                value = _boolean(value)
            if name in CHOICES and value not in CHOICES[name]:
                raise ValueError(f'expected one of {", ".join(CHOICES[name])}')
            if name in ('max_rows', 'cpu_budget', 'native_threads', 'external_workers', 'repetitions'):
                value = int(value)
                if value < 1 or (name == 'repetitions' and value > 1000):
                    raise ValueError('expected an integer in [1, 1000]' if name == 'repetitions' else 'expected a positive integer')
            if name in ('error_bound_at_most', 'min_encode_ms', 'min_decode_ms'):
                numbers = [float(item) for item in value] if isinstance(value, list) else [float(value)]
                if not all(0 <= number < float('inf') for number in numbers):
                    raise ValueError('expected a finite nonnegative number')
                value = max(numbers)
            if name in ('value_column', 'time_column'):
                value = _column(value)
            if name == 'params_json':
                value = _params(value)
        except ValueError as exc:
            option = '--' + name.replace('_', '-') if origin == 'cli' else origin
            raise ValueError(f'{option}: {exc}') from exc
        values[name], origins[name] = value, origin
    return values, origins


def _source(path, fmt):
    if fmt not in FORMATS:
        raise ValueError(f'unsupported data format {fmt!r} for {path}; expected {", ".join(FORMATS)}')
    return {'path': str(path.resolve()), 'format': fmt, **({'header': True} if fmt in ('csv', 'txt') else {})}


def _manifest(path):
    doc = json.loads(path.read_text(encoding='utf-8'))
    entries = doc.get('datasets') if isinstance(doc, dict) else doc
    if not isinstance(entries, list) or not entries:
        raise ValueError(f'{path}: expected a nonempty datasets list')
    names = set()
    for entry in entries:
        if not isinstance(entry, dict) or any(not isinstance(entry.get(key), str) or not entry[key]
                                              for key in ('name', 'path', 'format')):
            raise ValueError(f'{path}: each dataset requires name, path and format strings')
        name = entry['name']
        if name in names:
            raise ValueError(f'{path}: duplicate dataset name {name!r}')
        names.add(name)
        source = {**entry, **_source(path.parent / entry['path'], entry['format'])}
        if 'header' in entry:
            source['header'] = entry['header']
        extras = ('value_column', 'time_column', 'time_axis', 'skip_rows', 'max_rows', 'missing_policy',
                  'impute', 'retain_missing_mask', 'coordinate_column')
        options = {key: source.pop(key) for key in extras if key in source}
        resolve_external_axis(options, path.parent)
        for key in ('name', 'delivery', 'execution', 'params', 'repetitions', 'min_encode_ms', 'min_decode_ms'):
            source.pop(key, None)
        case = {key: entry[key] for key in ('delivery', 'execution', 'params', 'repetitions', 'min_encode_ms', 'min_decode_ms')
                if key in entry}
        for key in ('delivery', 'execution', 'params'):
            if key in case and not isinstance(case[key], dict):
                raise ValueError(f'{path}: dataset {name!r}: {key} must be an object')
        if 'model' in case.get('params', {}):
            model = case['params']['model']
            if not isinstance(model, str) or not model:
                raise ValueError(f'{path}: dataset {name!r}: model must be a file path')
            case['params']['model'] = str((path.parent / model).resolve())
        yield {'name': name, 'manifest': str(path.resolve()), 'input': {**options, 'source': source}, **case}


def _datasets(values, origins):
    for option in ('data', 'data_dir', 'data_manifest'):
        for item in values.get(option, ()):
            path = Path(item)
            if option == 'data_manifest':
                for dataset in _manifest(path):
                    yield {**dataset, 'origin': origins[option]}
                continue
            if option == 'data_dir':
                if not path.is_dir():
                    raise ValueError(f'not a data directory: {path}')
                entries = path.rglob('*') if values.get('recursive') else path.iterdir()
                files = sorted(file for file in entries if file.is_file() and file.suffix.lower()[1:] in FORMATS[:-1])
                if not files:
                    raise ValueError(f'no CSV, TXT or NPY files in {path}')
            else:
                files = [path]
            for file in files:
                fmt = file.suffix.lower()[1:]
                if fmt not in FORMATS[:-1]:
                    raise ValueError(f'{file}: --data requires CSV, TXT or NPY')
                name = file.relative_to(path).as_posix() if option == 'data_dir' else file.name
                yield {'name': name, 'origin': origins[option], 'input': {'source': _source(file, fmt)}}


def document(root, args):
    values, origins = _options(args)
    rows = catalog.registry(root)
    selections = set(values.get('selection', ()))
    if unknown := selections - rows.keys():
        raise ValueError(f'unknown selection: {", ".join(sorted(unknown))}')
    if values.get('all') and selections:
        raise ValueError('choose either --all or --selection')
    spec = {'batch': True, 'incompatible': values.get('incompatible', 'record')}
    filters, env, cli, sources = {}, {}, {}, {}
    for key, path in {**LABELS, **OVERRIDES}.items():
        if key not in values:
            continue
        if key in LABELS:
            dest = filters
        else:
            sources['.'.join(path)] = origins[key]
            dest = cli if origins[key] == 'cli' else env
        if len(path) == 1:
            dest[path[0]] = values[key]
        else:
            dest.setdefault(path[0], {})[path[1]] = values[key]
    if filters:
        spec['select'] = filters
    if 'cpu_budget' in values:
        spec['cpu_budget'] = values['cpu_budget']
    datasets = list(_datasets(values, origins))
    # Tag searches include registered configurations so operation-specific tags can be found.
    variants = values.get('all_variants') or (filters and not selections and not values.get('all'))
    cases = catalog.representatives(root, rows, include_variants=bool(variants))
    spec['cases'] = [
        {**case, 'name': f"{case['name']}-data-{index}" if dataset else case['name'],
         'dataset': dataset, 'overrides': [env, cli], 'override_sources': sources}
        for case in cases if not selections or case['selection'] in selections
        for index, dataset in enumerate(datasets or [None], 1)
    ]
    return spec
