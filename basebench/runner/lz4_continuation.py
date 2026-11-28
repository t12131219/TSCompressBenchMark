from contextlib import contextmanager
import ctypes as C
import struct
from dataclasses import dataclass

from basebench.metrics.stages import adapter_stage

from .native import Timing, bind, int_option, library, measure

HEADER = struct.Struct('<4sB3xII')
ENTRY = struct.Struct('<II')
HISTORY_BYTES = 65536


def options(params, size):
    unknown = params.keys() - {'operation', 'variant', 'prefix_bytes', 'block_bytes', 'level', 'acceleration', 'serialization'}
    if unknown:
        raise ValueError(f'unsupported LZ4 continuation parameters: {sorted(unknown)}')
    mode = params.get('variant', 'fast')
    if mode not in ('fast', 'hc'):
        raise ValueError('LZ4 continuation variant must be fast or hc')
    prefix = int_option(params, 'prefix_bytes', 16384, 1, 65536)
    block = int_option(params, 'block_bytes', 16384, 1, 65536)
    if size <= prefix:
        raise ValueError('LZ4 continuation needs input after its dictionary prefix')
    if mode == 'hc' and 'acceleration' in params:
        raise ValueError('LZ4 acceleration applies to the fast variant')
    return {'operation': 'continuation', 'native_format': 'L4C1', 'variant': mode,
            'level': int_option(params, 'level', 9, 1, 12) if mode == 'hc' else int_option(params, 'level', 0, 0, 0),
            'acceleration': int_option(params, 'acceleration', 1, 1, 65537),
            'prefix_bytes': prefix, 'block_bytes': block, 'native_threads': 1}


def index(frame, size):
    if len(frame) < HEADER.size:
        raise ValueError('truncated L4C1 header')
    magic, mode, count, prefix = HEADER.unpack_from(frame)
    if magic != b'L4C1' or mode not in (0, 1) or frame[5:8] != bytes(3) or not 0 < prefix <= 65536 or not count:
        raise ValueError('invalid L4C1 header')
    prefix_start = HEADER.size + count * ENTRY.size
    payload = prefix_start + prefix
    if payload >= len(frame):
        raise ValueError('truncated L4C1 directory or dictionary')
    offset, restored = payload, prefix
    blocks = []
    for entry in range(HEADER.size, prefix_start, ENTRY.size):
        raw_size, encoded_size = ENTRY.unpack_from(frame, entry)
        if not 0 < raw_size <= 65536 or not 0 < encoded_size <= len(frame) - offset or raw_size > size - restored:
            raise ValueError('invalid L4C1 block lengths')
        blocks.append((offset, encoded_size, raw_size))
        offset += encoded_size
        restored += raw_size
    if offset != len(frame) or restored != size:
        raise ValueError('L4C1 frame sizes do not match its directory')
    return mode, memoryview(frame)[prefix_start:payload], blocks


@dataclass(frozen=True)
class Stage:
    name: str
    timing: Timing
    source: int
    produced: int
    allocated: int
    copied: int
    framing: bool = False
    calls: int = 1


def stages(rounds, direction):
    for samples in zip(*rounds):
        step = samples[-1]
        record = adapter_stage(step.name, direction, (
            (s.timing.wall_ns, s.timing.cpu_ns, s.source, s.produced, s.allocated) for s in samples
        ), copied_bytes=step.copied, in_place=False)
        record['calls'] = sum(s.calls for s in samples)
        for sample, measured in zip(record['samples'], samples):
            sample['calls'] = measured.calls
        if step.framing:
            record['scope'] = 'framing'
        yield record


def total(samples):
    return Timing(sum(t.wall_ns for t in samples), sum(t.cpu_ns for t in samples))


def address(data):
    return C.cast(C.c_char_p(data), C.c_void_p).value


def pack(mode, prefix, sizes, payload):
    header = HEADER.pack(b'L4C1', mode, len(payload), len(prefix))
    entries = bytearray(len(sizes) * ENTRY.size)
    for i, pair in enumerate(sizes):
        ENTRY.pack_into(entries, i * ENTRY.size, *pair)
    return b''.join([header, entries, prefix, *payload])


