"""APCA pickle/zlib payload for a binary64 model, without importing NumPy."""
from io import BytesIO
from itertools import islice
import pickle
import struct
import zlib


class _Dtype:
    def __init__(self, name, align=False, copy=True):
        if name != 'f8':
            raise ValueError('APCA requires binary64 model weights')
        self.order = '<'

    def __reduce__(self):
        return type(self), ('f8', False, True), (3, self.order, None, None, None, -1, -1, 0)

    def __setstate__(self, state):
        version, order, *_ = state
        if version != 3 or order not in ('<', '>'):
            raise ValueError('invalid APCA model dtype')
        self.order = order


class _Array:
    def __reduce__(self):
        return _reconstruct, (type(self), (0,), b'b'), (1, (self.size,), self.dtype, False, self.data)

    def __setstate__(self, state):
        version, shape, self.dtype, _, self.data = state
        if version != 1 or len(shape) != 1 or len(self.data) != shape[0] * 8:
            raise ValueError('invalid APCA weight array')
        self.size = shape[0]


def _reconstruct(cls, shape, kind):
    return cls()


class _Scalar:
    def __init__(self, dtype, data):
        self.dtype = dtype
        self.data = data

    def __reduce__(self):
        return type(self), (self.dtype, self.data)


_GLOBALS = {
    _Dtype: ('numpy', 'dtype'),
    _Array: ('numpy', 'ndarray'),
    _reconstruct: ('numpy.core.multiarray', '_reconstruct'),
    _Scalar: ('numpy.core.multiarray', 'scalar'),
}
_READ_GLOBALS = {name: obj for obj, name in _GLOBALS.items()}


class _ModelPickler(pickle._Pickler):
    def _batch_appends(self, items):
        # The C pickler batches a list with multiple elements even when its
        # last batch contains only one element.
        if len(items) == 1:
            self.save(items[0])
            self.write(pickle.APPEND)
            return
        entries = iter(items)
        while batch := list(islice(entries, 1000)):
            self.write(pickle.MARK)
            for value in batch:
                self.save(value)
            self.write(pickle.APPENDS)

    def save(self, obj, save_persistent_id=True):
        # Emit the original NumPy global references without installing a module
        # or changing sys.modules. The array and scalar share the same dtype.
        if isinstance(obj, type) or obj is _reconstruct:
            target = _GLOBALS.get(obj)
            if target is not None and id(obj) not in self.memo:
                self.framer.commit_frame()
                self.save(target[0])
                self.save(target[1])
                self.write(pickle.STACK_GLOBAL)
                self.memoize(obj)
                return
        super().save(obj, save_persistent_id)


class _ModelUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        try:
            return _READ_GLOBALS[module, name]
        except KeyError:
            raise pickle.UnpicklingError(f'unexpected APCA payload global: {module}.{name}') from None


def encode(deltas, weights, bias, *, scalar_bias):
    """Serialize a completed model using the reference's protocol and zlib defaults."""
    model = _Array()
    model.size = len(weights)
    model.dtype = _Dtype('f8')
    model.data = struct.pack(f'<{model.size}d', *weights)
    if scalar_bias:
        bias = _Scalar(model.dtype, struct.pack('<d', bias))
    stream = BytesIO()
    _ModelPickler(stream, protocol=4).dump({'deltas': deltas, 'model_weights': model, 'bias': bias})
    return zlib.compress(stream.getvalue())


def decode(frame, rows, window):
    """Read residuals and the final model from a reference payload."""
    payload = _ModelUnpickler(BytesIO(zlib.decompress(frame))).load()
    deltas, model, bias = (payload[k] for k in ('deltas', 'model_weights', 'bias'))
    if len(deltas) != rows or model.size != window:
        raise ValueError('APCA payload does not match the declared rows and window')
    scalar_bias = isinstance(bias, _Scalar)
    if scalar_bias:
        bias, = struct.unpack(bias.dtype.order + 'd', bias.data)
    return deltas, struct.unpack(f'{model.dtype.order}{window}d', model.data), bias, scalar_bias
