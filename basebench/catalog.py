from __future__ import annotations

import json
import math
from pathlib import Path
import struct

from .inputs.typed_input import WIDTH
from .runner import delivery, mgardx, parallel, sz, tba, word, zfp
from .runner.execute import _input_for, _inspect, _time_delivery, load_config, load_window


LOSSLESS = set(map(str, (*range(1, 12), 14, 15, *range(16, 22), 85, 86, 88)))
LOSSY = set(map(str, (12, 13, *range(41, 79), *range(80, 85), 89)))
TYPES = {'lossless': {'bit-exact', 'byte-exact'}, 'lossy': {'bounded-error', 'observed-error'},
         'unknown': set()}
METRICS = {'pointwise-absolute', 'rmse', 'acf', 'pointwise-relative', 'psnr', 'l2'}
CONTROLS = {'absolute-tolerance', 'rate', 'precision', 'coefficient-budget', 'segment-budget', 'acf',
            'relative-tolerance', 'pointwise-relative-tolerance', 'psnr', 'l2'}


def registry(root):
    return {r['id']: r for r in json.loads((root / 'configs/codecs/registry.json').read_text(encoding='utf-8'))['selections']}


def representatives(root, rows, *, include_variants=True):
    suite = root / 'configs/suites/selections.json'
    for case in json.loads(suite.read_text())['cases']:
        path = (suite.parent / case['config']).resolve()
        yield {**case, 'config': str(path), 'selection': case['name'].removeprefix('selection-'),
               **({'training': str((suite.parent / case['training']).resolve())} if 'training' in case else {})}
    if not include_variants:
        return
    for selection, row in rows.items():
        for name, path in row.get('variants', {}).items():
            yield {'name': f'{selection}-{name}', 'config': str(root / path), 'selection': selection}


def processing(selection, params):
    operation = params.get('operation')
    if selection in {'1', '2', '4'} and operation == 'transport':
        return 'stream', 'sample'
    if (selection in {'1', '2', '3', '4', '5', '6'} and operation == 'lifecycle'
            or selection in {'7', '8'} and operation == 'resume-seek'
            or selection in {'12', '13'} and 'append_values' in params
            or selection == '35' and operation == 'continuation'):
        return 'stream', 'block'
    if selection == '85' and operation in {'stream', 'collect'}:
        return 'stream', 'packet' if operation == 'stream' else 'finish'
    if selection in {'32', '33', '35', '39', '40'} and operation == 'stream':
        return 'stream', 'chunk'
    if selection in {'63', '64'} and operation == 'stream':
        return ('stream' if params.get('gamma') else 'replay'), 'finish'
    if selection == '87' and params.get('mode') == 'stream':
        return 'replay', 'finish'
    if selection in set(map(str, (*range(1, 14), *range(16, 22), *range(28, 41), 79, 86, 88, 89, 90))) - {'31'}:
        return 'batch', 'block'
    return 'batch', 'finish'


def intrinsic(row, params):
    selection = row['id']
    mechanisms = list(row['mechanism'])
    if selection == '43' and params.get('symbol_codec') in {'zstd', 'zlib', 'gzip', 'xz'}:
        mechanisms.append('lz-match')
    mode, output = processing(selection, params)
    return {'family': row['family'], 'domain': row['domain'], 'mechanism': mechanisms,
            'processing': {'input': mode, 'first_output': output}}


def pbepla_quality(doc, prepared):
    info = tba.options('87', doc.get('params', {}), prepared.values, *prepared.shape, None)
    bounds = info.get('epsilons')
    if bounds is None:
        value_range = info['source_range']
        if value_range is None:
            values = (value for value, in struct.iter_unpack('<d', prepared.values))
            lo = hi = next(values)
            for value in values:
                lo, hi = min(lo, value), max(hi, value)
            value_range = lo, hi
        lo, hi = value_range
        span = hi - lo or max(abs(hi), 1.)
        bounds = [p / 100 * span for p in info['percent']]
    if any(not math.isfinite(bound) or bound <= 0 for bound in bounds) or any(a <= b for a, b in zip(bounds, bounds[1:])):
        raise ValueError('PBEPLA-RR percent produces invalid absolute error bounds')
    stored = bounds[:info['stored_layers']]
    target = info['target_epsilon']
    layers = info['layers'] if target is None else next((i for i, bound in enumerate(stored, 1) if bound <= target), len(stored))
    return stored[layers - 1], target, layers


