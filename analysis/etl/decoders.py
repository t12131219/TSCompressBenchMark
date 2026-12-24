"""Readers for the source formats used by the offline ETL."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import posixpath
import re
import struct
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import zlib

import numpy as np


_INTEGER_ROW = re.compile(r'[+-]?[0-9]+(?:,[+-]?[0-9]+)*\Z')
_TSF_WHITESPACE = str.maketrans('', '', ' \t')
_MAT_TYPES = {1: 'i1', 2: 'u1', 3: 'i2', 4: 'u2', 5: 'i4', 6: 'u4',
              7: 'f4', 9: 'f8', 12: 'i8', 13: 'u8'}


def _mat_elements(data, endian):
    at = 0
    while at + 8 <= len(data):
        tag, size = struct.unpack_from(endian + 'II', data, at)
        if tag > 0xffff:
            kind, length = struct.unpack_from(endian + 'HH', data, at)
            if not 1 <= length <= 4:
                raise ValueError('invalid MAT small element')
            yield kind, data[at + 4:at + 4 + length]
            at += 8
        else:
            end = at + 8 + size
            if end > len(data):
                raise ValueError('truncated MAT element')
            yield tag, data[at + 8:end]
            at = end if tag == 15 else (end + 7) & ~7
    if any(data[at:]):
        raise ValueError('truncated MAT tag')


def read_mat_v5(path) -> dict[str, np.ndarray]:
    """Read real dense MATLAB Level-5 numeric arrays, preserving shape and dtype."""
    data = Path(path).read_bytes()
    endian = {b'IM': '<', b'MI': '>'}.get(data[126:128])
    if endian is None:
        raise ValueError('expected a MATLAB Level-5 header')
    arrays = {}

    def visit(payload):
        for kind, element in _mat_elements(payload, endian):
            if kind == 15:
                visit(zlib.decompress(element))
            elif kind == 14:
                fields = iter(_mat_elements(element, endian))
                _, flags = next(fields)
                attribute, = struct.unpack_from(endian + 'I', flags)
                if not 6 <= attribute & 255 <= 15 or attribute & 0x800:
                    continue
                _, dimensions = next(fields)
                _, name = next(fields)
                number_type, values = next(fields)
                shape = np.frombuffer(dimensions, endian + 'i4')
                dtype = endian + _MAT_TYPES[number_type]
                arrays[bytes(name).decode('utf-8')] = np.frombuffer(values, dtype).reshape(shape, order='F')

    visit(memoryview(data)[128:])
    return arrays


def _sign(word, bits):
    return (word ^ (1 << (bits - 1))) - (1 << (bits - 1))


def _steim(data, count, encoding, endian):
    if not count:
        return np.empty(0, dtype=np.int32)
    if len(data) < 64:
        raise ValueError('missing Steim frame')
    words = np.frombuffer(data[:len(data) // 64 * 64], endian + 'u4').reshape(-1, 16)
    x0, xn = (_sign(int(v), 32) for v in words[0, 1:3])
    if count == 1:
        if x0 != xn:
            raise ValueError('Steim reverse integration constant differs from x0')
        return np.array([x0], dtype=np.int32)
    differences = np.empty(count, dtype=np.int64)
    used = 0
    for i, frame in enumerate(words):
        control = int(frame[0])
        for j in range(3 if i == 0 else 1, 16):
            code = (control >> (30 - j * 2)) & 3
            if not code:
                continue
            word = int(frame[j])
            if encoding == 10:
                # Steim-1 byte and halfword packets are ordered in the record byte order.
                size = (1, 2, 4)[code - 1]
                shift = range(0, 32, size * 8) if endian == '<' else range(32 - size * 8, -1, -size * 8)
                bits = size * 8
            elif code == 1:
                bits = 8
                shift = range(0, 32, 8) if endian == '<' else range(24, -1, -8)
            else:
                layout = ({1: (1, 30), 2: (2, 15), 3: (3, 10)} if code == 2 else
                          {0: (5, 6), 1: (6, 5), 2: (7, 4)})
                if word >> 30 not in layout:
                    raise ValueError('invalid Steim-2 packing code')
                n, bits = layout[word >> 30]
                shift = range((n - 1) * bits, -1, -bits)
            for k in shift:
                differences[used] = _sign((word >> k) & ((1 << bits) - 1), bits)
                used += 1
                if used == count:
                    differences[0] = x0  # The first packed difference refers to the preceding record.
                    values = np.cumsum(differences).astype(np.int32)
                    if values[-1] != xn:
                        raise ValueError(f'Steim reverse integration constant differs: {values[-1]} != {xn}')
                    return values
    raise ValueError('Steim frame contains fewer differences than declared samples')


def _seed_header(record):
    for endian in ('>', '<'):
        year, day = struct.unpack_from(endian + 'HH', record, 20)
        if 1900 <= year <= 2200 and 1 <= day <= 366:
            return endian, year, day
    raise ValueError('invalid miniSEED fixed header')


def read_miniseed(path) -> list[dict]:
    """Decode miniSEED 2 integer records with Blockette 1000."""
    result = []
    with Path(path).open('rb') as stream:
        while header := stream.read(48):
            if len(header) != 48:
                raise ValueError('truncated miniSEED fixed header')
            start = stream.tell() - 48
            endian, year, day = _seed_header(header)
            fraction, count, factor, multiplier = struct.unpack_from(endian + 'HHhh', header, 28)
            correction, data_at, offset = struct.unpack_from(endian + 'iHH', header, 40)
            b1000 = None
            rate = None
            micros = 0
            while offset:
                stream.seek(start + offset)
                block = stream.read(8)
                kind, following = struct.unpack_from(endian + 'HH', block)
                if kind == 1000:
                    b1000 = block[4:7]
                elif kind == 100:
                    rate, = struct.unpack_from(endian + 'f', block, 4)
                elif kind == 1001:
                    micros = _sign(block[5], 8)
                if following and following <= offset:
                    raise ValueError('invalid miniSEED blockette offset')
                offset = following
            if b1000 is None:
                raise ValueError('miniSEED record has no Blockette 1000')
            encoding, order, power = b1000
            if not 8 <= power <= 20 or order not in (0, 1) or not 48 <= data_at < 2 ** power:
                raise ValueError('invalid miniSEED record layout')
            stream.seek(start + data_at)
            data = stream.read(2 ** power - data_at)
            if len(data) != 2 ** power - data_at:
                raise ValueError('truncated miniSEED record')
            byte_order = '>' if order else '<'
            if encoding in (10, 11):
                samples = _steim(data, count, encoding, byte_order)
            elif encoding == 3:
                samples = np.frombuffer(data, byte_order + 'i4', count=count).astype(np.int32)
            else:
                raise ValueError(f'unsupported miniSEED encoding {encoding}')
            when = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(
                days=day - 1, hours=header[24], minutes=header[25], seconds=header[26],
                microseconds=fraction * 100 + micros + (0 if header[36] & 2 else correction * 100))
            if rate is None:
                rate = 0.0 if not factor or not multiplier else (
                    (factor if factor > 0 else -1 / factor) *
                    (multiplier if multiplier > 0 else -1 / multiplier))
            epoch = when - datetime(1970, 1, 1, tzinfo=timezone.utc)
            us = (epoch.days * 86400 + epoch.seconds) * 1_000_000 + epoch.microseconds
            names = {k: header[a:b].decode('ascii').strip() for k, a, b in
                     (('sta', 8, 13), ('loc', 13, 15), ('cha', 15, 18), ('net', 18, 20))}
            result.append(dict(**names, start_unix_ms=us // 1000, start_unix_us=us,
                               sampling_rate_hz=float(rate), encoding=encoding, samples=samples))
    return result


def read_wfdb(hea_path) -> dict:
    """Decode interleaved integer WFDB signals and apply per-channel calibration."""
    path = Path(hea_path)
    header = path.read_text().splitlines()
    lines = [line.split() for line in header
             if line.strip() and not line.lstrip().startswith('#')]
    n_sig, rate, n_rows = int(lines[0][1]), float(lines[0][2].split('/')[0]), int(lines[0][3])
    signals = lines[1:1 + n_sig]
    groups = {}
    gains, baselines, names, formats = [], [], [], []
    for i, spec in enumerate(signals):
        fmt = re.fullmatch(r'(212|16)(?:x1)?(?:\+([0-9]+))?', spec[1])
        if not fmt:
            raise ValueError(f'unsupported WFDB format {spec[1]}')
        code, offset = int(fmt[1]), int(fmt[2] or 0)
        groups.setdefault((spec[0], code, offset), []).append(i)
        gain, _, baseline = spec[2].split('/')[0].rstrip(')').partition('(')
        gains.append(float(gain or 0) or 200.0)
        baselines.append(int(baseline or spec[4]))
        names.append(' '.join(spec[8:]) or f'value_{i + 1}')
        formats.append(code)
    adc = np.empty((n_rows, n_sig), dtype=np.int16)
    signal_files = {}
    for (filename, code, offset), columns in groups.items():
        signal_files.setdefault(filename, []).extend(columns)
        data = (path.parent / filename).read_bytes()[offset:]
        count = n_rows * len(columns)
        if code == 16:
            values = np.frombuffer(data, '<i2', count=count)
        else:
            packed = np.frombuffer(data, 'u1')
            values = np.empty(count, dtype=np.int16)
            values[::2] = packed[::3][:len(values[::2])] | ((packed[1::3][:len(values[::2])] & 15).astype('i2') << 8)
            values[1::2] = packed[2::3][:count // 2] | ((packed[1::3][:count // 2] & 240).astype('i2') << 4)
            values[values >= 2048] -= 4096
        adc[:, columns] = values.reshape(n_rows, len(columns))
    physical = (adc.astype(np.float64) - baselines) / gains
    for i, code in enumerate(formats):
        physical[adc[:, i] == (-2048 if code == 212 else -32768), i] = np.nan
    return dict(adc=adc, physical=physical, sampling_rate_hz=rate, channel_names=names, formats=formats,
                signal_files=signal_files, header_lines=len(header))


class TSFSeries:
    """Single-pass iterator with the parsed TSF header available as metadata."""

    def __init__(self, path):
        self.path = Path(path)
        self.metadata = {}
        self.raw_records = 0
        self.parse_errors = 0
        self._iterator = self._read()

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._iterator)

    def _read(self):
        attributes = []
        data = False
        with self.path.open(encoding='cp1252') as stream:
            for ordinal, line in enumerate(stream, 1):
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                if not data:
                    key, *values = line.split()
                    key = key.lower().lstrip('@')
                    if key == 'data':
                        data = True
                    elif key == 'attribute':
                        attributes.append(tuple(values))
                    elif key in ('frequency', 'horizon', 'missing', 'equallength'):
                        self.metadata[key] = (int(values[0]) if key == 'horizon' else
                                              values[0].lower() == 'true' if key in ('missing', 'equallength') else values[0])
                    continue
                self.raw_records += 1
                fields = line.split(':', len(attributes))
                if len(fields) != len(attributes) + 1:
                    self.parse_errors += 1
                    continue
                tags = dict(zip((a[0] for a in attributes), fields[:-1]))
                payload = fields[-1].translate(_TSF_WHITESPACE)
                try:
                    if _INTEGER_ROW.fullmatch(payload):
                        tokens = payload.split(',')
                        signed = '-' in payload
                        if any(len(t) >= 19 for t in tokens):
                            lo, hi = min(map(int, tokens)), max(map(int, tokens))
                            if lo < -(1 << 63) or hi >= (1 << (63 if signed else 64)):
                                raise OverflowError('TSF integer outside the native 64-bit range')
                        values = np.array(tokens, dtype=np.int64 if signed else np.uint64)
                    else:
                        values = np.array(payload.replace('?', 'nan').split(','), dtype='f8')
                except (ValueError, OverflowError):
                    self.parse_errors += 1
                    continue
                start = next((tags[name] for name, kind in attributes if kind == 'date'), None)
                yield tags.get('series_name', fields[0] if attributes else str(ordinal)), start, values


def iter_tsf_series(path):
    return TSFSeries(path)


_X = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'


def _xlsx_elements(archive, name, tag):
    with archive.open(name) as stream:
        stack = []
        for event, elem in ET.iterparse(stream, events=('start', 'end')):
            if event == 'start':
                stack.append(elem)
            else:
                if elem.tag == _X + tag:
                    yield elem
                    stack[-2].remove(elem)
                stack.pop()


def _xlsx_text(elem):
    return ''.join(v.text or '' for v in elem.iter(_X + 't'))


def iter_xlsx_rows(path, max_rows=None):
    """Yield worksheet rows from a path or seekable stream, including interior blank cells."""
    with ZipFile(path) as archive:
        files = set(archive.namelist())
        shared = ([_xlsx_text(e) for e in _xlsx_elements(archive, 'xl/sharedStrings.xml', 'si')]
                  if 'xl/sharedStrings.xml' in files else [])
        if 'xl/workbook.xml' in files and 'xl/_rels/workbook.xml.rels' in files:
            rels = {r.attrib['Id']: r.attrib['Target'] for r in
                    ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))}
            sheets = []
            for sheet in ET.fromstring(archive.read('xl/workbook.xml')).iter(_X + 'sheet'):
                target = rels[sheet.attrib['{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id']]
                sheets.append(target.lstrip('/') if target.startswith('/') else posixpath.normpath('xl/' + target))
        else:
            sheets = sorted(n for n in files if re.fullmatch(r'xl/worksheets/sheet\d+.xml', n))
        n = 0
        for sheet in sheets:
            for elem in _xlsx_elements(archive, sheet, 'row'):
                if max_rows is not None and n >= max_rows:
                    return
                row = []
                for cell in elem.iter(_X + 'c'):
                    ref = re.match(r'[A-Z]+', cell.get('r', ''))
                    col = 0
                    if ref:
                        for ch in ref[0]:
                            col = col * 26 + ord(ch) - 64
                    row.extend([None] * (col - 1 - len(row)))
                    text = cell.findtext(_X + 'v')
                    kind = cell.get('t', 'n')
                    if kind == 's':
                        value = shared[int(text)]
                    elif kind == 'inlineStr':
                        value = _xlsx_text(cell)
                    elif kind == 'n' and text is not None:
                        value = int(text) if re.fullmatch(r'[+-]?\d+', text) else float(text)
                    elif kind == 'b':
                        value = text == '1'
                    else:
                        value = text
                    row.append(value)
                n += 1
                yield row


def read_edf(path):
    """Decode EDF signal records, excluding EDF+ annotation channels."""
    with Path(path).open('rb') as stream:
        fixed = stream.read(256)
        if len(fixed) != 256 or fixed[:8].strip() != b'0':
            raise ValueError('invalid EDF fixed header')
        header_bytes, n_records = int(fixed[184:192]), int(fixed[236:244])
        duration, n_signals = float(fixed[244:252]), int(fixed[252:256])
        headers = stream.read(256 * n_signals)
        if len(headers) != 256 * n_signals or header_bytes < stream.tell() or duration <= 0 or not n_signals:
            raise ValueError('invalid EDF signal header')
        fields = []
        offset = 0
        for width in (16, 80, 8, 8, 8, 8, 8, 80, 8, 32):
            fields.append([headers[i:i + width].decode('latin-1').strip()
                           for i in range(offset, offset + width * n_signals, width)])
            offset += width * n_signals
        samples = list(map(int, fields[8]))
        if min(samples) <= 0:
            raise ValueError('invalid EDF samples per record')
        stream.seek(0, 2)
        record_bytes = 2 * sum(samples)
        actual, remainder = divmod(stream.tell() - header_bytes, record_bytes)
        if remainder or actual < 0 or n_records not in (-1, actual):
            raise ValueError('EDF data length does not match its record layout')
        stream.seek(header_bytes)
        data = np.fromfile(stream, dtype='<i2', count=actual * sum(samples)).reshape(actual, sum(samples))
    day, month, year = map(int, fixed[168:176].split(b'.'))
    hour, minute, second = map(int, fixed[176:184].split(b'.'))
    start = datetime(year + (1900 if year >= 85 else 2000), month, day,
                     hour, minute, second, tzinfo=timezone.utc)
    channels = []
    at = 0
    for i, count in enumerate(samples):
        begin, at = at, at + count
        name = fields[0][i]
        if name == 'EDF Annotations':
            continue
        phys_min, phys_max = float(fields[3][i]), float(fields[4][i])
        dig_min, dig_max = int(fields[5][i]), int(fields[6][i])
        if dig_max <= dig_min:
            raise ValueError(f'invalid EDF digital range for {name}')
        adc = np.ascontiguousarray(data[:, begin:at], dtype=np.int16).ravel()
        physical = (adc.astype('f8') - dig_min) * ((phys_max - phys_min) / (dig_max - dig_min)) + phys_min
        channels.append(dict(name=name, rate_hz=count / duration, adc=adc, physical=physical,
                             dig_min=dig_min, dig_max=dig_max, phys_min=phys_min, phys_max=phys_max))
    equal = bool(channels) and len({c['rate_hz'] for c in channels}) == 1
    return dict(channels=channels, start_unix_ms=int(start.timestamp() * 1000),
                equal_rate_adc=np.column_stack([c['adc'] for c in channels]) if equal else None,
                equal_rate_physical=np.column_stack([c['physical'] for c in channels]) if equal else None,
                equal_rate_names=[c['name'] for c in channels] if equal else [],
                sampling_rate_hz=channels[0]['rate_hz'] if equal else None)


def read_netcdf3(path):
    """Return NetCDF3 variables with native byte order and their attributes."""
    from scipy.io import netcdf_file

    with netcdf_file(str(path), 'r', mmap=False) as dataset:
        result = {}
        for name, variable in dataset.variables.items():
            data = variable.data
            while data.ndim > 1 and data.shape[-1] == 1:
                data = data[..., 0]
            result[name] = data.astype(data.dtype.newbyteorder('='), copy=False), dict(variable._attributes)
        return result


def read_ligo_hdf5(path):
    """Read GWOSC strain, detector and regular sampling coordinates."""
    try:
        import h5py
    except ImportError as exc:
        raise RuntimeError('h5py is required to read LIGO strain files') from exc
    with h5py.File(path, 'r') as dataset:
        signal = dataset['strain/Strain']
        detector = dataset['meta/Detector'][()]
        if isinstance(detector, bytes):
            detector = detector.decode('ascii')
        return dict(strain=np.asarray(signal, dtype='f8'), rate_hz=1.0 / float(signal.attrs['Xspacing']),
                    start_unix_us=int((float(signal.attrs['Xstart']) + 315964800 - 18) * 1_000_000),
                    detector=str(detector))


def read_parquet_columns(path):
    """Read columns in schema order, representing timestamps as Unix ticks."""
    try:
        import pyarrow as pa
        import pyarrow.parquet as parquet
    except ImportError as exc:
        raise RuntimeError('pyarrow is required to read Parquet files') from exc
    table = parquet.read_table(path)
    result = {}
    for field, column in zip(table.schema, table.columns):
        if pa.types.is_timestamp(field.type):
            unit = 'ms' if field.type.unit in ('s', 'ms') else 'us'
            column = column.cast(pa.timestamp(unit, tz=field.type.tz), safe=False).cast(pa.int64())
        if pa.types.is_integer(column.type) and column.null_count:
            raise ValueError(f'{field.name}: null integer or timestamp in Parquet column')
        result[field.name] = column.to_numpy()
    return result
