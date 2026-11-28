"""APCA prediction and recovery with the original serialized final model."""
import ctypes as C
import secrets

from . import apca_payload
from .native import BufferResult, bind, copy_decoded_values, int_option, library, measure, require_success

FORMAT = 'apca-pickle-zlib'


def options(params):
    unexpected = params.keys() - {'window', 'seed'}
    if unexpected:
        raise ValueError(f"unsupported APCA parameter: {min(unexpected)}")
    window = int_option(params, 'window', 3, 1, 4096)
    seed = int_option(params, 'seed', None, 0, 2**32 - 1) if 'seed' in params else None
    return {'format': FORMAT, 'window': window, 'seed': seed,
            'model_initialization': 'randomstate', 'lossless': False}


class Codec:
    def __init__(self, root):
        lib = library(root, 'apca-native', 'libapca_c.so')
        p, z = C.c_void_p, C.c_size_t
        self.initialize = bind(lib, 'apca_initial_weights', [C.c_uint32, p, z], None)
        self.apply = bind(lib, 'apca_apply', [p, z, p, z, C.POINTER(C.c_double), C.POINTER(C.c_int),
                                                    C.c_uint32, C.c_int, p])

    def encode(self, values, rows, info):
        width = info['window']
        if info['seed'] is None:
            info['seed'] = secrets.randbits(32)
        seed = info['seed']

        def initialize():
            model = (C.c_double * width)()
            self.initialize(seed, model, width)
            return model

        model, initialization = measure(initialize)
        model_bytes = C.sizeof(model)
        rng_bytes = 624 * C.sizeof(C.c_uint32)

        def encode():
            deltas = (C.c_double * rows)()
            bias, scalar = C.c_double(), C.c_int()
            require_success(self.apply(values, rows, model, width, C.byref(bias), C.byref(scalar), seed, 0, deltas),
                            'APCA encode')
            return apca_payload.encode(list(deltas), model, bias.value, scalar_bias=bool(scalar.value))

        frame, timing = measure(encode)
        details = {'adapter_stages': [('apca_initialize_weights', initialization, 4, model_bytes,
                                       rng_bytes + model_bytes)]}
        return BufferResult(frame, timing, None, details)

    def decode(self, frame, rows, info):
        width = info['window']
        out = (C.c_double * rows)()

        def decode():
            deltas, weights, value, scalar_bias = apca_payload.decode(frame, rows, width)
            model = (C.c_double * width)(*weights)
            residuals = (C.c_double * rows)(*deltas)
            bias, scalar = C.c_double(value), C.c_int(scalar_bias)
            require_success(self.apply(residuals, rows, model, width, C.byref(bias), C.byref(scalar),
                                       info['seed'], 1, out), 'APCA decode')

        _, timing = measure(decode)
        return copy_decoded_values(out, C.sizeof(out), timing, None)