def quality(row, doc, prepared):
    selection = row['id']
    params = doc.get('params', {})
    raw = prepared.provenance.get('format') == 'bytes'
    group, subgroup = 'unknown', None
    metric, control, bound, target, layers = [], [], None, None, None
    if selection in LOSSLESS or row['domain'] == 'bytes':
        group, subgroup = 'lossless', 'byte-exact' if raw else 'bit-exact'
    elif selection in LOSSY:
        group, subgroup = 'lossy', 'observed-error'
    if selection == '31':
        rows, columns = prepared.shape
        info = zfp.options(prepared.dtypes[0], columns, params, prepared.values, rows)
        mode = info['mode']
        if mode == 'reversible':
            group, subgroup = 'lossless', 'bit-exact'
        else:
            group, subgroup = 'lossy', 'observed-error'
            if mode in {'rate', 'precision'}:
                control = [mode]
            elif mode == 'accuracy':
                group, subgroup = 'lossy', 'bounded-error'
                control = ['absolute-tolerance']
                bound = math.ldexp(1., math.frexp(info['parameter'])[1] - 1)
    elif selection in mgardx.CODECS:
        info = mgardx.options(selection, params, prepared.dtypes[0], prepared.values, *prepared.shape)
        group, subgroup = 'lossy', 'observed-error'
        control = ['absolute-tolerance' if info['mode'] == 'abs' else 'relative-tolerance']
        if selection == '93' and info['s'] == 'inf':
            subgroup, bound = 'bounded-error', info['target']
        elif info['s'] == 0 and selection == '94':
            metric = ['l2']
    elif selection in {'91', '92'}:
        info = sz.options(row['algorithm'], params, prepared.dtypes[0], prepared.values)
        mode = info['mode']
        bound = info.get('absolute_bound')
        group, subgroup = 'lossy', 'bounded-error' if bound is not None or mode == 'PW_REL' else 'observed-error'
        control = {'ABS': ['absolute-tolerance'], 'REL': ['relative-tolerance'],
                   'ABS_AND_REL': ['absolute-tolerance', 'relative-tolerance'],
                   'ABS_OR_REL': ['absolute-tolerance', 'relative-tolerance'],
                   'PW_REL': ['pointwise-relative-tolerance'], 'PSNR': ['psnr'], 'L2': ['l2']}[mode]
        metric = {'PW_REL': ['pointwise-relative'], 'PSNR': ['psnr'], 'L2': ['l2']}.get(mode, [])
    elif selection == '79':
        info = word.options(selection, params, prepared.dtypes[0], prepared.values, *prepared.shape)
        group, subgroup = ('lossless', 'bit-exact') if info['lossless'] else ('lossy', 'observed-error')
    elif selection == '87':
        group, subgroup = 'lossy', 'bounded-error'
        control = ['absolute-tolerance']
        bound, target, layers = pbepla_quality(doc, prepared)
    if selection in {'12', '13', '60', '62', '63', '64', '81', '82', '83', '84'}:
        control = ['absolute-tolerance']
    elif selection in {'44', '45', '46', '47'}:
        control = ['acf']
        metric = ['acf']
    elif selection in {'52', '53', '54', '55', '58', '59'}:
        control = ['coefficient-budget']
    elif selection == '61':
        control = ['segment-budget'] if 'segments' in params else ['coefficient-budget']
    elif selection in {'73', '74', '75', '76', '77', '78'}:
        control = ['coefficient-budget']
    provenance = prepared.provenance
    if 'imputation' in provenance or 'actsd_missing_preparation' in provenance:
        group, subgroup, bound = 'lossy', 'observed-error', None
    if selection == '90':
        group, subgroup = ('lossy', 'observed-error') if params.get('prec', 0) else ('lossless', 'bit-exact')
    if group == 'lossy':
        metric.extend(['pointwise-absolute', 'rmse'])
    result = {'type': {'group': group, **({'subgroup': subgroup} if subgroup else {})},
              'metric': metric, 'control': control}
    if bound is not None:
        result['error_bound'] = {'metric': 'pointwise-absolute', 'object': 'values', 'unit': 'input value units',
                                 'maximum': bound, **({'layers': layers} if layers is not None else {})}
        if target is not None:
            result['error_bound'].update(requested=target, bound_met=bound <= target)
    return result



def delivery_quality(root, row, doc, window):
    if row['id'] not in {'31', '79', '87', '91', '92', '93', '94'}:
        return quality(row, doc, window)
    plan = delivery.plan(root, doc, window, lambda _, child, part, ns: _inspect(child, part, ns))
    if plan is None:
        _input_for(doc, window)
        return quality(row, doc, window)
    results = [quality(row, child, part) for _, child, part, _, _ in plan.groups]
    # For a partitioned delivery, the bound must hold over every recovered part.
    if all('error_bound' in result for result in results):
        return max(results, key=lambda result: result['error_bound']['maximum'])
    return next((result for result in results if result['type']['group'] != 'lossless'), results[0])

def input_tags(window):
    fmt = window.provenance.get('format')
    return {'format': fmt, 'dtype': [] if fmt == 'bytes' else list(dict.fromkeys(window.dtypes))}


