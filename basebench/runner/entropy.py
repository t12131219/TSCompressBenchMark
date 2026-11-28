from __future__ import annotations
from contextlib import contextmanager
import ctypes as C
from dataclasses import dataclass
from pathlib import Path
import struct
from ..inputs.assessment import ReadError, SourceInputReject
from ..metrics.stages import adapter_stage
from .native import Timing, bind, int_option, library, measure, require_success

CODECS = {"28": (1, "FSE"), "29": (2, "Huff"), "30": (3, "ZLIBH")}
FSE_U16 = 4
FSE_U16_MAX_SYMBOL = 286
BLOCK = 32768
ENTRY = struct.Struct("<BII")


def options(selection, params, values, dtype=None):
    operation = params.get("operation", "table" if "model" in params else "block")
    if operation == "symbols16":
        if selection != "28":
            raise ValueError("symbols16 is available only for FSE")
        if dtype != "uint16":
            raise SourceInputReject("FSE symbols16 requires one uint16 value column")
        if params.keys() - {"operation", "max_symbol", "table_log"}:
            raise ValueError("unsupported FSE symbols16 parameter")
        maximum = int_option(params, "max_symbol", FSE_U16_MAX_SYMBOL, 0, FSE_U16_MAX_SYMBOL)
        log = int_option(params, "table_log", 0, 0, 13)
        if any(value > (maximum or FSE_U16_MAX_SYMBOL) for value, in struct.iter_unpack("<H", values)):
            raise SourceInputReject("input uint16 symbol exceeds max_symbol")
        return {"block_bytes": BLOCK, "frame": "FEC1", "operation": operation, "max_symbol": maximum,
                "table_log": log, "native_algorithm": FSE_U16}
    if operation not in ("block", "table") or operation == "table" and selection == "30":
        raise ValueError("unsupported native entropy operation")
    if params.keys() - {"operation", "max_symbol", "table_log", "model", "serialization", "huffman_streams"}:
        raise ValueError("unknown native entropy parameter")
    if operation == "table":
        if "model" not in params or params.keys() & {"max_symbol", "table_log", "huffman_streams"}:
            raise ValueError("table operation requires a trained model; set entropy options during training")
        return {"block_bytes": BLOCK, "frame": "ETB1", "operation": operation, "model": params["model"]}
    if "model" in params:
        raise ValueError("a table model requires the table operation")
    if selection == "30" and params.keys() & {"max_symbol", "table_log"}:
        raise ValueError("ZLIBH does not accept max_symbol or table_log")
    maximum = int_option(params, "max_symbol", 255, 0, 255)
    log = int_option(params, "table_log", 0, 0, 12)
    if 0 < maximum < 255 and max(values) > maximum:
        raise SourceInputReject("input byte exceeds max_symbol")
    info = {"block_bytes": BLOCK, "frame": "FEC1", "operation": operation, "max_symbol": maximum, "table_log": log}
    if selection == "29":
        streams = int_option(params, "huffman_streams", 4, 1, 4)
        if streams not in (1, 4):
            raise ValueError("Huff block encoding requires 1 or 4 streams")
        info["huffman_streams"] = streams
    elif "huffman_streams" in params:
        raise ValueError("huffman_streams applies to Huff")
    return info


class Buffer(C.Structure):
    _fields_ = [("data", C.c_void_p), ("size", C.c_size_t)]


class OwnedFrame(C.Structure):
    _fields_ = [*Buffer._fields_, ('owner', C.c_void_p)]


class NativeTime(C.Structure):
    _fields_ = [('wall_ns', C.c_uint64), ('cpu_ns', C.c_uint64)]


class FrameMeasurement(C.Structure):
    _fields_ = [('codec', NativeTime), ('framing', NativeTime), ('initialize', NativeTime),
                ('layout', NativeTime), ('payload_bytes', C.c_size_t), ('capacity', C.c_size_t),
                ('blocks', C.c_size_t), ('layout_bytes', C.c_size_t), ('layout_calls', C.c_size_t)]


class TrainingMeasurement(C.Structure):
    _fields_ = [('fit', NativeTime), ('serialize', NativeTime), ('capacity', C.c_size_t)]


