from __future__ import annotations

import ctypes as C
import math
import struct

from .native import BufferResult, Timing, bind, float_option, int_option, library, measure, pack_buffer, require_success

CODECS = {"79": "ACD", "85": "Titchy"}
ACD_PAIR_LAYOUTS = {"packed": 0, "morton": 1, "concat": 2, "morton754": 3}
ACD_INT_PAIR_LAYOUTS = {"concat-int": 0, "morton-int": 1}
LENGTH = struct.Struct("<I")
TSTR_MAGIC = b"TSTR\x01"
TSTR_HEADER = struct.Struct("<5sBBHQI")
TSTR_PACKET = struct.Struct("<HI")
TITCHY_SETTINGS = ("bits_per_sample", "samples_per_chunk", "chunks_per_split", "endian", "threshold", "max_active_bytes")
TITCHY_RAW = "raw-sample-bytes"
TITCHY_MAX_CHUNKS = (1 << 32) - 1


class TitchyConfig(C.Structure):
    _fields_ = [("bits_per_sample", C.c_uint8), ("samples_per_chunk", C.c_uint8),
                ("chunks_per_split", C.c_uint16), ("endian", C.c_uint8),
                ("threshold", C.c_double), ("max_active_bytes", C.c_uint64)]


class TitchyPacket(C.Structure):
    _fields_ = [("bytes", C.c_char_p), ("size", C.c_size_t), ("chunks", C.c_size_t)]


def _raw_sample_width(bits, size):
    if not 8 <= bits <= 64 or bits % 8:
        raise ValueError("Titchy raw byte input requires byte-aligned bits_per_sample (8 to 64)")
    width = bits // 8
    if size % width:
        raise ValueError("Titchy raw byte window must contain a whole number of samples")
    return width


def acd_pair_quality(values, restored, dtype):
    fmt = "<q" if dtype == "int64" else "<f"
    errors = []
    nonfinite = 0
    for (x,), (y,) in zip(struct.iter_unpack(fmt, values), struct.iter_unpack(fmt, restored), strict=True):
        if math.isfinite(x) and math.isfinite(y):
            errors.append(abs(x - y))
        else:
            nonfinite += 1
    maximum = max(errors, default=None)
    rmse = (math.sqrt(math.fsum(v * v for v in errors) / len(errors)) if errors else None)
    return {"bitwise_exact": values == restored, "compared_values": len(errors),
            "nonfinite_pairs": nonfinite, "max_abs_error": maximum, "rmse": rmse}


def check_pair_padding(params):
    if params['pair_layout'] in ('concat', 'concat-int') and params.get('pair_bits') == 64:
        raise ValueError('ACD concat with pair_bits=64 discards the first lane; use a smaller pair_bits or supply complete pairs')


