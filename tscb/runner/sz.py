from __future__ import annotations

import ctypes as C
import math
import struct

from ..inputs.assessment import SourceInputReject
from .native import BufferResult, bind, configured_field_shape, float_option, library, measure, require_success

TYPE_CODES = {dtype: i for i, dtype in enumerate(
    ('float32', 'float64', 'uint8', 'int8', 'uint16', 'int16', 'uint32', 'int32', 'uint64', 'int64'))}
PACK_CODES = dict(zip(TYPE_CODES, 'fdBbHhIiQq'))
MODES = {'ABS': 0, 'REL': 1, 'ABS_AND_REL': 2, 'ABS_OR_REL': 3, 'PSNR': 4}
BOUNDS = {'ABS': ('abs_error_bound',), 'REL': ('rel_error_bound',),
          'ABS_AND_REL': ('abs_error_bound', 'rel_error_bound'),
          'ABS_OR_REL': ('abs_error_bound', 'rel_error_bound'), 'PSNR': ('psnr',),
          'PW_REL': ('pw_rel_error_bound',), 'L2': ('l2_error_bound',)}
OPTION_KEYS = ('mode', *dict.fromkeys(key for keys in BOUNDS.values() for key in keys))


def unpack(dtype, raw):
    return (value for value, in struct.iter_unpack('<' + PACK_CODES[dtype], raw))


def options(codec, params, dtype, raw):
    mode = params.get('mode', 'ABS')
    mode = mode.upper() if isinstance(mode, str) else None
    supported = MODES.keys() | ({'PW_REL'} if codec == 'SZ2' else {'L2'})
    if mode not in supported:
        raise ValueError(f"{codec} mode must be one of {', '.join(sorted(supported))}")
    if mode == 'PW_REL' and dtype not in ('float32', 'float64'):
        raise SourceInputReject('SZ2 PW_REL requires float32 or float64 input')
    active = BOUNDS[mode]
    for key in OPTION_KEYS[1:]:
        if key in params and key not in active:
            raise ValueError(f'{key} does not apply to {mode} mode')
    result = {'mode': mode}
    for key in active:
        default = 0.001 if key == 'abs_error_bound' and mode == 'ABS' else None
        result[key] = float_option(params, key, default, positive=True)

    values = unpack(dtype, raw)
    lo = hi = next(values, None)
    if lo is None:
        raise SourceInputReject(f'{codec} requires a nonempty value array')
    for value in values:
        lo, hi = min(lo, value), max(hi, value)
    if dtype.startswith('float'):
        # NaN can disappear from min/max, while infinities and overflow affect the range.
        if not math.isfinite(hi - lo) or any(not math.isfinite(v) for v in unpack(dtype, raw)):
            raise SourceInputReject(f'{codec} requires finite values with a finite range')
        if dtype == 'float32' and hi - lo > float.fromhex("0x1.fffffep127"):
            raise SourceInputReject(f'{codec} input range exceeds float32')
    elif dtype in ('int64', 'uint64'):
        if codec == 'SZ3' and max(abs(lo), abs(hi)) >= 2**53:
            raise SourceInputReject('SZ3 requires 64-bit integers strictly between -2^53 and 2^53')
        if codec == 'SZ2' and (hi >= 2**63 or hi - lo >= 2**63):
            raise SourceInputReject('SZ2 requires a signed 64-bit range and maximum for 64-bit integers')

    span = hi - lo
    if dtype == 'float32' or (codec == 'SZ3' and dtype in ('int8', 'uint8', 'int16', 'uint16')):
        span, = struct.unpack('<f', struct.pack('<f', span))
    result['value_range'] = span
    if mode in ('ABS', 'REL', 'ABS_AND_REL', 'ABS_OR_REL'):
        absolute, relative = result.get('abs_error_bound'), result.get('rel_error_bound')
        if relative is not None:
            relative *= span
        bound = {'ABS': lambda: absolute, 'REL': lambda: relative,
                 'ABS_AND_REL': lambda: min(absolute, relative),
                 'ABS_OR_REL': lambda: max(absolute, relative)}[mode]()
        if not math.isfinite(bound):
            raise ValueError(f'{codec} error bound exceeds the supported range')
        result['absolute_bound'] = bound
    return result


