"""Strict opt-in numeric input, independent of the legacy CSV→double runner."""
from __future__ import annotations

from array import array
import ast
import csv
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from hashlib import sha256
from itertools import islice
import math
from pathlib import Path
import re
import struct
from zoneinfo import ZoneInfo


from .assessment import ReadError, SourceInputReject, batch_source_digest

CODES = dict(float16='e', float32='f', float64='d', int8='b', int16='h', int32='i', int64='q',
             uint8='B', uint16='H', uint32='I', uint64='Q')
WIDTH = {k:struct.calcsize('<'+v) for k,v in CODES.items()}
DESCR = {('|' if w==1 else '<') + ('f' if t.startswith('f') else 'u' if t.startswith('u') else 'i') + str(w):t
         for t,w in WIDTH.items()}
INT = re.compile(r'[+-]?[0-9]+\Z')
NUM = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')
ACTSD_HEX32 = re.compile(r'\+?(?:0[xX])?[0-9a-fA-F]+\Z')
EPOCH = datetime(1970,1,1,tzinfo=timezone.utc)
I64 = struct.Struct('<q')


def require(ok, msg):
    if not ok: raise ValueError(msg)


def digest(data):
    return sha256(data).hexdigest()


def file_digest(path):
    h = sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def integer_bounds(dtype):
    signed=dtype.startswith('int'); bits=8*WIDTH[dtype]-signed
    return (-(1<<bits) if signed else 0, (1<<bits)-1)


def int64(n):
    require(type(n) is int and -(1<<63)<=n<(1<<63),'expected int64 Unix milliseconds')
    return n


def float_word(number, dtype, exact=None):
    """Correct decimal→f16/f32 double rounding only at exact binary64 midpoints."""
    fmt='<'+CODES[dtype]
    require(math.isfinite(number),'nonfinite value or floating conversion overflow')
    if dtype!='float64':
        # The nearest overflow threshold (half the last finite ULP above max).
        threshold=65520. if dtype=='float16' else (2.**128-2.**103)
        if abs(number)==threshold and exact is not None and -threshold<exact()<threshold:
            number=math.nextafter(number,0.)
    word=struct.pack(fmt,number)
    if dtype=='float64' or exact is None: return word
    nearest=struct.unpack(fmt,word)[0]
    if nearest!=number:
        # A midpoint may be of unequal-distance neighbors near a power of two.
        unsigned='<'+('H' if dtype=='float16' else 'I')
        u=struct.unpack(unsigned,word)[0]
        if nearest==0.:
            other=struct.unpack(fmt,struct.pack(unsigned,(u & (1<<(8*len(word)-1)))|1))[0]
        else:
            other=struct.unpack(fmt,struct.pack(unsigned,u+(1 if abs(number)>abs(nearest) else -1)))[0]
        if math.isfinite(other) and number==nearest+(other-nearest)/2:
            true=exact()
            if (true>number and other>number) or (true<number and other<number):
                return struct.pack(fmt,other)
    return word


def rule(spec,dtype):
    r=dict(spec or {'kind':'none'})
    kind=r.get('kind')
    require(kind in ('none','nan','sentinel','tokens','reserved-in-band-integer'),'invalid missing rule')
    if kind=='reserved-in-band-integer':
        return {'kind':'sentinel','value':int(r['value_decimal'])}
    if kind=='nan': require(dtype is None or dtype.startswith('float'),'NaN policy needs float dtype')
    if kind=='sentinel': require(type(r.get('value')) is int,'integer sentinel required')
    if kind=='tokens':
        require(isinstance(r.get('tokens'),list) and all(type(t) is str for t in r['tokens']) and
                bool(r['tokens']),'missing tokens must be an explicit nonempty list')
        require('sentinel' not in r or type(r['sentinel']) is int,'integer token sentinel required')
    return r


def text_missing(token,r):
    k=r['kind']
    return ((k=='nan' and token.lower()=='nan') or (k=='tokens' and token in r['tokens']) or
            (k=='sentinel' and bool(INT.fullmatch(token)) and int(token)==r['value']))


def canonical_token(token, decimal):
    if decimal==',':
        require('.' not in token,'unexpected decimal point in decimal-comma input')
        return token.replace(',','.')
    return token


def word_for(token,dtype,r,decimal):
    missing=text_missing(token,r)
    if missing and dtype.startswith('float'):
        require(r['kind']!='sentinel','integer sentinel cannot be used in a float column')
        return struct.pack('<'+CODES[dtype],math.nan),True
    if missing:
        token=str(r['value'] if r['kind']=='sentinel' else r['sentinel'])
    token=canonical_token(token,decimal)
    if not dtype.startswith('float'):
        if INT.fullmatch(token):
            number=int(token)
        else:
            require(bool(NUM.fullmatch(token)),f'not a decimal integer: {token!r}')
            try:
                number=Decimal(token)
            except InvalidOperation as exc:
                raise ValueError(f'not a decimal integer: {token!r}') from exc
            require(number==number.to_integral_value(),f'not a decimal integer: {token!r}')
        lo,hi=integer_bounds(dtype)
        require(lo<=number<=hi,f'value is outside {dtype} range')
        require(missing or r['kind']!='tokens' or number!=r['sentinel'],'observed value collides with missing sentinel')
        missing=missing or (r['kind']=='sentinel' and number==r['value'])
        return struct.pack('<'+CODES[dtype],int(number)),missing
    require(bool(NUM.fullmatch(token)),f'not a finite number: {token!r}')
    return float_word(float(token),dtype,lambda:Decimal(token)),False


