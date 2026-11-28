from __future__ import annotations

import ctypes as C
import math
import sys

from .native import BufferResult, Timing, bind, copy_decoded_values, float_option, int_option, library, measure, pack_buffer, require_success

SELECTIONS = frozenset(str(n) for n in range(66, 73))
MAX_ROWS = 65535
MAX_STATES = 64
D = C.c_double
Z = C.c_size_t


class Options(C.Structure):
    _fields_ = [(k, C.c_int) for k in ('variant', 'nstates', 'changepoints')] + [
        (k, D) for k in ('beta', 'margin', 'state_step')]


class Piece(C.Structure):
    _fields_ = [('end', C.c_uint32)] + [(k, D) for k in ('p', 'v', 'q')]


def _finite_array(value, key, length=None):
    if not isinstance(value, list) or (length is not None and len(value) != length):
        raise ValueError(f'{key} must be an array' + (f' of length {length}' if length is not None else ''))
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in value):
        raise ValueError(f'{key} must contain finite numbers')
    return value


def _vectors(value, key, columns, count=None):
    if columns == 1:
        return [[v] for v in _finite_array(value, key, count)]
    if not isinstance(value, list) or (count is not None and len(value) != count):
        raise ValueError(f'{key} must contain {count if count is not None else "one or more"} vectors')
    return [_finite_array(vector, key, columns) for vector in value]


def options(selection, params, rows, columns):
    if not 1 <= rows <= MAX_ROWS:
        raise ValueError(f'SplineOP requires 1 to {MAX_ROWS} rows per window')
    if not 1 <= columns <= 65535:
        raise ValueError('SplineOP requires 1 to 65535 value columns')
    mode = int(selection) - 66
    allowed = {'nstates', 'seed', 'data_var', 'initial_speed_size', 'initial_speeds', 'candidates', 'work_bytes'}
    allowed |= {'changepoints'} if mode == 6 else {'beta'}
    if mode in (1, 4):
        allowed.add('margin')
    if mode in (3, 4, 5):
        allowed.add('data_states')
    unknown = sorted(params.keys() - allowed)
    if unknown:
        raise ValueError(f'SplineOP parameters not used by this variant: {", ".join(unknown)}')
    nstates = int_option(params, 'nstates', 3, 1, MAX_STATES)
    k = max(0, rows - 3) if mode == 6 else 0
    changepoints = int_option(params, 'changepoints', min(3, k), 0, k)
    work = int_option(params, 'work_bytes', 256 << 20, 1, sys.maxsize)
    layers = changepoints + 2 if mode == 6 else 1
    required = rows * columns * C.sizeof(Piece) if rows < 3 else (
        rows * nstates * (layers * (16 * columns + 16) + 8 * columns + 9)
        + (rows + 1) * (96 * columns + 40) + 65536)
    if required > work:
        raise ValueError(f'SplineOP estimates {required} work bytes, above work_bytes={work}')
    sizes = params.get('initial_speed_size', list(dict.fromkeys(min(window, rows) for window in (8, 16, 32))) if rows >= 3 else [])
    speeds = params.get('initial_speeds')
    if 'initial_speeds' in params:
        speeds = _vectors(speeds, 'initial_speeds', columns)
        if 'initial_speed_size' in params:
            raise ValueError('initial_speed_size and initial_speeds are mutually exclusive')
        if not 1 <= len(speeds) <= 64 or rows < 3:
            raise ValueError('initial_speeds requires 1 to 64 speeds and at least 3 observations')
        sizes = []
    elif 'initial_speed_size' in params:
        if (not isinstance(sizes, list) or not 1 <= len(sizes) <= 64
                or any(type(size) is not int or not 3 <= size <= rows for size in sizes)):
            raise ValueError(f'initial_speed_size requires 1 to 64 window lengths in [3, {rows}]')
    controls = {}
    if 'data_states' in params:
        controls['data_states'] = _vectors(params['data_states'], 'data_states', columns, rows)
    if 'candidates' in params:
        candidates = params['candidates']
        if not isinstance(candidates, list) or len(candidates) != rows:
            raise ValueError('candidates must contain one array per input row')
        controls['candidates'] = [_vectors(row, 'candidates entry', columns, nstates) for row in candidates]
    if rows < 3 and controls:
        raise ValueError('data_states and candidates require at least 3 observations')
    if speeds is not None:
        controls['initial_speeds'] = speeds
    return {'format': 'SPO1' if columns == 1 else 'SPO2', 'value_columns': columns, 'nstates': nstates, 'changepoints': changepoints,
            'beta': float_option(params, 'beta', 1.0 if mode != 6 else 0.0, low=0),
            'margin': float_option(params, 'margin', 0.1 if mode in (1, 4) else 0.0, low=0),
            'seed': int_option(params, 'seed', 1, -(1 << 31), (1 << 31) - 1),
            'data_var': float_option(params, 'data_var', 0.01, low=0),
            'initial_speed_size': sizes, 'work_bytes': work, **controls}