def describe_case(root, row, doc, path, *, prepared=None):
    if prepared is None:
        doc, window, _ = prepare(doc, path, root=root)
    else:
        doc, window, _ = prepared
    params = doc['params']
    tags = {**intrinsic(row, params), **delivery_quality(root, row, doc, window), 'input': input_tags(window)}
    return {'selection': row['id'], 'tags': tags, 'params': params,
            'input': {**doc['input'], 'dtype': tags['input']['dtype'], 'columns': list(window.columns),
                      'window': window.provenance.get('window'), 'rows': window.shape[0]},
            'delivery': {'time_fields': 'T+ST+V' if window.start_axis is not None else 'T+V' if window.time_axis is not None else 'V',
                         'coordinate': window.coordinate_axis is not None},
            'operation': params.get('operation', params.get('mode', 'default')),
            'recovery': {'operation': 'window', **{k: params[k] for k in ('layers', 'target_epsilon', 'decode_epsilon') if k in params}}}


def prepare(doc, path, *, root, configure_execution=True):
    doc, typed = load_config(path, {k: v for k, v in doc.items() if k != "preset"})
    doc['params'] = dict(doc.get('params', {}))
    if configure_execution:
        parallel.configure(doc)
    raw_input, load_ns = load_window(doc, typed, project_root=root)
    return doc, _time_delivery(doc, raw_input), load_ns


def criteria(select, rows):
    vocabulary = {'family': {part: {r['family'][part] for r in rows.values()} for part in ('group', 'subgroup')},
                  'type': {'group': set(TYPES), 'subgroup': set().union(*TYPES.values())},
                  'processing': {'input': {'batch', 'stream', 'replay'},
                                 'first_output': {'sample', 'packet', 'block', 'chunk', 'finish'}},
                  'input': {'dtype': set(WIDTH), 'format': {'csv', 'txt', 'npy', 'bytes'}},
                  'domain': {r['domain'] for r in rows.values()},
                  'mechanism': {m for r in rows.values() for m in r['mechanism']}, 'metric': METRICS, 'control': CONTROLS,
                  'error_bound': {'at_most': None}}

    def read(spec, allowed, path=()):
        if isinstance(allowed, dict):
            if not isinstance(spec, dict) or not spec:
                raise ValueError(f'{".".join(path) or "select"} must be a nonempty object')
            for key, value in spec.items():
                if key not in allowed:
                    raise ValueError(f'unknown selector {".".join((*path, key))}')
                yield from read(value, allowed[key], (*path, key))
        elif allowed is None:
            if type(spec) not in (int, float) or not 0 <= spec < math.inf:
                raise ValueError('error_bound.at_most must be a finite nonnegative number')
            yield ('error_bound', 'maximum'), spec
        else:
            if not isinstance(spec, list) or not spec or any(not isinstance(v, str) for v in spec):
                raise ValueError(f'{".".join(path)} must be a nonempty list of labels')
            if unknown := set(spec) - allowed:
                raise ValueError(f'unknown label for {".".join(path)}: {", ".join(sorted(unknown))}')
            yield path, set(spec)

    return list(read(select, vocabulary))


def matches(tags, filters, *, partial=False):
    for path, accepted in filters:
        value = tags
        for key in path:
            if not isinstance(value, dict) or key not in value:
                value = None
                break
            value = value[key]
        if value is None and partial:
            continue
        if path == ('error_bound', 'maximum'):
            if value is None or value > accepted:
                return False
            continue
        if not accepted.intersection(value if isinstance(value, list) else [value]):
            return False
    return True


def listing(root, selection=None, *, families=(), family_groups=()):
    rows = registry(root)
    if selection is not None and selection not in rows:
        raise ValueError(f'unknown selection {selection!r}')
    output = {key: {**row, 'family_diff': row.get('family_diff', ''), 'configurations': []}
              for key, row in rows.items()
              if (selection is None or key == selection)
              and (not families or row['family']['subgroup'] in families)
              and (not family_groups or row['family']['group'] in family_groups)}
    for case in representatives(root, rows):
        path = Path(case['config'])
        doc, _ = load_config(path)
        key = str(doc['selection'])
        if key not in output:
            continue
        details = {'name': case['name'], 'config': str(path.relative_to(root))}
        try:
            details.update(describe_case(root, rows[key], doc, path))
        except (ValueError, RuntimeError, OSError) as exc:
            details.update(tags={**intrinsic(rows[key], doc.get('params', {})), 'type': {'group': 'unknown'}},
                           input_error=str(exc))
        output[key]['configurations'].append(details)
    return list(output.values())


def group_by_family(rows):
    groups = {}
    for row in rows:
        family = row['family']
        members = groups.setdefault(family['group'], {}).setdefault(family['subgroup'], [])
        entry = {key: row[key] for key in ('id', 'algorithm', 'family', 'family_diff', 'domain', 'mechanism')}
        if 'column_and_execution_modes' in row:
            entry['column_and_execution_modes'] = row['column_and_execution_modes']
        entry['variants'] = row.get('variants', {})
        entry['configurations'] = [
            {key: config[key] for key in ('name', 'config', 'operation', 'tags', 'input_error') if key in config}
            for config in row['configurations']
        ]
        members.append(entry)
    return groups