def quality(raw, restored, dtype, info):
    mode = info['mode']
    bound = info.get('absolute_bound')
    peak, norm, max_relative = 0, 0.0, 0.0
    count = len(raw) // struct.calcsize(PACK_CODES[dtype])
    for x, y in zip(unpack(dtype, raw), unpack(dtype, restored), strict=True):
        error = abs(x - y)
        if not math.isfinite(error):
            raise RuntimeError('SZ produced a nonfinite reconstruction error')
        peak = max(peak, error)
        norm = math.hypot(norm, error)
        if mode == 'PW_REL' and error:
            max_relative = max(max_relative, error / abs(x) if x else math.inf)
    result = {'bitwise_exact': raw == restored, 'compared_values': count,
              'max_abs_error': peak, 'rmse': norm / math.sqrt(count)}
    if bound is not None:
        result.update(error_bound=bound, bound_met=peak <= bound)
    elif mode == 'PW_REL':
        target = info['pw_rel_error_bound']
        result.update(max_pointwise_relative_error=max_relative if math.isfinite(max_relative) else None,
                      bound_met=max_relative <= target)
    elif mode == 'PSNR':
        span = info['value_range']
        psnr = 20 * (math.log10(span) - math.log10(result['rmse'])) if span and norm else None
        result.update(psnr=psnr, bound_met=not norm or psnr is not None and psnr >= info['psnr'])
    elif mode == 'L2':
        result.update(l2_error=norm, bound_met=norm <= info['l2_error_bound'])
    return result


class Codec:
    name = None
    special_modes = {}

    def __init__(self, root):
        name = self.name.lower()
        lib = library(root, name + '-native', f'libtscb_{name}.so')
        self.lib = lib
        common = [C.c_char_p, C.c_size_t, C.c_int, C.c_size_t, C.c_size_t, C.c_size_t]
        output = [C.POINTER(C.c_void_p), C.POINTER(C.c_size_t)]
        self._encode = bind(lib, name + '_encode', common + [C.c_int] + [C.c_double] * 3 + output)
        self._decode = bind(lib, name + '_decode', common + output)
        self._free = bind(lib, name + '_free', [C.c_void_p], None)

    def _apply(self, fn, raw, dtype, rows, cols, field_shape, direction, *args):
        if field_shape is not None:
            shape = tuple(configured_field_shape({'field_shape': field_shape}, rows, cols, self.name))
        else:
            shape = (rows,) if cols == 1 else (rows, cols)
        dims = (0,) * (3 - len(shape)) + shape
        out, used = C.c_void_p(), C.c_size_t()
        try:
            rc, timing = measure(fn, raw, len(raw), TYPE_CODES[dtype], *dims, *args,
                                 C.byref(out), C.byref(used))
            require_success(rc, f'{self.name} {direction}')
            data, copied = measure(C.string_at, out, used.value)
            stage = 'copy_decoded_values' if direction == 'decode' else 'sz_copy_payload'
            return BufferResult(data, timing, used.value,
                                {'adapter_stages': ((stage, copied, used.value, used.value, used.value),)})
        finally:
            self._free(out)

    def encode(self, raw, dtype, rows, cols, info):
        mode = info['mode']
        special = next((info[k] for k in ('psnr', 'pw_rel_error_bound', 'l2_error_bound') if k in info), 0.)
        return self._apply(self._encode, raw, dtype, rows, cols, info.get('field_shape'), 'encode',
                           (MODES | self.special_modes)[mode], info.get('abs_error_bound', 0.),
                           info.get('rel_error_bound', 0.), special)

    def decode(self, payload, dtype, rows, cols, *, field_shape=None):
        return self._apply(self._decode, payload, dtype, rows, cols, field_shape, 'decode')