def options(selection, params, dtype, values, rows, columns=1, *, raw_bytes=False):
    if selection == "79":
        layout = params.get("pair_layout")
        integer_pair = layout in ACD_INT_PAIR_LAYOUTS
        if layout is None:
            if dtype not in ("int64", "float64") or columns != 1:
                raise ValueError("ACD word input requires one int64 or float64 column")
        elif integer_pair:
            if dtype != "int64" or columns != 2:
                raise ValueError("ACD integer pair layouts require two int64 columns")
        elif layout not in ACD_PAIR_LAYOUTS or dtype != "float32" or columns != 2:
            raise ValueError("ACD float pair_layout must be packed, morton, concat or morton754 and requires two float32 columns")
        variable_width = integer_pair or layout in ("concat", "morton", "morton754")
        pair_bits = int_option(params, "pair_bits", 32, 1, 64) if variable_width else 32
        lossy_pair = integer_pair or layout in ("packed", "morton754") or (
            layout == "concat" and pair_bits != 32 or layout == "morton" and pair_bits < 32)
        result = {"format": "acd-blocks", "native_threads": 1, "lossless": not lossy_pair,
                  "numerical_quality": lossy_pair, "pair_layout": layout,
                  "block_values": int_option(params, "block_values", 512, 1, 1_048_576)}
        if variable_width:
            result["pair_bits"] = pair_bits
        elif "pair_bits" in params:
            raise ValueError("ACD pair_bits requires concat, morton, morton754, concat-int or morton-int")
        return result
    operation = params.get("operation", "batch")
    if operation not in ("batch", "stream", "collect"):
        raise ValueError("Titchy operation must be batch, stream or collect")
    bits = int_option(params, "bits_per_sample", 64, 1, 64)
    if raw_bytes:
        sample_count = rows // _raw_sample_width(bits, rows)
    else:
        if dtype != "uint64":
            raise ValueError("Titchy requires a uint64 value column or a raw byte window")
        sample_count = rows
        if bits < 64 and any(v >> bits for v, in struct.iter_unpack("<Q", values)):
            raise ValueError("Titchy input exceeds bits_per_sample")
    samples_per_chunk = int_option(params, "samples_per_chunk", 4, 1, min(255, 511 // bits))
    if sample_count < 1:
        raise ValueError("Titchy requires at least one sample")
    if sample_count > TITCHY_MAX_CHUNKS * samples_per_chunk:
        raise ValueError("Titchy chunk count exceeds the 32-bit format capacity")
    if operation == "batch" and "chunks_per_packet" in params:
        raise ValueError("Titchy chunks_per_packet is a stream parameter")
    queries = params.get("queries", {})
    if not isinstance(queries, dict) or queries.keys() - {"samples", "bits", "ranges"}:
        raise ValueError("Titchy queries permits samples, bits and ranges")
    if queries and operation == "stream":
        raise ValueError("indexed queries require a TCHY frame")
    if queries:
        for key, limit in (("samples", sample_count), ("bits", sample_count * bits)):
            indices = queries.get(key, [])
            if not isinstance(indices, list) or any(type(i) is not int or not 0 <= i < limit for i in indices):
                raise ValueError(f"Titchy {key} indices are outside the input")
        ranges = queries.get("ranges", [])
        if not isinstance(ranges, list) or any(not isinstance(r, list) or len(r) != 2 or
                any(type(i) is not int for i in r) or not 0 <= r[0] <= sample_count or
                not 0 <= r[1] <= sample_count-r[0] for r in ranges):
            raise ValueError("Titchy ranges must contain [start, length] inside the input")
    return {"queries": queries, "format": "TSTR" if operation == "stream" else "TCHY", "native_threads": 1, "lossless": True,
            "operation": operation, "bits_per_sample": bits,
            **({"input_representation": TITCHY_RAW, "native_samples": sample_count} if raw_bytes else {}),
            **({"chunks_per_packet": int_option(params, "chunks_per_packet", 1, 1, C.c_size_t(-1).value)} if operation != "batch" else {}),
            "samples_per_chunk": samples_per_chunk,
            "chunks_per_split": int_option(params, "chunks_per_split", 1000, 1, 65535),
            "endian": int_option(params, "endian", 0, 0, 1),
            "threshold": float_option(params, "threshold", .25, low=0, high=1),
            "max_active_bytes": int_option(params, "max_active_bytes", (1 << 64) - 1, 0, (1 << 64) - 1)}


class Codec:
    def __init__(self, root, selection):
        self.acd = selection == "79"
        self.name = CODECS[selection]
        p, z = C.c_void_p, C.c_size_t
        if self.acd:
            lib = library(root, "acd-native", "libacd_c.so")
            self._create = bind(lib, "acd_create_ex", [z], p)
            self._destroy = bind(lib, "acd_destroy", [p], None)
            self._bound = bind(lib, "acd_bound_for", [p, z], z)
            self._encode = bind(lib, "acd_c_encode", [p, p, z, p, z, C.POINTER(z)])
            self._decode = bind(lib, "acd_c_decode", [p, p, z, p, z, C.POINTER(z)])
            self._pack = bind(lib, "bb_acd_pack_pairs", [C.c_int, C.c_uint, p, z, p], None)
            self._unpack = bind(lib, "bb_acd_unpack_pairs", [C.c_int, C.c_uint, p, z, p], None)
            self._pack_int = bind(lib, "bb_acd_pack_int_pairs", [C.c_int, C.c_uint, p, z, p], None)
            self._unpack_int = bind(lib, "bb_acd_unpack_int_pairs", [C.c_int, C.c_uint, p, z, p], None)
        else:
            lib = library(root, "titchy-native", "libtitchy_c.so")
            self._bound = bind(lib, "titchy_bound", [z, C.POINTER(TitchyConfig)], z)
            self._encode = bind(lib, "titchy_c_encode", [p, z, C.POINTER(TitchyConfig), p, z, C.POINTER(z)])
            self._decode = bind(lib, "titchy_c_decode", [p, z, p, z, z, C.POINTER(z)])
            self._raw_unpack = bind(lib, "bb_titchy_unpack_raw_samples", [p, p, z, C.c_uint, C.c_int], None)
            self._raw_pack = bind(lib, "bb_titchy_pack_raw_samples", [p, p, z, C.c_uint, C.c_int], None)
            self._range = bind(lib, "titchy_c_range", [p, z, z, z, p, z, z])
            self._reader_open = bind(lib, "bb_titchy_memory_open", [p, z, z, C.POINTER(p)])
            self._reader_close = bind(lib, "bb_titchy_memory_close", [p], None)
            self._reader_sample = bind(lib, "bb_titchy_memory_sample", [p, z, C.POINTER(C.c_uint64)])
            self._reader_bit = bind(lib, "bb_titchy_memory_bit", [p, z, C.POINTER(C.c_uint8)])
            self._reader_range = bind(lib, "bb_titchy_memory_range", [p, z, z, p])
            self._reader_stats = bind(lib, "bb_titchy_memory_stats", [p, C.POINTER(z), C.POINTER(z)], None)
            config, size = C.POINTER(TitchyConfig), C.POINTER(z)
            self._stream_create = bind(lib, "titchy_stream_encoder_create", [config, z, z, C.POINTER(p)])
            self._stream_free = bind(lib, "titchy_stream_encoder_free", [p], None)
            self._stream_write = bind(lib, "titchy_stream_write", [p, p, z, size])
            self._stream_finish = bind(lib, "titchy_stream_finish", [p])
            self._stream_pop = bind(lib, "titchy_stream_pop", [p, p, z, size, size])
            self._stream_open = bind(lib, "titchy_stream_decoder_create", [config, z, C.POINTER(p)])
            self._collect = bind(lib, "titchy_collect_packets", [C.POINTER(TitchyPacket), z, z, config, p, z, size])
            self._stream_close = bind(lib, "titchy_stream_decoder_free", [p], None)
            self._stream_decode = bind(lib, "titchy_stream_decode_packet", [p, p, z, z, p, z, size])

    def _encode_stream(self, values, rows, config, target, *, collect=False):
        context = C.c_void_p()
        require_success(self._stream_create(C.byref(config), target, rows, C.byref(context)), "Titchy stream encoder creation")
        consumed, used, chunks = C.c_size_t(), C.c_size_t(), C.c_size_t()
        capacity = 3 + (127 * config.bits_per_sample * config.samples_per_chunk
                        + min(target, config.chunks_per_split) * (32 + 255) + 7) // 8
        out = C.create_string_buffer(capacity)
        raw = C.cast(values, C.c_void_p).value
        parts, packet_bytes = [], 0
        position = wall = cpu = 0
        first_output_row = first_output_ns = None

        def drain():
            nonlocal wall, cpu, packet_bytes, first_output_row, first_output_ns
            while True:
                rc, elapsed = measure(self._stream_pop, context, out, capacity, C.byref(used), C.byref(chunks))
                require_success(rc, "Titchy stream packet read")
                if not used.value:
                    return
                wall += elapsed.wall_ns
                cpu += elapsed.cpu_ns
                if first_output_row is None:
                    first_output_row, first_output_ns = position, wall
                parts.append((chunks.value, out[:used.value]))
                packet_bytes += used.value

        try:
            while position < rows:
                rc, elapsed = measure(self._stream_write, context, raw + 8 * position, rows - position, C.byref(consumed))
                require_success(rc, "Titchy stream append")
                wall += elapsed.wall_ns
                cpu += elapsed.cpu_ns
                position += consumed.value
                drain()
            rc, finished = measure(self._stream_finish, context)
            require_success(rc, "Titchy stream finish")
            wall += finished.wall_ns
            cpu += finished.cpu_ns
            drain()
        finally:
            self._stream_free(context)
        details = {"packets": len(parts), "packet_payload_bytes": packet_bytes,
                   "first_packet_after_values": first_output_row, "first_packet_codec_ns": first_output_ns,
                   "finish_wall_ns": finished.wall_ns, "finish_cpu_ns": finished.cpu_ns}
        if collect:
            collected = self.collect_packets(parts, rows, config)
            frame = collected.data
            details["adapter_stages"] = [("titchy_collect_packets", collected.timing, packet_bytes,
                                          len(frame), collected.buffer_bytes)]
        else:
            frame = TSTR_HEADER.pack(TSTR_MAGIC, config.bits_per_sample, config.samples_per_chunk,
                                     config.chunks_per_split, rows, len(parts)) + b"".join(
                                         TSTR_PACKET.pack(chunks, len(data)) + data for chunks, data in parts)
            details.update(first_output_after_values=first_output_row, first_output_codec_ns=first_output_ns)
        details["native_payload_bytes"] = len(frame) if collect else packet_bytes
        return BufferResult(frame, Timing(wall, cpu), capacity, details)

    def collect_packets(self, parts, rows, config):
        def collect():
            descriptors = (TitchyPacket * len(parts))(*(TitchyPacket(data, len(data), chunks) for chunks, data in parts))
            size = self._bound(rows, C.byref(config))
            out, count = C.create_string_buffer(size), C.c_size_t()
            require_success(self._collect(descriptors, len(parts), rows, C.byref(config), out, size, C.byref(count)),
                            "Titchy packet collection")
            return out[:count.value], size + C.sizeof(descriptors) + count.value

        (frame, peak), timing = measure(collect)
        return BufferResult(frame, timing, peak)

    def _decode_stream(self, frame, rows):
        if len(frame) < TSTR_HEADER.size:
            raise ValueError("Titchy transport header is incomplete")
        magic, bits, chunk, split, declared, packets = TSTR_HEADER.unpack_from(frame)
        if magic != TSTR_MAGIC or declared != rows or rows <= 0 or not chunk or not packets:
            raise ValueError("Titchy transport header disagrees with the window")
        config = TitchyConfig(bits, chunk, split, 0, .25, (1 << 64) - 1)
        capacity = rows + (-rows) % chunk
        out = (C.c_uint64 * capacity)()
        context, written = C.c_void_p(), C.c_size_t()
        require_success(self._stream_open(C.byref(config), capacity, C.byref(context)), "Titchy stream decoder creation")
        offset, position = TSTR_HEADER.size, 0
        wall = cpu = 0
        try:
            for _ in range(packets):
                if offset + TSTR_PACKET.size > len(frame):
                    raise ValueError("Titchy packet directory is incomplete")
                chunks, length = TSTR_PACKET.unpack_from(frame, offset)
                offset += TSTR_PACKET.size
                if offset + length > len(frame):
                    raise ValueError("Titchy packet is incomplete")
                payload = frame[offset:offset + length]
                rc, elapsed = measure(self._stream_decode, context, payload, length, chunks,
                                      C.byref(out, 8 * position), capacity - position, C.byref(written))
                require_success(rc, "Titchy packet decode")
                position += written.value
                offset += length
                wall += elapsed.wall_ns
                cpu += elapsed.cpu_ns
        finally:
            self._stream_close(context)
        if offset != len(frame) or position != capacity:
            raise ValueError("Titchy packet directory does not describe the entire frame")
        return out, Timing(wall, cpu)

    def _unpack_raw(self, values, count, width, endian):
        samples = (C.c_uint64 * count)()
        self._raw_unpack(values, samples, count, width, endian)
        return samples

    def _pack_raw(self, samples, count, width, endian):
        output = C.create_string_buffer(count * width)
        self._raw_pack(samples, output, count, width, endian)
        return output.raw

    def encode(self, values, rows, info):
        if not self.acd:
            config = TitchyConfig(*(info[k] for k in TITCHY_SETTINGS))
            raw_bytes = info.get("input_representation") == TITCHY_RAW
            count = info["native_samples"] if raw_bytes else rows
            if raw_bytes:
                samples, converted = measure(self._unpack_raw, values, count, config.bits_per_sample // 8, config.endian)
            else:
                samples = values
            if info["operation"] in ("stream", "collect"):
                result = self._encode_stream(samples, count, config, info["chunks_per_packet"],
                                             collect=info["operation"] == "collect")
            else:
                result = pack_buffer(self._bound(count, C.byref(config)), "Titchy encode", self._encode,
                                     samples, count, C.byref(config))
            if raw_bytes:
                size = C.sizeof(samples)
                options = dict(result.options or {}, adapter_stages=[
                    ("titchy_unpack_raw_samples", converted, len(values), size, size),
                    *(result.options or {}).get("adapter_stages", ())])
                return BufferResult(result.data, result.timing, result.buffer_bytes, options)
            return result
        adapter = []
        layout = info.get("pair_layout")
        if layout:
            def pack():
                words = (C.c_uint64 * rows)()
                if layout in ACD_INT_PAIR_LAYOUTS:
                    self._pack_int(ACD_INT_PAIR_LAYOUTS[layout], info["pair_bits"], values, rows, words)
                else:
                    self._pack(ACD_PAIR_LAYOUTS[layout], info.get("pair_bits", 32), values, rows, words)
                return words

            packed, timing = measure(pack)
            address = C.addressof(packed)
            adapter.append(("acd_" + layout + "_pair", timing, len(values), C.sizeof(packed), C.sizeof(packed)))
        else:
            address = C.cast(C.c_char_p(values), C.c_void_p).value
        block_size = info["block_values"]
        context = self._create(min(rows, block_size))
        if not context:
            raise RuntimeError("cannot allocate ACD context")
        pieces, blocks = [], []
        wall = cpu = capacity = payload_bytes = 0
        try:
            for offset in range(0, rows, block_size):
                n = min(rows - offset, block_size)
                buffer = C.create_string_buffer(self._bound(context, n))
                used = C.c_size_t()
                rc, timing = measure(self._encode, context, address + 8 * offset, n,
                                     buffer, C.sizeof(buffer), C.byref(used))
                if rc == -4:
                    raise ValueError(f"ACD block starting at window row {offset} exceeds the 255-byte segment directory; reduce block_values")
                require_success(rc, "ACD encode")
                size = used.value
                payload = buffer[:size]
                pieces.extend((LENGTH.pack(size), payload))
                blocks.append({"rows": n, "native_bytes": size, "segments": struct.unpack_from(">Q", payload, 1)[0]})
                wall += timing.wall_ns
                cpu += timing.cpu_ns
                payload_bytes += size
                capacity = max(capacity, C.sizeof(buffer))
        finally:
            self._destroy(context)
        return BufferResult(b"".join(pieces), Timing(wall, cpu), capacity,
                            {"native_payload_bytes": payload_bytes, "acd_blocks": blocks,
                             "adapter_stages": adapter})

    def decode(self, frame, rows, info):
        if not self.acd and info.get("input_representation") == TITCHY_RAW:
            if frame.startswith(TSTR_MAGIC) and len(frame) >= TSTR_HEADER.size:
                width = _raw_sample_width(TSTR_HEADER.unpack_from(frame)[1], rows)
                count = rows // width
                endian = info.get("endian")
                if type(endian) is not int or endian not in (0, 1):
                    raise ValueError("Titchy raw stream recovery requires a byte order")
                samples, timing = self._decode_stream(frame, count)
            elif frame.startswith(b"TCHY\x02") and len(frame) >= 8:
                width = _raw_sample_width(frame[5], rows)
                count, endian = rows // width, frame[7]
                samples, timing = self._decode_samples(frame, count)
            else:
                raise ValueError("Titchy raw byte recovery requires a TCHY or TSTR frame")
            data, converted = measure(self._pack_raw, samples, count, width, endian)
            size = C.sizeof(samples)
            return BufferResult(data, timing, size, {"adapter_stages": [
                ("titchy_pack_raw_samples", converted, count * 8, rows, 2 * rows)]})
        if not self.acd:
            out, timing = (self._decode_stream(frame, rows) if frame.startswith(TSTR_MAGIC) else
                           self._decode_samples(frame, rows))
            return BufferResult(C.string_at(out, rows * 8), timing, C.sizeof(out))
        out, count = (C.c_uint64 * rows)(), C.c_size_t()
        block_size = info["block_values"]
        context = self._create(min(rows, block_size))
        if not context:
            raise RuntimeError("cannot allocate ACD context")
        pos = wall = cpu = 0
        try:
            for offset in range(0, rows, block_size):
                n = min(rows - offset, block_size)
                if pos + LENGTH.size > len(frame):
                    raise ValueError("incomplete ACD block directory")
                size, = LENGTH.unpack_from(frame, pos)
                pos += LENGTH.size
                block = frame[pos:pos + size]
                pos += size
                if not size or len(block) != size:
                    raise ValueError("incomplete ACD native block")
                rc, timing = measure(self._decode, context, block, size, C.byref(out, offset * 8), n, C.byref(count))
                require_success(rc, "ACD decode")
                if count.value != n:
                    raise ValueError("ACD block row count differs")
                wall += timing.wall_ns
                cpu += timing.cpu_ns
        finally:
            self._destroy(context)
        if pos != len(frame):
            raise ValueError("unexpected bytes after ACD blocks")
        layout = info.get("pair_layout")
        if layout:
            integer_pair = layout in ACD_INT_PAIR_LAYOUTS
            bits = int_option(info, "pair_bits", 32, 1, 64)
            result_bytes = rows * (16 if integer_pair else 8)

            def unpack():
                lanes = C.create_string_buffer(result_bytes)
                if integer_pair:
                    self._unpack_int(ACD_INT_PAIR_LAYOUTS[layout], bits, out, rows, lanes)
                else:
                    self._unpack(ACD_PAIR_LAYOUTS[layout], bits, out, rows, lanes)
                return lanes.raw

            data, timing = measure(unpack)
            return BufferResult(data, Timing(wall, cpu), C.sizeof(out), {"adapter_stages": [
                ("acd_" + layout + "_inverse_pair", timing, rows * 8, result_bytes, 2 * result_bytes)]})
        return BufferResult(C.string_at(out, rows * 8), Timing(wall, cpu), C.sizeof(out))

    def _decode_samples(self, frame, rows):
        out, count = (C.c_uint64 * rows)(), C.c_size_t()
        rc, timing = measure(self._decode, frame, len(frame), out, rows, rows, C.byref(count))
        require_success(rc, "Titchy decode")
        if count.value != rows:
            raise ValueError("Titchy frame sample count differs")
        return out, timing

    def query(self, frame, rows, info, values):
        queries = info["queries"]
        bits = info["bits_per_sample"]
        count = info.get("native_samples", rows)
        if info.get("input_representation") == TITCHY_RAW:
            width, order = bits // 8, "big" if info["endian"] else "little"

            def expected(index):
                offset = index * width
                return int.from_bytes(values[offset:offset + width], order)
        else:
            def expected(index):
                return struct.unpack_from("<Q", values, index * 8)[0]

        raw = C.create_string_buffer(frame, len(frame))
        reader, used, calls = C.c_void_p(), C.c_size_t(), C.c_size_t()
        rc, timing = measure(self._reader_open, raw, len(frame), count, C.byref(reader))
        require_success(rc, "Titchy indexed reader creation")
        def observation(timing):
            self._reader_stats(reader, C.byref(used), C.byref(calls))
            return {"wall_ns": timing.wall_ns, "cpu_ns": timing.cpu_ns, "read_bytes": used.value, "read_calls": calls.value}
        report = {"open": observation(timing), "samples": [], "bits": [], "ranges": []}
        try:
            for i in queries.get("samples", []):
                sample = C.c_uint64()
                rc, timing = measure(self._reader_sample, reader, i, C.byref(sample))
                require_success(rc, "Titchy sample query")
                if sample.value != expected(i):
                    raise RuntimeError("Titchy query differs from input")
                report["samples"].append({"index": i, "value": sample.value, **observation(timing)})
            for i in queries.get("bits", []):
                bit = C.c_uint8()
                rc, timing = measure(self._reader_bit, reader, i, C.byref(bit))
                require_success(rc, "Titchy bit query")
                if bit.value != ((expected(i//bits) >> (bits - 1 - i % bits)) & 1):
                    raise RuntimeError("Titchy bit query differs from input")
                report["bits"].append({"index": i, "value": bit.value, **observation(timing)})
            for start, length in queries.get("ranges", []):
                out = (C.c_uint64 * length)()
                rc, timing = measure(self._reader_range, reader, start, length, out)
                require_success(rc, "Titchy range query")
                if any(sample != expected(start + i) for i, sample in enumerate(out)):
                    raise RuntimeError("Titchy range query differs from input")
                report["ranges"].append({"start": start, "length": length, **observation(timing)})
        finally:
            self._reader_close(reader)
        return report

    def range(self, frame, rows, start, length):
        out = (C.c_uint64 * length)()
        require_success(self._range(frame, len(frame), start, length, out, length, rows), "Titchy range decode")
        return C.string_at(out, C.sizeof(out))
