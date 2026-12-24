from __future__ import annotations

import ctypes as C
import math
import struct

from ..inputs.assessment import SourceInputReject
from .native import BufferResult, bind, configured_field_shape, float_option, int_option, library, measure, require_success

CODECS = {'93': 'MGARD-X', '94': 'MDR-X'}
TYPE_CODES = {'float32': 0, 'float64': 1}
PACK_CODES = {'float32': '<f', 'float64': '<d'}
LOSSLESS = {'huffman': 0, 'huffman_zstd': 1, 'bypass': 2}
MDR_PREFIX = struct.Struct('<4sddQQ')
OPTION_KEYS = ('tol', 's', 'mode', 'dev_type', 'native_threads', 'lossless')


def options(selection, params, dtype, raw, rows, columns):
    codec = CODECS[selection]
    allowed = {'tol', 's', 'mode', 'field_shape'} | ({'dev_type', 'native_threads'} if selection == '93' else {'lossless'})
    if unknown := params.keys() - allowed:
        raise ValueError(f"unknown {codec} parameters: {', '.join(sorted(unknown))}")
    field_shape = configured_field_shape(params, rows, columns, codec, minimum=3)
    if field_shape is None and (rows < 3 or columns == 2):
        raise SourceInputReject(f'{codec} requires at least three samples per grid axis')
    tol = float_option(params, 'tol', 0.001, positive=True)
    s = params.get('s', 'inf')
    if s != 'inf' and s != math.inf:
        s = float_option(params, 's', None)
    else:
        s = 'inf'
    mode = params.get('mode', 'abs')
    if mode not in ('abs', 'rel'):
        raise ValueError(f'{codec} mode must be abs or rel')
    result = {'tol': tol, 's': s, 'mode': mode, 'backend': 'serial', 'native_threads': 1,
              'format': 'MGARD' if selection == '93' else 'MDR1'}
    if selection == '93':
        backend = params.get('dev_type', 'serial')
        if backend not in ('serial', 'openmp'):
            raise ValueError('MGARD-X dev_type must be serial or openmp')
        threads = int_option(params, 'native_threads', 2 if backend == 'openmp' else 1,
                             1, 256 if backend == 'openmp' else 1)
        result.update(dev_type=backend, backend=backend, native_threads=threads)
    else:
        lossless = params.get('lossless', 'huffman')
        if not isinstance(lossless, str) or lossless not in LOSSLESS:
            raise ValueError('MDR-X lossless must be huffman, huffman_zstd or bypass')
        result['lossless'] = lossless

    peak = 0.0
    scaled_squares = 0.0
    for value, in struct.iter_unpack(PACK_CODES[dtype], raw):
        if not math.isfinite(value):
            raise SourceInputReject(f'{codec} requires finite values')
        if mode == 'rel':
            v = abs(value)
            if v > peak:
                scaled_squares = scaled_squares * (peak / v)**2 + 1
                peak = v
            elif peak:
                scaled_squares += (v / peak)**2
    if mode == 'abs':
        target = tol
    elif s == 'inf':
        target = tol * peak
    else:
        # MGARD-X uses normalized coordinates; MDR-X uses unit spacing.
        size = rows * columns if selection == '93' else 1
        target = peak * (tol * math.sqrt(scaled_squares / size))
    if not math.isfinite(target):
        raise ValueError(f'{codec} absolute tolerance is out of range')
    if field_shape is not None:
        result['field_shape'] = field_shape
    result['target'] = target
    return result


def quality(selection, raw, restored, dtype, info):
    peak, norm = 0.0, 0.0
    for (x,), (y,) in zip(struct.iter_unpack(PACK_CODES[dtype], raw),
                           struct.iter_unpack(PACK_CODES[dtype], restored), strict=True):
        error = abs(x - y)
        if not math.isfinite(error):
            raise RuntimeError(f'{CODECS[selection]} produced a nonfinite reconstruction error')
        peak = max(peak, error)
        norm = math.hypot(norm, error)
    count = len(raw) // struct.calcsize(PACK_CODES[dtype])
    rmse = norm / math.sqrt(count)
    result = {'bitwise_exact': raw == restored, 'compared_values': count,
              'max_abs_error': peak, 'rmse': rmse, 'l2_error': norm}
    if info['s'] in ('inf', 0):
        error = peak if info['s'] == 'inf' else rmse if selection == '93' else norm
        result.update(error_bound=info['target'], bound_met=error <= info['target'],
                      error_bound_metric='pointwise-absolute' if info['s'] == 'inf'
                      else 'rmse' if selection == '93' else 'l2')
    return result


def _dimensions(rows, columns, field_shape, codec):
    if field_shape is not None:
        shape = configured_field_shape({'field_shape': field_shape}, rows, columns, codec, minimum=3)
    else:
        shape = (rows,) if columns == 1 else (rows, columns)
    return len(shape), (C.c_size_t * len(shape))(*shape)


class Codec:
    def __init__(self, root, selection):
        self.selection = selection
        self.name = CODECS[selection]
        self.progressive = selection == '94'
        lib = library(root, 'mgard-x-native', 'libtscb_mgardx.so')
        p, n, i, d = C.c_void_p, C.c_size_t, C.c_int, C.c_double
        out = [C.POINTER(p), C.POINTER(n)]
        prefix = 'mdrx' if self.progressive else 'mgardx'
        self._encode = bind(lib, prefix + '_encode', [p, i, i, C.POINTER(n), d, d, i, i] + out)
        self._decode = bind(lib, prefix + '_decode', [p, n, i, i, C.POINTER(n), d if self.progressive else i] + out)
        self._free = bind(lib, 'mgardx_free', [p], None)

    def _call(self, fn, args, name, threads=0):
        out, size = C.c_void_p(), C.c_size_t()
        status, timing = measure(fn, *args, C.byref(out), C.byref(size), multithreaded=threads > 1)
        require_success(status, f'{self.name} {name}')
        try:
            data, copied = measure(C.string_at, out, size.value)
        finally:
            self._free(out)
        stage = 'mgardx_copy_payload' if name == 'encode' else 'copy_decoded_values'
        payload_bytes = size.value if name == 'encode' else len(args[0])
        if self.progressive:
            payload_bytes -= MDR_PREFIX.size
        return BufferResult(data, timing, size.value, {
            'native_payload_bytes': payload_bytes,
            'adapter_stages': ((stage, copied, size.value, size.value, size.value),),
        })

    def encode(self, raw, dtype, rows, columns, info):
        if len(raw) != rows * columns * struct.calcsize(PACK_CODES[dtype]):
            raise ValueError(f'{self.name} input size differs from the grid shape')
        s = float(info['s'])
        common = (raw, TYPE_CODES[dtype], *_dimensions(rows, columns, info.get('field_shape'), self.name))
        if self.progressive:
            return self._call(self._encode, (*common, info['tol'], s, info['mode'] == 'rel', LOSSLESS[info['lossless']]), 'encode')
        threads = info['native_threads'] if info['dev_type'] == 'openmp' else 0
        return self._call(self._encode, (*common, info['tol'], s, info['mode'] == 'rel', threads), 'encode', threads)

    def decode(self, frame, dtype, rows, columns, *, threads=0, target=0, field_shape=None):
        common = (frame, len(frame), TYPE_CODES[dtype], *_dimensions(rows, columns, field_shape, self.name))
        return self._call(self._decode, (*common, target if self.progressive else threads), 'decode', threads)