def frame_stages(direction, rounds):
    def measurements(index, source, output, capacity):
        for sample, copied, size, _ in rounds:
            timing = (sample.initialize, sample.framing, copied)[index]
            yield timing.wall_ns, timing.cpu_ns, source(sample, size), output(sample, size), capacity(sample, size)

    sample, _, size, algorithm = rounds[-1]
    yield adapter_stage('entropy_context_initialize', direction,
                        measurements(0, lambda *_: None, lambda *_: None, lambda *_: None))
    forward = direction == 'forward'
    frame_size = lambda m, _: 24 + 13*m.blocks + m.payload_bytes
    payload_size = lambda m, _: m.payload_bytes
    framing = adapter_stage('entropy_frame', direction,
                            measurements(1, payload_size if forward else frame_size,
                                         frame_size if forward else payload_size, lambda m, _: m.capacity),
                            copied_bytes=sample.payload_bytes if forward else 0, in_place=False)
    framing['scope'] = 'framing'
    yield framing
    if sample.layout_calls:
        name = 'entropy_uint16_layout' if algorithm == FSE_U16 else 'entropy_zlibh_lookahead'
        padding = 16 if algorithm == CODECS['30'][0] else 0
        layout = adapter_stage(name, direction, (
            (m.layout.wall_ns, m.layout.cpu_ns, m.layout_bytes, m.layout_bytes + padding*m.layout_calls, 0)
            for m, _, _, _ in rounds), copied_bytes=sample.layout_bytes, in_place=False)
        layout['calls'] = sum(m.layout_calls for m, _, _, _ in rounds)
        for entry, (m, *_) in zip(layout['samples'], rounds):
            entry['calls'] = m.layout_calls
        yield layout
    output_size = lambda m, n: n
    yield adapter_stage('entropy_copy_output', direction, measurements(2, output_size, output_size, output_size),
                        copied_bytes=size, in_place=False)


@dataclass(frozen=True)
class TableRound:
    blocks: int
    payload: int
    allocated: int
    peak: int
    framing: Timing
    copied: Timing
    output: int
    joined: Timing | None


def table_stages(direction, rounds):
    last = rounds[-1]
    forward = direction == 'forward'
    framing = adapter_stage('entropy_table_blocks', direction, (
        (r.framing.wall_ns, r.framing.cpu_ns, r.payload + (0 if forward else r.blocks * ENTRY.size),
         r.payload + (r.blocks * ENTRY.size if forward else 0), r.allocated, r.peak)
        for r in rounds), copied_bytes=0, in_place=False)
    framing['scope'] = 'framing'
    copying = adapter_stage('entropy_copy_output', direction, (
        (r.copied.wall_ns, r.copied.cpu_ns, r.output, r.output, r.output) for r in rounds),
        copied_bytes=last.output, in_place=False)
    for stage in (framing, copying):
        stage['calls'] = sum(r.blocks for r in rounds)
        for sample, r in zip(stage['samples'], rounds):
            sample['calls'] = r.blocks
        yield stage
    if last.joined is not None:
        yield adapter_stage('entropy_join_output', direction, (
            (r.joined.wall_ns, r.joined.cpu_ns, r.output, r.output, r.output) for r in rounds),
            copied_bytes=last.output, in_place=False)