class Codec:
    def __init__(self, root):
        lib = library(root, 'lzbench-native', 'libbasebench_lzbench.so')
        p, i = C.c_void_p, C.c_int
        self._open = bind(lib, 'bb_lz4_continuation_open', [p, i, i, i], p)
        self._close = bind(lib, 'bb_lz4_continuation_close', [p, i], None)
        self._bound = bind(lib, 'LZ4_compressBound', [i])
        self._encode = bind(lib, 'bb_lz4_continuation_encode', [p, i, p, i, p, i, i])
        self._save = bind(lib, 'bb_lz4_continuation_save', [p, i, p, i])
        self._decode = bind(lib, 'bb_lz4_continuation_decode', [p, i, p, i, p, i])

    @contextmanager
    def context(self, prefix, mode, level):
        stream, initialized = measure(self._open, prefix, len(prefix), mode, level)
        if not stream:
            raise RuntimeError('LZ4 continuation initialization failed')
        try:
            yield stream, initialized
        finally:
            self._close(stream, mode)

    def encode(self, values, info):
        mode = int(info['variant'] == 'hc')
        prefix, extracted = measure(lambda: values[:info['prefix_bytes']])
        offsets = range(len(prefix), len(values), info['block_bytes'])
        capacity = self._bound(min(info['block_bytes'], len(values) - len(prefix)))
        out, allocated = measure(C.create_string_buffer, capacity)
        history_count = min(len(offsets) - 1, 2)
        history, history_alloc = measure(lambda: [C.create_string_buffer(HISTORY_BYTES) for _ in range(history_count)])
        sizes, payload, encodes, copies, saves = [], [], [], [], []
        copied_history = 0
        origin = address(values)
        with self.context(prefix, mode, info['level']) as (stream, initialized):
            for block, at in enumerate(offsets):
                size = min(info['block_bytes'], len(values) - at)
                count, timing = measure(self._encode, stream, mode, origin + at, size, out,
                                        capacity, info['acceleration'])
                if count <= 0:
                    raise RuntimeError('LZ4 continuation encode failed')
                encodes.append(timing)
                if block + 1 < len(offsets):
                    saved, timing = measure(self._save, stream, mode, history[block % history_count], HISTORY_BYTES)
                    copied_history += saved
                    saves.append(timing)
                wire, timing = measure(C.string_at, out, count)
                copies.append(timing)
                sizes.append((size, count))
                payload.append(wire)
        encoded = sum(map(len, payload))
        frame, packed = measure(pack, mode, prefix, sizes, payload)
        steps = [Stage('lz4_dictionary_initialize', total([extracted, initialized]), len(prefix), len(prefix),
                       len(prefix), len(prefix))]
        if saves:
            steps.append(Stage('lz4_history_save', total([history_alloc, *saves]), copied_history, copied_history,
                               history_count * HISTORY_BYTES, copied_history, calls=len(saves)))
        steps.extend((Stage('lz4_collect_payload', total([allocated, *copies]), encoded, encoded,
                            capacity + encoded, encoded, calls=len(copies)),
                      Stage('lz4_continuation_frame', packed, encoded + len(prefix), len(frame),
                            len(frame) + HEADER.size + len(sizes) * ENTRY.size, len(frame), True)))
        return frame, total(encodes), steps, encoded

    def decode(self, frame, size):
        (_, prefix, blocks), unpacked = measure(index, frame, size)
        origin, prefix_size = address(frame), len(prefix)

        def restore_dictionary():
            out = C.create_string_buffer(size)
            C.memmove(out, origin + HEADER.size + len(blocks) * ENTRY.size, prefix_size)
            return out

        out, initialized = measure(restore_dictionary)
        decodes = []
        start, offset = C.addressof(out), prefix_size
        for at, encoded_size, raw_size in blocks:
            history_size = min(offset, HISTORY_BYTES)
            count, timing = measure(self._decode, origin + at, encoded_size, start + offset, raw_size,
                                    start + offset - history_size, history_size)
            if count != raw_size:
                raise RuntimeError('LZ4 continuation decoded an unexpected block length')
            decodes.append(timing)
            offset += count
        restored, copied = measure(C.string_at, out, size)
        return restored, total(decodes), [
            Stage('lz4_continuation_frame', unpacked, len(frame), len(frame) - HEADER.size - len(blocks) * ENTRY.size,
                  0, 0, True),
            Stage('lz4_dictionary_restore', initialized, prefix_size, prefix_size, size, prefix_size),
            Stage('lz4_copy_restored_values', copied, size, size, size, size),
        ], len(blocks)