class Codec:
    def __init__(self, root, selection):
        self.mode = int(selection) - 66
        lib = library(root, 'splineop-native', 'libsplineop_c.so')
        prepare = library(root, 'splineop-native', 'libsplineop_candidates.so')
        p, i = C.c_void_p, C.c_int
        self._candidates = bind(prepare, 'sp_generate_candidate_matrix', [p, Z, Z, Z, D, C.c_uint32, p])
        self._speeds = bind(prepare, 'sp_estimate_initial_speeds', [p, Z, Z, p, Z, p, Z, p])
        self._fit = bind(lib, 'sp_fit_prepared', [p, Z, Z, C.POINTER(Options), p, p, Z, Z, C.POINTER(Piece), C.POINTER(Z)])
        self._evaluate = bind(lib, 'sp_evaluate_model', [Z, C.POINTER(Piece), Z, p], None)
        self._store = bind(lib, 'sp_store_model', [Z, Z, i, C.POINTER(Piece), Z, p, Z, C.POINTER(Z)])
        self._decode = bind(lib, 'sp_decode_model', [p, Z, Z, Z, p])

    def _fit_once(self, values, rows, centers, info, mode, stages, *, first=False):
        columns = info['value_columns']
        positions = speeds = None
        if rows >= 3:
            prefix = 'splineop_first_' if first else 'splineop_'
            nstates = info['nstates']
            explicit = info.get('candidates') if not first else None
            if explicit is not None:
                positions, timing = measure(lambda: (D * (rows * nstates * columns))(*(v for row in explicit for vector in row for v in vector)))
                size = C.sizeof(positions)
                stages.append((prefix + 'copy_candidates', timing, size, size, size))
            else:
                def generate():
                    buffer = (D * (rows * nstates * columns))()
                    require_success(self._candidates(centers, rows, columns, nstates, info['data_var'], info['seed'],
                                                     buffer), 'SplineOP generate candidates')
                    return buffer
                positions, timing = measure(generate)
                size = C.sizeof(positions)
                stages.append((prefix + 'generate_candidates', timing, rows * columns * 8, size, size))
            explicit_speeds = info.get('initial_speeds')
            if explicit_speeds is not None:
                speeds, timing = measure(lambda: (D * (len(explicit_speeds) * columns))(
                    *(v for vector in explicit_speeds for v in vector)))
                size = C.sizeof(speeds)
                stages.append((prefix + 'copy_initial_speeds', timing, size, size, size))
            else:
                lengths = info['initial_speed_size']
                workspace = 4 * max(lengths)

                def estimate():
                    indexes = (C.c_int * len(lengths))(*lengths)
                    scratch, buffer = (D * workspace)(), (D * (len(lengths) * columns))()
                    require_success(self._speeds(centers, rows, columns, indexes, len(indexes), scratch, len(scratch), buffer),
                                    'SplineOP estimate initial speeds')
                    return buffer

                speeds, timing = measure(estimate)
                size = C.sizeof(speeds)
                parameter_bytes = C.sizeof(C.c_int) * len(lengths)
                stages.append((prefix + 'estimate_initial_speeds', timing, max(lengths) * columns * 8 + parameter_bytes,
                               size, workspace * 8 + size + parameter_bytes))
        options = Options(mode, info['nstates'], info['changepoints'], info['beta'], info['margin'], 0.)
        model, count = (Piece * (rows * columns))(), Z()
        status, timing = measure(self._fit, values, rows, columns, C.byref(options), positions, speeds,
                                 len(speeds) // columns if speeds is not None else 0, info['work_bytes'], model, C.byref(count))
        require_success(status, 'SplineOP fit')
        return model, count.value, timing

    def encode(self, values, rows, info):
        columns = info['value_columns']
        value_bytes = rows * columns * 8
        stages = []
        centers, first_timing = values, Timing(0, 0)
        if self.mode in (3, 4, 5) and rows >= 3:
            if 'data_states' in info:
                centers, timing = measure(lambda: (D * (rows * columns))(
                    *(v for vector in info['data_states'] for v in vector)))
                size = C.sizeof(centers)
                stages.append(('splineop_copy_centers', timing, size, size, size))
            else:
                first, count, first_timing = self._fit_once(values, rows, values, info, 0, stages, first=True)

                def evaluate():
                    buffer = (D * (rows * columns))()
                    self._evaluate(columns, first, count, buffer)
                    return buffer

                centers, timing = measure(evaluate)
                stages.append(('splineop_iterated_centers', timing, count * columns * C.sizeof(Piece), value_bytes, value_bytes))
                del first
        model, count, timing = self._fit_once(values, rows, centers, info, self.mode, stages)
        capacity = 32 + 26 * count if columns == 1 else 16 + (2 + 24 * columns) * count
        packed = pack_buffer(capacity, 'SplineOP model storage', self._store, rows, columns, self.mode, model, count)
        stages.append(('splineop_model_storage', packed.timing, count * columns * C.sizeof(Piece), len(packed.data), packed.buffer_bytes))
        return BufferResult(packed.data, Timing(first_timing.wall_ns + timing.wall_ns, first_timing.cpu_ns + timing.cpu_ns),
                            C.sizeof(model), {'adapter_stages': stages, 'segments': count})

    def decode(self, frame, rows, columns):
        out = (D * (rows * columns))()
        status, timing = measure(self._decode, frame, len(frame), rows, columns, out)
        require_success(status, 'SplineOP decode')
        return copy_decoded_values(out, C.sizeof(out), timing, C.sizeof(out))