class Entropy:
    def __init__(self, root: Path):
        lib = library(root, "FiniteStateEntropy", "libbasebench_entropy.so")
        P, N, I, U = C.c_void_p, C.c_size_t, C.c_int, C.c_uint
        self._frame = bind(lib, "bb_entropy_frame_apply", [I, I, U, U, U, P, N,
                                                           C.POINTER(OwnedFrame), C.POINTER(FrameMeasurement)])
        self._frame_free = bind(lib, "bb_entropy_frame_free", [P], None)
        self._train = bind(lib, "bb_entropy_table_train", [I, U, U, P, N, C.POINTER(OwnedFrame),
                                                           C.POINTER(TrainingMeasurement)])
        self._table_open = bind(lib, "bb_entropy_table_open", [I, P, N, C.POINTER(P)])
        self._table_accepts = bind(lib, "bb_entropy_table_accepts", [P, P, N])
        self._table_close = bind(lib, "bb_entropy_table_close", [P], None)
        self._table_apply = bind(lib, "bb_entropy_table_apply", [P, I, P, N, C.POINTER(OwnedFrame),
                                                              C.POINTER(FrameMeasurement)])

    def encode(self, selection, data, settings=None):
        info = settings or {"max_symbol": 255, "table_log": 0}
        return self.timed_encode(selection, data, info)[0]

    def _apply_frame(self, algorithm, encode, info, data, stages):
        out, sample = OwnedFrame(), FrameMeasurement()
        status = self._frame(algorithm, int(encode), info.get('max_symbol', 255), info.get('table_log', 0),
                             info.get('huffman_streams', 4), data, len(data), C.byref(out), C.byref(sample))
        require_success(status, 'native entropy operation')
        try:
            result, copied = measure(C.string_at, out.data, out.size)
        finally:
            self._frame_free(out.owner)
        if stages is not None:
            stages.append((sample, copied, len(result), algorithm))
        return result, Timing(sample.codec.wall_ns, sample.codec.cpu_ns)

    def timed_encode(self, selection, data, info, *, stages=None):
        return self._apply_frame(info.get('native_algorithm', CODECS[selection][0]), True, info, data, stages)

    def timed_decode(self, selection, frame, *, stages=None):
        algorithm = FSE_U16 if selection == '28' and frame[:5] == b'FEC1\x04' else CODECS[selection][0]
        return self._apply_frame(algorithm, False, {}, frame, stages)

    def decode(self, selection, frame):
        return self.timed_decode(selection, frame)[0]

    def train(self, selection, data, params, *, stages=None):
        unknown = params.keys() - {"table_log", "huffman_streams"}
        if unknown:
            raise ValueError(f"unknown entropy training parameters: {', '.join(sorted(unknown))}")
        if not 2 <= len(data) <= BLOCK:
            raise ValueError(f"entropy table training requires 2 to {BLOCK} input bytes")
        log = int_option(params, "table_log", 0, 0, 12)
        if selection == "28" and 0 < log < 5:
            raise ValueError("trained FSE table_log must be 0 or 5–12")
        streams = int_option(params, "huffman_streams", 4, 1, 4)
        if streams not in (1, 4) or (selection == "28" and "huffman_streams" in params):
            raise ValueError("huffman_streams must be 1 or 4 and applies to Huff")
        out, sample = OwnedFrame(), TrainingMeasurement()
        rc = self._train(CODECS[selection][0], log, streams, data, len(data), C.byref(out), C.byref(sample))
        if rc == 1:
            raise SourceInputReject('training window and table_log do not produce a serializable native entropy table')
        require_success(rc, 'native entropy training')
        try:
            model, copied = measure(C.string_at, out.data, out.size)
        finally:
            self._frame_free(out.owner)
        if stages is not None:
            stages.append({**adapter_stage('dictionary_serialize', 'forward', [
                (sample.serialize.wall_ns, sample.serialize.cpu_ns, None, len(model), sample.capacity)],
                copied_bytes=0, in_place=False), 'scope': 'native_serialization'})
            stages.append(adapter_stage('dictionary_copy_output', 'forward', [
                (copied.wall_ns, copied.cpu_ns, len(model), len(model), len(model))],
                copied_bytes=len(model), in_place=False))
        return model, Timing(sample.fit.wall_ns, sample.fit.cpu_ns)

    @contextmanager
    def table(self, selection, model):
        ctx = C.c_void_p()
        rc, timing = measure(self._table_open, CODECS[selection][0], model, len(model), C.byref(ctx))
        if rc == 1:
            raise ReadError(f"native entropy table is not a valid {CODECS[selection][1]} ETB1 model")
        require_success(rc, "native entropy table open")
        try:
            yield ctx, timing
        finally:
            self._table_close(ctx)

    def validate_table_input(self, ctx, data):
        if not self._table_accepts(ctx, data, len(data)):
            raise SourceInputReject('input contains a byte symbol absent from the native entropy table')

    def apply_table(self, selection, model, data, encode, *, stages=None):
        parts, pos = [], 0
        wall = cpu = framing_wall = framing_cpu = copy_wall = copy_cpu = 0
        payload = allocated = peak = 0
        ptr = C.cast(C.c_char_p(data), C.c_void_p).value
        with self.table(selection, model) as (ctx, initialized):
            if encode:
                self.validate_table_input(ctx, data)
            while pos < len(data):
                if encode:
                    end = min(pos + BLOCK, len(data))
                else:
                    def block_end():
                        if len(data) - pos < ENTRY.size:
                            raise ValueError("incomplete entropy table block")
                        _, _, size = ENTRY.unpack_from(data, pos)
                        if size > len(data) - pos - ENTRY.size:
                            raise ValueError("incomplete entropy table payload")
                        return pos + ENTRY.size + size
                    end, scanned = measure(block_end)
                    framing_wall += scanned.wall_ns
                    framing_cpu += scanned.cpu_ns
                out, sample = OwnedFrame(), FrameMeasurement()
                rc = self._table_apply(ctx, int(encode), ptr + pos, end - pos, C.byref(out), C.byref(sample))
                require_success(rc, 'native entropy operation')
                try:
                    result, copied = measure(C.string_at, out.data, out.size)
                finally:
                    self._frame_free(out.owner)
                parts.append(result)
                pos = end
                wall += sample.codec.wall_ns
                cpu += sample.codec.cpu_ns
                framing_wall += sample.framing.wall_ns
                framing_cpu += sample.framing.cpu_ns
                copy_wall += copied.wall_ns
                copy_cpu += copied.cpu_ns
                payload += sample.payload_bytes
                allocated += sample.capacity
                peak = max(peak, sample.capacity)
        output, joined = measure(b''.join, parts) if len(parts) > 1 else (parts[0] if parts else b'', None)
        if stages is not None:
            stages.append(TableRound(len(parts), payload, allocated, peak, Timing(framing_wall, framing_cpu),
                                     Timing(copy_wall, copy_cpu), len(output), joined))
        return output, Timing(wall, cpu), initialized


def encode(data: bytes, root: Path, selection: str):
    return Entropy(root).encode(selection, data), CODECS[selection][1]


def decode(frame: bytes, root: Path, selection: str):
    return Entropy(root).decode(selection, frame)