def choose_dtype(lo,hi,floating,loss):
    require(lo is not None or floating,'all values missing; specify dtype')
    if floating:
        require(not loss,'mixed float column would lose integer precision; specify an explicit dtype')
        return 'float64'
    prefix='int' if lo<0 else 'uint'
    for bits in (8,16,32,64):
        t=prefix+str(bits); a,b=integer_bounds(t)
        if a<=lo<=hi<=b:return t
    raise ValueError('integer range is wider than 64 bits')


def time_parser(spec):
    require(isinstance(spec,dict) and spec.get('unit') in (None,'unix_ms','unix_us','unix_ns'),'invalid time schema or unit')
    if spec.get('unit') in ('unix_ms','unix_us','unix_ns'):
        require(not {'format','timezone'} & spec.keys(),f"{spec.get('unit')} requires no calendar format or timezone")
        def parse_ms(value):
            require(bool(INT.fullmatch(value)), 'invalid Unix integer timestamp')
            return int64(int(value))
        return parse_ms
    fmt=spec.get('format'); name=spec.get('timezone')
    require(isinstance(fmt,str) and fmt and isinstance(name,str) and name,
            'calendar timestamps need explicit format and timezone (or offset)')
    zone=None if name=='offset' else ZoneInfo(name)
    def parse(text):
        dt=datetime.strptime(text,fmt)
        require(dt.microsecond%1000==0,'submillisecond timestamp')
        if dt.tzinfo is None:
            require(zone is not None,'timestamp has no declared UTC offset')
            candidates={(
                local.astimezone(timezone.utc)) for fold in (0,1)
                if (local:=dt.replace(tzinfo=zone,fold=fold)).astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)==dt}
            require(len(candidates)==1,'ambiguous or nonexistent local timestamp')
            utc=candidates.pop()
        else:
            utc=dt.astimezone(timezone.utc)
            require(zone is None or utc.astimezone(zone).utcoffset()==dt.utcoffset(), 'timestamp offset and configured zone disagree')
        delta=utc-EPOCH
        return int64((delta.days*86400+delta.seconds)*1000+delta.microseconds//1000)
    return parse


@dataclass(frozen=True)
class PreparedInput:
    values: bytes | tuple[bytes,...]
    dtypes: tuple[str,...]
    shape: tuple[int,int]
    columns: tuple[str,...]
    missing: dict
    time_axis: bytes | None
    provenance: dict
    start_axis: bytes | None = None
    coordinate_axis: bytes | None = None

    @property
    def dtype(self):
        return self.dtypes[0] if isinstance(self.values,bytes) else self.dtypes

    @property
    def byte_order(self):
        return tuple('not-applicable' if WIDTH[t]==1 else 'little' for t in self.dtypes)

    @property
    def value_buffers(self):
        return (self.values,) if isinstance(self.values,bytes) else self.values

    def column(self,j):
        if not isinstance(self.values,bytes): return self.values[j]
        width=WIDTH[self.dtypes[j]]; stride=width*self.shape[1]; at=j*width
        if stride==width:return self.values
        return bytes_columns(self.values,at,width,stride)

    def receipt(self):
        return dict(shape=self.shape,columns=self.columns,dtype=self.dtype,byte_order=self.byte_order,
                    layout='row-major' if isinstance(self.values,bytes) else 'typed-columns',
                    value_bytes=sum(map(len,self.value_buffers)), time_bytes=len(self.time_axis or b''),
                    start_time_bytes=len(self.start_axis or b''),
                    missing={k:v for k,v in self.missing.items() if k!='mask'},provenance=self.provenance)


def bytes_columns(buf,offset,width,stride):
    if width==stride and offset==0:return bytes(buf)
    out=bytearray(len(buf)//stride*width)
    for i in range(width):out[i::width]=buf[offset+i::stride]
    return bytes(out)


def value_digest(buffers):
    h=sha256()
    for b in buffers:h.update(b)
    return h.hexdigest()


def prepare(values, dtypes, names, n, rules, masks, axis, provenance, keep_masks=False):
    counts=tuple(m.count(1) for m in masks)
    buffers=(values,) if isinstance(values,bytes) else values
    return PreparedInput(values,tuple(dtypes),(n,len(names)),tuple(names),
        dict(rules=tuple(rules),before=counts,after=counts,**({'mask':tuple(map(bytes,masks))} if keep_masks else {})),axis,
        dict(provenance, values_sha256=value_digest(buffers),time_sha256=None if axis is None else digest(axis)))


def missing_mask(data,t,r, *, floating_bit_patterns=False):
    n=len(data)//WIDTH[t]; k=r['kind']
    if t.startswith('float'):
        flags=bytearray(n)
        for i,(v,) in enumerate(struct.iter_unpack('<'+CODES[t],data)):
            if not math.isfinite(v):
                missing=math.isnan(v) and k in ('nan','tokens')
                require(floating_bit_patterns or missing,'disallowed nonfinite NPY or value buffer')
                flags[i]=missing
        return flags
    if k=='none':return bytearray(n)
    goal=r['value'] if k=='sentinel' else r['sentinel']
    return bytearray(v==goal for v, in struct.iter_unpack('<'+CODES[t],data))


def checked_rule(r,t):
    r=rule(r,t); k=r['kind']
    if k=='sentinel' or (k=='tokens' and not t.startswith('float')):
        a,b=integer_bounds(t) if not t.startswith('float') else (1,0)
        v=r.get('value' if k=='sentinel' else 'sentinel')
        require(type(v) is int and a<=v<=b,'missing sentinel needs an integer of the declared dtype')
    return r


def row_range(total,skip,limit, *, allow_empty=False):
    valid_start = type(skip) is int and (0<=skip<total or (allow_empty and total==skip==0))
    require(valid_start and (limit is None or type(limit) is int and limit>0),
            'invalid or empty source row window')
    return skip,total if limit is None else min(total,skip+limit)


def npy_header(f):
    require(f.read(6)==b'\x93NUMPY','invalid NPY magic')
    ver=f.read(2); require(ver in (b'\x01\x00',b'\x02\x00',b'\x03\x00'),'unsupported NPY version')
    size=f.read(2 if ver[0]==1 else 4); require(len(size)==(2 if ver[0]==1 else 4),'truncated NPY header')
    n=int.from_bytes(size,'little'); require(0<n<=65536,'oversized NPY header')
    header=f.read(n); require(len(header)==n and header.endswith(b'\n'),'truncated/invalid NPY header')
    try:
        meta=ast.literal_eval(header.decode('utf-8' if ver[0]==3 else 'latin1').strip())
    except SyntaxError as exc:
        raise ValueError('invalid NPY header literal') from exc
    require(type(meta) is dict and meta.keys()=={'descr','fortran_order','shape'} and meta['fortran_order'] is False,
            'NPY must use supported C-order numeric layout')
    shape=meta['shape']; desc=meta['descr']
    require(type(shape) is tuple and len(shape) in (1, 2, 3) and all(type(i) is int and i >= 0 for i in shape)
            and (len(shape) == 1 or all(d > 0 for d in shape[1:])), 'invalid NPY shape')
    return shape,desc,f.tell()


def npy_layout(f, *, declared=None, columns=None, time=None, start_time=None):
    shape,desc,at=npy_header(f); structured=isinstance(desc,list)
    if structured:
        require(len(shape)==1 and isinstance(time,dict) and time.get('unit') in ('unix_ms','unix_us','unix_ns') and len(desc)>=2 and
                all(type(z) is tuple and len(z)==2 and type(z[0]) is str and type(z[1]) is str for z in desc) and
                desc[0]==(time.get('column'),'<i8'),'undeclared or unsupported structured NPY')
        clocks = 1 if start_time is None else 2
        if clocks == 2:
            require(isinstance(start_time, dict) and len(desc) >= 3 and start_time.get('unit') == 'unix_ms'
                    and desc[1] == (start_time.get('column'), '<i8'), 'NPY requires a declared int64 start-time field')
        values = desc[clocks:]
        require(len({d[1] for d in values}) == 1 and len({d[0] for d in desc}) == len(desc),
                'NPY needs homogeneous unique value fields')
        names=tuple(d[0] for d in values); key=values[0][1]; fields=8*clocks
    else:
        require(time is None and start_time is None and type(desc) is str,
                'NPY time axes require specified structured fields')
        nvars=1 if len(shape)==1 else math.prod(shape[1:])
        names=tuple(columns) if columns is not None else tuple(f'value_{i+1}' for i in range(nvars))
        require(len(names)==nvars,'NPY column extent differs'); key=desc; fields=0
    byte_key='<'+key[1:] if key.startswith('>') else key
    require(byte_key in DESCR,'unsupported NPY dtype (objects/pickle disallowed)'); t=DESCR[byte_key]
    require(declared is None or declared==t,'NPY declared dtype differs')
    require(columns is None or tuple(columns)==names,'NPY fields or order differ')
    require(all(type(name) is str and name for name in names) and len(set(names))==len(names),'invalid NPY value names')
    stride=fields+WIDTH[t]*len(names)
    f.seek(0,2); require(f.tell()==at+shape[0]*stride,'truncated or trailing NPY payload')
    return shape,desc,at,names,t,stride,fields,key.startswith('>')


def npy_fields(slab, fields, stride):
    values = bytes_columns(slab, fields, stride - fields, stride)
    axis = bytes_columns(slab, 0, 8, stride)
    start_axis = bytes_columns(slab, 8, 8, stride) if fields == 16 else None
    return values, axis, start_axis


def npy_swap(values, width):
    words = array({2: 'H', 4: 'I', 8: 'Q'}[width])
    words.frombytes(values)
    words.byteswap()
    return words.tobytes()


def npy_rows(f, layout, start, stop, *, observe=None):
    _, _, at, _, dtype, stride, fields, swap = layout
    count = stop - start
    f.seek(at + start * stride)
    slab = f.read(count * stride)
    require(len(slab) == count * stride, 'truncated NPY window')
    if fields:
        if observe is None:
            values, axis, start_axis = npy_fields(slab, fields, stride)
        else:
            # Each field extraction holds a strided slice, destination, and then its immutable copy.
            sizes = [count * (stride - fields), count * 8] + ([count * 8] if fields == 16 else [])
            peak = max(sum(sizes[:i]) + 2 * length for i, length in enumerate(sizes))
            length = len(slab)
            values, axis, start_axis = observe('npy_extract_fields', (length, length, 3 * length, 3 * length, peak),
                                              npy_fields, slab, fields, stride)
    else:
        values, axis, start_axis = slab, None, None
    if swap:
        width = WIDTH[dtype]
        length = len(values)
        values = (npy_swap(values, width) if observe is None else
                  observe('npy_normalize_byte_order', (length, length, 2 * length, 2 * length, 2 * length),
                          npy_swap, values, width))
    return values, axis, start_axis


def column_index(columns, selector):
    if type(selector) is int and 0<=selector<len(columns):return selector
    if type(selector) is str and selector in columns:return columns.index(selector)
    raise ValueError(f'unknown column: {selector!r}')


def native_csv_records(stream):
    for index, line in enumerate(stream):
        if index == 0:
            line = line.removeprefix('\ufeff')
        text = line.strip()
        if text and not text.startswith('#'):
            yield line


def text_reader(f,spec, *, empty_columns=0, native_csv=False):
    sep=spec.get('delimiter',',' if spec['format']=='csv' else ';'); decimal=spec.get('decimal','.')
    require(type(sep) is str and len(sep)==1 and sep not in '"\n\r' and decimal in ('.',',') and sep!=decimal,
            'invalid text separator or decimal mark')
    require(type(spec.get('header')) is bool,'explicit header true or false required')
    reader=csv.reader(native_csv_records(f) if native_csv else f,delimiter=sep,strict=True)
    first=next(reader,None)
    if first is None and empty_columns and not spec['header']:
        return tuple(f'value_{i+1}' for i in range(empty_columns)),None,iter(()),decimal
    require(first is not None and first,'empty text source')
    header=(tuple(field.strip() for field in first) if native_csv else tuple(first)) if spec['header'] else None
    names=header or tuple(f'value_{i+1}' for i in range(len(first)))
    require(len(set(names))==len(names),'duplicate text column names')
    from itertools import chain
    rows=reader if header is not None else chain([first],reader)
    def checked():
        for row in rows:
            require(len(row)==len(names),'text row column count differs')
            yield row
    return names,header,checked(),decimal


def declared_list(spec,names):
    ts=spec.get('dtype'); rules=spec.get('missing')
    if type(ts) is dict: require(set(ts)<=set(names),'unknown dtype column')
    if type(rules) is list:require(len(rules)==len(names),'missing policy columns differ')
    out=[ts.get(name) if type(ts) is dict else ts for name in names]
    require(all(t is None or type(t) is str and t in CODES for t in out),'unsupported declared dtype')
    return out,[rule(rules[i] if isinstance(rules,list) else rules,out[i]) for i in range(len(names))]


def read_text(path,spec,skip,limit,keep_masks, *, actsd_csv_policy=None, allow_empty=False, native_csv=False):
    time=spec.get('time'); parse=time_parser(time) if time is not None else None
    start_time = spec.get('start_time')
    parse_start = time_parser(start_time) if start_time is not None else None
    empty_columns = (2 + (time is not None) if actsd_csv_policy else 1) if allow_empty else 0
    with path.open(encoding=spec.get('encoding','utf-8'),newline='') as f:
        columns,header,rows,decimal=text_reader(f,spec,empty_columns=empty_columns,native_csv=native_csv)
        ax=column_index(columns,time['column']) if parse else None
        st=column_index(columns,start_time['column']) if parse_start else None
        require(st is None or st != ax, 'time and start_time must use distinct columns')
        actsd_fields = (header[1:] if header and header[0]=='t' else header) if actsd_csv_policy else None
        actsd_header = actsd_fields in (('x','y'), ('x','y','x_bits','y_bits'))
        actsd_positional = actsd_csv_policy and header is None and len(columns) in (2,3)
        if actsd_header:
            default_selectors = ['x','y']
        elif actsd_positional and ax is None and st is None:
            default_selectors = [len(columns)-2,len(columns)-1]
        else:
            default_selectors = [j for j in range(len(columns)) if j not in (ax, st)]
        selectors=spec.get('columns',default_selectors); require(isinstance(selectors,list),'text columns must be a list')
        idx=[column_index(columns,s) for s in selectors]
        require(idx and len(set(idx))==len(idx) and not {ax, st}.intersection(idx),'duplicate/empty selection or time selected as value')
        names=tuple(columns[j] for j in idx); require(all(names),'empty value column name')
        types,rules=declared_list(spec,names)
        if actsd_header:
            types=[t or 'float32' if name in ('x','y') else t for name,t in zip(names,types,strict=True)]
        elif actsd_positional:
            types=[t or 'float32' for t in types]
        elif native_csv and header is None and len(columns)==1:
            types=[types[0] or 'float64']
        bit_columns={name:columns.index(f'{name}_bits') for name in ('x','y')} if actsd_fields == ('x','y','x_bits','y_bits') else {}
        inferred=[t is None for t in types]
        ranges=[[None,None,False,False] for _ in idx]; total=0; inference=spec.get('infer_scope','full')
        require(inference in ('full','window'),'invalid infer_scope')
        for i,row in enumerate(rows):
            total+=1
            if inference=='window' and (i<skip or limit is not None and i>=skip+limit):continue
            for k,j in enumerate(idx):
                if not inferred[k]:continue
                token=row[j].strip()
                if text_missing(token,rules[k]) or (actsd_csv_policy and not token):continue
                token=canonical_token(token,decimal); lo,hi,fl,bad=ranges[k]
                if INT.fullmatch(token) and token!='-0':
                    number=int(token)
                    require(-(1<<63)<=number<(1<<64),'integer is wider than 64 bits')
                    ranges[k]=[number if lo is None else min(lo,number),number if hi is None else max(hi,number),fl,bad or int(float(number))!=number]
                else:
                    require(bool(NUM.fullmatch(token)) and math.isfinite(float(token)),f'invalid floating text: {token!r}')
                    ranges[k][2]=True
        begin,end=row_range(total,skip,limit,allow_empty=allow_empty)
        types=[choose_dtype(*r) if t is None else t for t,r in zip(types,ranges,strict=True)]
        rules=[checked_rule(r,t) for r,t in zip(rules,types,strict=True)]
        f.seek(0); _,_,rows,_=text_reader(f,spec,empty_columns=empty_columns,native_csv=native_csv)
        homogeneous=len(set(types))==1
        outputs=[bytearray() for _ in (types[:1] if homogeneous else types)]
        masks=[bytearray() for _ in idx]; axis=bytearray() if parse else None
        start_axis = bytearray() if parse_start else None
        for i,row in enumerate(islice(rows,begin,end),begin):
            try:
                skip_pair = (actsd_csv_policy == 'drop' and types == ['float32', 'float32']
                             and any(not row[j].strip() for j in idx))
                if parse:axis.extend(I64.pack(0 if skip_pair else parse(row[ax])))
                if parse_start: start_axis.extend(I64.pack(parse_start(row[st])))
                for k,j in enumerate(idx):
                    token=row[j].strip()
                    if actsd_csv_policy and types[k]=='float32':
                        bit_column=bit_columns.get(names[k])
                        if skip_pair or (not token and (bit_column is None or actsd_csv_policy=='reject')):
                            outputs[0 if homogeneous else k].extend(b'\x00'*4)
                            masks[k].append(not token)
                            continue
                        if token.lower().lstrip('+-') in ('nan', 'inf', 'infinity'):
                            word = struct.pack('<f', float(token))
                        elif token:
                            word, _ = word_for(token,types[k],{'kind':'none'},decimal)
                        if bit_column is not None:
                            bits=row[bit_column].strip()
                            require(bool(ACTSD_HEX32.fullmatch(bits)), 'invalid ACTSD float32 hex bits')
                            value=int(bits,16)
                            require(value<=0xffffffff, 'ACTSD float32 hex bits exceed 32 bits')
                            word=struct.pack('<I',value)
                        missing=False
                    else:
                        word,missing=word_for(token,types[k],rules[k],decimal)
                    outputs[0 if homogeneous else k].extend(word); masks[k].append(missing)
            except (ValueError,KeyError,struct.error,OverflowError) as exc:
                raise ValueError(f'{path}: data row {i}: {exc}') from exc
    prov=dict(format=spec['format'], header=dict(present=header is not None,names=header,
              raw=first_line(path,spec,native_csv=native_csv) if header is not None and spec.get('retain_header') else None),
              dtype_basis=[dict(kind='inferred',scope=inference,min_int=r[0],max_int=r[1],has_float_syntax=r[2]) if inf
                           else dict(kind='declared') for r,inf in zip(ranges,inferred,strict=True)],
              source_total_rows=total,window=[begin,end],value_positions=idx,
              time_source=None if axis is None else dict(kind='file',column=columns[ax],position=ax,config=time,
                  unit='Unix milliseconds',alignment='source row index'))
    result = prepare(bytes(outputs[0]) if homogeneous else tuple(map(bytes,outputs)),types,names,end-begin,rules,masks,
                     None if axis is None else bytes(axis),prov,keep_masks)
    if start_axis is not None:
        prov = dict(result.provenance, start_time_source=dict(kind='file', column=columns[st], position=st,
                    config=start_time, unit='Unix milliseconds', alignment='source row index'))
        result = replace(result, start_axis=bytes(start_axis), provenance=prov)
    return result


def first_line(path,spec, *, native_csv=False):
    with path.open(encoding=spec.get('encoding','utf-8'),newline='') as f:
        return next(native_csv_records(f)) if native_csv else f.readline()


def read_source(spec,skip,limit,masks, *, bit_pattern_dtypes=(), observe_npy=None, actsd_csv_policy=None, allow_empty=False, native_csv=False):
    path=Path(spec['path']).resolve(); fmt=spec['format']
    if fmt == 'bytes':
        require(not (spec.keys() - {'path','format'}), 'byte input allows path and format only')
        with path.open('rb') as handle:
            total = path.stat().st_size
            begin, end = row_range(total, skip, limit)
            handle.seek(begin)
            data = handle.read(end - begin)
        return PreparedInput(data, ('uint8',), (len(data), 1), ('bytes',),
                             dict(rules=({'kind':'none'},), before=(0,), after=(0,),
                                  **({'mask':(bytes(len(data)),)} if masks else {})),
                             None, dict(format='bytes', files=[{'path':str(path)}],
                                        source_total_rows=total, window=[begin,end], time_source=None))
    require(fmt in ('csv','txt','npy'),'input format must be csv, txt, npy or bytes')
    if fmt!='npy':ret=read_text(path,spec,skip,limit,masks,actsd_csv_policy=actsd_csv_policy,allow_empty=allow_empty,native_csv=native_csv)
    else:
        with path.open('rb') as f:
            layout=npy_layout(f,declared=spec.get('dtype'),columns=spec.get('columns'),time=spec.get('time'),
                              start_time=spec.get('start_time'))
            shape,desc,_,names,t,stride,fields,_=layout
            a,b=row_range(shape[0],skip,limit,allow_empty=allow_empty); values,axis,start_axis=npy_rows(f,layout,a,b,observe=observe_npy)
        rules=[checked_rule(r,t) for r in declared_list(spec,names)[1]]
        row_stride=len(names)*WIDTH[t]
        flags=[missing_mask(bytes_columns(values,j*WIDTH[t],WIDTH[t],row_stride),t,r,
                            floating_bit_patterns=t in bit_pattern_dtypes) for j,r in enumerate(rules)]
        ret=prepare(values,[t]*len(names),names,b-a,rules,flags,axis,dict(format=fmt,source_total_rows=shape[0],window=[a,b],
             dtype_basis=dict(kind='NPY physical',descr=desc),header=dict(present=False),
             time_source=None if not fields else dict(kind='file',column=spec['time']['column'],position=0,
                 unit='Unix milliseconds',alignment='source row index')),masks)
        if start_axis is not None:
            ret = replace(ret, start_axis=start_axis, provenance=dict(ret.provenance, start_time_source=dict(
                kind='file', column=spec['start_time']['column'], position=1,
                unit='Unix milliseconds', alignment='source row index')))
    h=batch_source_digest(path) or file_digest(path)
    require(spec.get('sha256',h)==h,'typed source SHA-256 differs')
    return replace(ret,provenance=dict(ret.provenance,files=[dict(path=str(path),sha256=h)],source_binding=h))


def synthetic(total,start,step,begin,end):
    start=int64(start); require(type(step) is int and step>0,'synthetic step_ms must be a positive integer')
    int64(start+(total-1)*step)
    axis=bytearray(I64.size*(end-begin))
    for index,i in enumerate(range(begin,end)):
        I64.pack_into(axis,index*I64.size,start+i*step)
    return bytes(axis)


def time_operation(prepared,spec):
    require(spec is None or isinstance(spec,dict),'invalid time operation configuration')
    spec=spec or {'op':'keep'}; op=spec.get('op','keep'); p=prepared.provenance
    current=prepared.time_axis; axis=current; source=p['time_source']; a,b=p['window']; total=p['source_total_rows']
    allowed={'keep':set(),'drop':set(),'add_synthetic':{'start_unix_ms','step_ms'},
             'add_external':{'path','format','unit','alignment','source_binding','sha256','header','delimiter','decimal','encoding','time'}}
    require(op in allowed and set(spec)-{'op'}<=allowed[op],'unexpected time-axis options')
    if op=='drop':axis=None
    elif op=='add_synthetic':
        require(current is None,'refusing to overwrite existing time axis')
        start,step=spec['start_unix_ms'],spec['step_ms']; axis=synthetic(total,start,step,a,b)
        source=dict(kind='synthetic',start_unix_ms=start,step_ms=step,alignment='source row index',unit='Unix milliseconds')
    elif op=='add_external':
        require(current is None,'refusing to overwrite existing time axis')
        require(spec.get('alignment')=='source_row_index' and spec.get('source_binding')==p['source_binding'],
                'external time source identity or row alignment differs')
        path=Path(spec['path']).resolve()
        fmt=spec['format']
        require(fmt in ('i64le','csv','txt'), 'unknown external time format')
        try:
            h=file_digest(path)
            require(h==spec.get('sha256'),'external time file SHA-256 differs')
            if fmt=='i64le':
                require(spec.get('unit')=='unix_ms' and path.stat().st_size==8*total,'external axis unit/row count differs')
                with path.open('rb') as f:f.seek(8*a);axis=f.read(8*(b-a))
            elif fmt in ('csv','txt'):
                parse=time_parser(spec['time']); buf=bytearray(I64.size*(b-a)); n=0
                with path.open(encoding=spec.get('encoding','utf-8'),newline='') as f:
                    cols,_,rows,_=text_reader(f,spec); j=column_index(cols,spec['time']['column'])
                    for i,row in enumerate(rows):
                        t=parse(row[j]); n+=1
                        if a<=i<b:I64.pack_into(buf,(i-a)*I64.size,t)
                require(n==total,'external axis row count differs');axis=bytes(buf)
            require(len(axis)==8*(b-a),'external axis window differs')
        except (OSError, ValueError, csv.Error, struct.error) as exc:
            raise ReadError(str(exc)) from exc
        source=dict(kind='external',path=str(path),sha256=h,source_binding=p['source_binding'],alignment=spec['alignment'],
                    time=spec.get('time'),format=fmt,unit='Unix milliseconds')
    else:require(op=='keep','unknown time operation')
    return replace(prepared,time_axis=axis,provenance=dict(p,time_source=source,time_operation=op,
                   before_time_sha256=None if current is None else digest(current),time_sha256=None if axis is None else digest(axis)))


def constant_value(value):
    if type(value) is str and NUM.fullmatch(value):
        try:
            return Decimal(value)
        except InvalidOperation as exc:
            raise ValueError('invalid constant fill_value') from exc
    if type(value) is int or (type(value) is float and math.isfinite(value)):
        return value
    raise ValueError('constant fill_value must be a finite number or decimal string')


def floating_fill_word(value, dtype):
    try:
        word = float_word(float(value), dtype, lambda: value)
    except OverflowError as exc:
        raise ValueError('imputation result is outside floating dtype range') from exc
    require(math.isfinite(struct.unpack('<' + CODES[dtype], word)[0]),
            'imputation result is outside floating dtype range')
    return word


def fill_column(data, out, offset, stride, dtype, rule, flags, method, rounding, *, fill_value=None):
    word_struct = struct.Struct('<' + CODES[dtype])
    width = word_struct.size
    data = memoryview(data)
    fixed = None
    if method == 'zero':
        fixed = word_struct.pack(0)
    elif method == 'median':
        positions = (offset + row * stride for row, missing in enumerate(flags) if not missing)
        observed = sorted((word_struct.unpack_from(data, at)[0], at) for at in positions)
        require(observed, 'median cannot fill an all-missing column')
        mid = len(observed) // 2
        upper, at = observed[mid]
        if len(observed) % 2:
            fixed = data[at:at + width]
        else:
            value = (Fraction(observed[mid - 1][0]) + Fraction(upper)) / 2
            if dtype.startswith('float'):
                fixed = floating_fill_word(value, dtype)
            else:
                require(rounding != 'exact' or value.denominator == 1,
                        'integer median requires explicit rounding')
                lo, hi = integer_bounds(dtype)
                rounded = round(value)
                require(lo <= rounded <= hi, 'integer median is outside dtype range')
                fixed = word_struct.pack(rounded)
    elif method == 'constant':
        value = constant_value(fill_value)
        if dtype.startswith('float'):
            fixed = floating_fill_word(value, dtype)
        else:
            lo, hi = integer_bounds(dtype)
            require(lo <= value <= hi and value == int(value),
                    'constant fill_value must be an exact integer within dtype range')
            fixed = word_struct.pack(int(value))
    if fixed is not None:
        if out is not None or method == 'constant':
            require(not any(missing_mask(fixed, dtype, rule)), 'imputation result collides with missing sentinel')
        if out is not None:
            for row, missing in enumerate(flags):
                if missing:
                    at = offset + row * stride
                    out[at:at + width] = fixed
        return word_struct.unpack(fixed)[0]

    i = 0
    while i < len(flags):
        if not flags[i]:
            i += 1
            continue
        first = i
        while i < len(flags) and flags[i]:
            i += 1
        left_at = offset + (first - 1) * stride
        right_at = offset + i * stride
        left = data[left_at:left_at + width] if first else None
        right = data[right_at:right_at + width] if i < len(flags) else None
        for pos in range(first, i):
            if method == 'forward_fill':
                require(left is not None, 'forward_fill has no preceding valid value')
                word = left
            elif method == 'backward_fill':
                require(right is not None, 'backward_fill has no following valid value')
                word = right
            elif left is None or right is None:
                word = left if left is not None else right
                require(word is not None, 'linear cannot fill an all-missing column')
            else:
                start = word_struct.unpack(left)[0]
                stop = word_struct.unpack(right)[0]
                value = (Fraction(start) * (i - pos) + Fraction(stop) * (pos - first + 1)) / (i - first + 1)
                if dtype.startswith('float'):
                    word = float_word(float(value), dtype, lambda: value)
                else:
                    require(rounding != 'exact' or value.denominator == 1, 'integer interpolation requires explicit rounding')
                    word = word_struct.pack(round(value))
            require(not any(missing_mask(word, dtype, rule)), 'imputation result collides with missing sentinel')
            at = offset + pos * stride
            out[at:at + width] = word


def impute(prepared, spec):
    if spec is None or spec is False:
        return prepared
    spec = {} if spec is True else spec
    require(isinstance(spec, dict) and set(spec) <= {'method', 'integer_rounding', 'fill_value'}, 'invalid imputation configuration')
    method = spec.get('method', 'linear')
    rounding = spec.get('integer_rounding', 'exact')
    require(method in ('linear', 'zero', 'forward_fill', 'backward_fill', 'median', 'constant') and rounding in ('exact', 'nearest_even'),
            'invalid imputation method/rounding')
    if method == 'constant':
        require('fill_value' in spec, 'constant requires fill_value')
    else:
        require('fill_value' not in spec, 'fill_value is only allowed for constant imputation')
    masks = prepared.missing['mask']
    counts = prepared.missing['before']
    values = prepared.values
    needs_fill = any(counts)
    fixed_method = method in ('constant', 'median', 'zero')
    resolved = [None] * len(counts)
    if needs_fill or fixed_method:
        interleaved = isinstance(values, bytes)
        combined = bytearray(values) if interleaved and needs_fill else None
        outputs = []
        columns = zip(prepared.dtypes, prepared.missing['rules'], masks, counts, strict=True)
        for j, (dtype, rule, flags, count) in enumerate(columns):
            width = WIDTH[dtype]
            if interleaved:
                data, out = values, combined if count else None
                offset, stride = j * width, width * len(counts)
            else:
                data = values[j]
                out = bytearray(data) if count else None
                offset, stride = 0, width
            if count or fixed_method:
                resolved[j] = fill_column(data, out, offset, stride, dtype, rule, flags, method, rounding,
                                          fill_value=spec.get('fill_value'))
            if not interleaved:
                outputs.append(bytes(out) if count else data)
        if needs_fill:
            values = bytes(combined) if interleaved else tuple(outputs)
    p = prepared.provenance
    after = value_digest((values,) if isinstance(values, bytes) else values) if needs_fill else p['values_sha256']
    return replace(prepared, values=values, missing=dict(prepared.missing, after=(0,) * len(counts)),
                   provenance=dict(p, values_sha256=after, imputation=dict(method=method, integer_rounding=rounding,
                   endpoint_policy='copy sole endpoint for linear; directional fill requires its endpoint',
                   scope=p['window'], counts=counts, positions=[[i for i, missing in enumerate(mask) if missing] for mask in masks],
                   fill_rules=[method] * len(counts), resolved_fill_values=resolved,
                   valid_counts=[len(mask) - count for mask, count in zip(masks, counts, strict=True)],
                   before_values_sha256=p['values_sha256'], after_values_sha256=after)))


def input_operations(config):
    """Parse explicit source operations without reference to any codec."""
    op = config.get('time_axis')
    require(op is None or isinstance(op,dict), 'invalid time_axis')
    mode = op.get('op','keep') if op is not None else config.get('timestamp_mode','keep')
    require(mode in ('keep','drop','add_external','add_synthetic') and (op is not None or mode in ('keep','drop')) and
            ('timestamp_mode' not in config or config['timestamp_mode']==mode), 'invalid or conflicting timestamp operation')
    fill = config.get('impute')
    missing = config.get('missing_policy','impute' if fill is not None and fill is not False else 'preserve')
    if isinstance(missing,dict):
        require(missing.get('mode')=='impute' and 'impute' not in config, 'invalid or conflicting missing policy')
        fill = {key:value for key,value in missing.items() if key!='mode'}
        missing = 'impute'
    require(missing in ('preserve','raw','reject','impute') and
            (missing=='impute' or fill is None or fill is False), 'invalid or conflicting missing policy')
    if missing=='impute' and (fill is None or fill is False):
        raise ValueError('impute requires method options or explicit impute:true')
    return dict(op if op is not None else {'op':mode}),missing,fill


def select_column(result, column, *, values=None):
    require(isinstance(column, str) and column in result.columns, 'value_column must name an existing value column')
    index = result.columns.index(column)
    if values is None:
        values = result.column(index)
    provenance = dict(result.provenance, values_sha256=digest(values))
    if 'value_positions' in provenance:
        provenance['value_positions'] = [provenance['value_positions'][index]]
    return replace(result, values=values, dtypes=(result.dtypes[index],), shape=(result.shape[0],1),
                   columns=(column,), missing={key:(items[index],) for key,items in result.missing.items()},
                   provenance=provenance)


def select_coordinate_column(result, column, split):
    require(result.shape[1] == 2 and result.dtypes == ('float64', 'float64') and column in result.columns,
            'coordinate_column requires two float64 columns, one coordinate and one value')
    require(result.time_axis is None and result.start_axis is None,
            'coordinate_column cannot be combined with a time or start_time axis')
    x = result.columns.index(column)
    require(not result.missing['after'][x], 'coordinate_column contains missing coordinates')
    coordinates, values = split(result.values, result.shape[0], x)
    value = select_column(result, result.columns[1-x], values=values)
    return replace(value, coordinate_axis=coordinates,
                   provenance={**value.provenance, 'coordinate_column': column})


def load(config, *, apply_operations=True, need_masks=False, bit_pattern_dtypes=(), apply_transform=None, read_window=None, observe_npy=None, actsd_csv_policy=None, allow_empty=False, native_csv=False):
    """Public loader. Relative paths are resolved relative to the caller's cwd."""
    require(isinstance(config,dict) and config.get('input_mode')=='typed' and ('fixture' in config)!=('source' in config),
            'typed config requires input_mode: typed and exactly one fixture or source')
    allowed={'input_mode','fixture','source','skip_rows','max_rows','value_column','retain_missing_mask','impute','time_axis',
             'selection','typed_profile','profile','sprintz_path','sprintz_query','pcodec_route','abba_operation','abba_options','zfp_array','alp_backend','neats_backend','cameo_threads','hire_threads','hire_encode_threads','hire_decode_threads','zfp_expert','zfp_threads','source_root','_tscb_source_root_resolution',
             'timestamp_mode','timestamp_transform','block_values','start_timestamp','xor2_operation','xor2_resume_options','chimp_operation','tsx_operation','gorilla_operation','gorilla_resume_options','missing_policy','dtype_transform','byte_serialization','chimp_window',
             'repetitions','retain_frame','native_timeout_seconds','qabba_model_manifest','qabba_training','qabba_symbols','corad_model_manifest','corad_inference','cameo_options','cof_options','spectrum_options','titchy_options','titchy_operation','tsf1_options','plr_options','piecewise_options','splineop_options','apca_options','hire_options','zstd_options','zstd_dictionary','brotli_dictionary','lz4_operation','lz4_continuation_options','xz_options','mixsim_options','byte_options','entropy_options','fpc_level','acd_pair_layout',
             'preset','params','execution','_config_resolution','_external_workers','_zstd_single_frame','_requested_encode_backend','_requested_decode_backend','_requested_job_size','_requested_job_size_bytes','cpu_budget','layout_simd','stages'}
    require(config.keys()<=allowed,'unknown typed configuration option')
    skip=config.get('skip_rows',0); limit=config.get('max_rows'); keep=config.get('retain_missing_mask',False)
    require(type(skip) is int and skip>=0 and (limit is None or type(limit) is int and limit>0) and type(keep) is bool,
            'invalid typed window or mask option')
    if apply_operations:
        time_spec,missing,fill=input_operations(config)
        need_masks=need_masks or missing=='impute'
    need_masks=need_masks or keep
    def read():
        try:
            if 'fixture' in config:
                from .typed_fixtures import read_fixture
                return read_fixture(config['fixture'],skip,limit,need_masks,observe_npy=observe_npy)
            return read_source(config['source'],skip,limit,need_masks,bit_pattern_dtypes=bit_pattern_dtypes,
                               observe_npy=observe_npy, actsd_csv_policy=actsd_csv_policy, allow_empty=allow_empty, native_csv=native_csv)
        except (OSError, ValueError, csv.Error) as exc:
            raise ReadError(str(exc)) from exc
    result = read_window(read) if read_window is not None else read()
    transform = apply_transform or (lambda operation, prepared, options: operation(prepared, options))
    if 'value_column' in config:
        result = transform(select_column, result, config['value_column'])
    if not apply_operations:return result
    if missing == 'reject' and any(result.missing['after']):
        raise SourceInputReject('typed input policy rejects missing data')
    if missing=='impute':result=transform(impute,result,fill)
    result=transform(time_operation,result,time_spec) if time_spec.get('op','keep')!='keep' else time_operation(result,time_spec)
    if not keep and not actsd_csv_policy:result=replace(result,missing={k:v for k,v in result.missing.items() if k!='mask'})
    return result
