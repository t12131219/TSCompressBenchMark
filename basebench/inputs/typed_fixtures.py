"""Validated fixture catalogs, logical row windows and bounded paired audit."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import re

from .typed_input import (CODES, WIDTH, bytes_columns, checked_rule, digest, file_digest, missing_mask,
                          npy_layout, npy_rows, prepare, require, row_range, synthetic, word_for)

START,STEP=1577836800000,1000
TIME_FORMAT='%Y-%m-%d %H:%M:%S'
CHUNK=32768
VS='basebench-codec-input-fixtures-v2'
TS=VS+'-with-timestamp'


@dataclass(frozen=True)
class Part:
    root: Path
    item: dict
    start: int
    end: int
    timed: bool

    @property
    def path(self): return local_path(self.root,self.item['file'])


def local_path(root,name):
    require(type(name) is str and Path(name).name==name and name not in ('.','..'), 'invalid fixture member path')
    path=root/name
    require(path.is_file() and not path.is_symlink(),f'missing or symlinked fixture: {path}')
    return path


def manifest(path,schema):
    data=path.read_bytes(); doc=json.loads(data)
    require(doc['schema']==schema, f'invalid fixture manifest type: {path}')
    files={r['file']:r for r in doc['files']}
    require(len(files)==len(doc['files'])==doc['file_count'] and
            Counter(r['format'] for r in files.values())==doc['counts_by_format'], 'fixture file inventory differs')
    require({f.name for f in path.parent.iterdir() if f.is_file() and f.suffix in ('.csv','.txt','.npy')}==files.keys(),
            'fixture physical inventory differs from manifest')
    for name,r in files.items():
        local_path(path.parent,name)
        require(Path(name).suffix=='.'+r['format'] and r['format'] in ('csv','txt','npy') and
                r['value_dtype'] in CODES and r['value_variables'] in (1,4) and
                r['value_columns']==[f'value_{i+1}' for i in range(r['value_variables'])] and
                type(r['rows']) is int and r['rows']>0 and type(r['bytes']) is int and r['bytes']>0 and
                type(r['has_missing']) is bool and set(r['missing_cells_by_column'])==set(r['value_columns']) and
                all(type(c) is int and 0<=c<=r['rows'] for c in r['missing_cells_by_column'].values()) and
                sum(r['missing_cells_by_column'].values())==r['missing_cells'] and bool(r['missing_cells'])==r['has_missing'],
                f'invalid fixture file declaration: {name}')
        checked_rule(r['missing_encoding'],r['value_dtype'])
    if 'total_rows' in doc: require(sum(r['rows'] for r in files.values())==doc['total_rows'],'fixture total row count differs')
    if 'total_data_bytes' in doc: require(sum(r['bytes'] for r in files.values())==doc['total_data_bytes'],'fixture total byte count differs')
    return doc,files,digest(data)


def catalogs(v_path,t_path=None):
    vd,v,v_sha=manifest(v_path,VS)
    for r in v.values():
        if r['format']!='npy' and 'source_rows_before_reformat' in r:
            require(0<r['source_rows_before_reformat']<=r['rows'],'invalid reformatted source row count')
        require((r['missing_encoding'] is not None)==r['has_missing'],'V-only missing encoding differs')
    base={n:[Part(v_path.parent,r,0,r['rows'],False)] for n,r in v.items()}
    if t_path is None:return v_sha,base,None,None
    td,t,t_sha=manifest(t_path,TS)
    require(td['timestamp_policy']['synthetic'] is True and td['timestamp_policy']['start_unix_ms']==START and
            td['timestamp_policy']['step_ms']==STEP and td['source']['manifest_sha256']==v_sha, 'fixture source manifest or time policy differs')
    timed={}; seen=set()
    for logical in td['datasets']:
        name=logical['source_file']; orig=v[name]; start=0; parts=[]
        require(name not in timed and logical['source_rows']==orig['rows'] and logical['source_sha256']==orig['sha256'] and
                logical['source_size_tier']==orig['size_tier'] and all(logical[k]==orig[k] for k in
                ('format','value_dtype','value_variables','has_missing','missing_cells')),'invalid fixture logical source binding')
        members=logical['files']
        for i,part_name in enumerate(members,1):
            r=t[part_name]; stop=start+r['rows']; ts=r['timestamp']
            require(part_name not in seen and r['part']==i and r['total_parts']==len(members) and r['source_file']==name and
                    r['source_row_start']==start and r['source_row_stop_exclusive']==stop and stop<=orig['rows'] and
                    r['source_has_missing']==orig['has_missing'] and r['source_size_tier']==orig['size_tier'] and
                    all(r[k]==orig[k] for k in ('value_dtype','value_columns','value_variables','format','missing_encoding')) and
                    (ts['first_unix_ms'],ts['last_unix_ms'],ts['step_ms'],ts['timezone'])==(START+STEP*start,START+STEP*(stop-1),STEP,'UTC'),
                    f'invalid time partition or source row range: {part_name}')
            if r['format']=='npy':
                require(ts['column']=='timestamp' and ts['dtype']=='<i8' and ts['unit']=='Unix milliseconds','invalid NPY axis declaration')
            else:
                require(ts['column']==('date' if r['format']=='csv' else '') and ts['format']==TIME_FORMAT,'invalid text axis declaration')
            parts.append(Part(t_path.parent,r,start,stop,True)); seen.add(part_name);start=stop
        require(start==orig['rows'] and parts and all(sum(p.item['missing_cells_by_column'][c] for p in parts)==count
                for c,count in orig['missing_cells_by_column'].items()),'fixture incomplete part coverage/missing totals')
        timed[name]=parts
    require(seen==t.keys() and timed.keys()==base.keys() and len(timed)==td['logical_dataset_count'] and
            sum(len(p)>1 for p in timed.values())==td['partitioned_dataset_count'],'fixture logical dataset coverage differs')
    return v_sha,base,t_sha,timed


def verify_file(part):
    path=part.path; row=part.item
    require(path.stat().st_size==row['bytes'] and file_digest(path)==row['sha256'],f'fixture file byte identity differs: {path}')
    return dict(path=str(path),sha256=row['sha256'],bytes=row['bytes'],source_range=[part.start,part.end])


@lru_cache(maxsize=128)
def minute_prefix(minute):
    return datetime.fromtimestamp(minute*60,timezone.utc).strftime('%Y-%m-%d %H:%M:').encode('ascii')


SECONDS=tuple(f'{n:02d}'.encode('ascii') for n in range(60))


def time_token(index,quoted):
    minute,second=divmod(START//1000+index,60)
    s=minute_prefix(minute)+SECONDS[second]
    return b'"'+s+b'"' if quoted else s


def text_parts(f,part):
    r=part.item; csv=r['format']=='csv'; separator=b',' if csv else b';'; columns=r['value_columns']
    names=([r['timestamp']['column']] if part.timed else [])+columns
    raw=separator.join((n if csv else f'"{n}"').encode('ascii') for n in names)
    require(r['delimiter']==separator.decode() and r['decimal']==('.' if csv else ',') and r['header'] is True and
            r['declared_dtype']==r['value_dtype'] and r['quoting']==('none' if csv else 'header and timestamp only' if part.timed else 'header only') and
            f.readline().rstrip(b'\r\n')==raw,'fixture text header, dtype or format differs')
    return separator,not csv


@lru_cache(maxsize=65536)
def fixture_word(token,t,decimal,missing_kind,sentinel):
    r={'kind':missing_kind}
    if missing_kind=='sentinel':r['value']=sentinel
    # Fixture decimal syntax is narrower than real CSV/TXT.
    grammar=(_FLOAT_DOT if decimal=='.' else _FLOAT_COMMA) if t.startswith('float') else _INTEGER
    require((token==b'NaN' and missing_kind=='nan') or grammar.fullmatch(token),f'invalid fixture value token: {token!r}')
    return word_for(token.decode('ascii'),t,r,decimal)


_FLOAT_DOT=re.compile(rb'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?\Z')
_FLOAT_COMMA=re.compile(rb'-?(?:0|[1-9][0-9]*)(?:,[0-9]+)?\Z')
_INTEGER=re.compile(rb'-?(?:0|[1-9][0-9]*)\Z')


def text_payload(line,separator,quoted,index,timed):
    line=line.rstrip(b'\r\n'); require(bool(line),'truncated or empty fixture data row')
    if timed:
        timestamp,sep,line=line.partition(separator)
        if not sep or timestamp!=time_token(index,quoted):raise ValueError(f'fixture time axis differs at row {index}')
    return line


def fixture_layout(f,part):
    r=part.item
    layout=npy_layout(f,declared=r['value_dtype'],columns=r['value_columns'],
                      time=dict(column='timestamp',unit='unix_ms') if part.timed else None)
    shape,desc,_,names,t,stride,fields,swap=layout
    require(list(shape)==r['shape'] and shape[0]==r['rows'] and r['storage_order']=='C' and not swap and
            (list(map(list,desc))==r['stored_dtype_descr'] and desc[1][1]==r['value_stored_dtype'] if part.timed else desc==r['stored_dtype']),
            'fixture NPY physical schema differs')
    return layout


def part_rules(part):
    r=part.item
    return [checked_rule(r['missing_encoding'],r['value_dtype'])]*r['value_variables']


def flags_for(values,part):
    r=part.item; k=r['value_variables']; t=r['value_dtype']; w=WIDTH[t]
    return tuple(missing_mask(bytes_columns(values,j*w,w,k*w),t,rule) for j,rule in enumerate(part_rules(part)))


def text_chunk(f,part,sep,quoted,begin,end,compare=None):
    r=part.item; k=r['value_variables']; t=r['value_dtype']; policy=part_rules(part)[0]
    args=t,r['decimal'],policy['kind'],policy.get('value'); values=bytearray(); flags=[bytearray() for _ in range(k)]
    for index in range(begin,end):
        line=text_payload(f.readline(),sep,quoted,index,part.timed)
        if compare is not None:
            other,other_part=compare
            if text_payload(other.readline(),sep,quoted,index,other_part.timed)!=line:
                raise ValueError(f'paired fixture original value tokens differ at {part.path}:{index}')
        tokens=line.split(sep); require(len(tokens)==k,'fixture text field count differs')
        for mark,token in zip(flags,tokens,strict=True):
            word,missing=fixture_word(token,*args);values.extend(word);mark.append(missing)
    return bytes(values),flags


def read_window(part,a,b, *, observe_npy=None):
    if part.item['format']=='npy':
        with part.path.open('rb') as f:
            values,axis,_=npy_rows(f,fixture_layout(f,part),a-part.start,b-part.start,observe=observe_npy)
        flags=flags_for(values,part)
        if part.timed:require(axis==synthetic(part.end,START,STEP,a,b),'fixture NPY window time axis differs')
    else:
        with part.path.open('rb') as f:
            sep,quoted=text_parts(f,part)
            for _ in islice(f,a-part.start):pass
            values,flags=text_chunk(f,part,sep,quoted,a,b)
            if b==part.end:require(not f.read(1),'fixture text has extra data rows')
        axis=synthetic(part.end,START,STEP,a,b) if part.timed else None
    return values,axis,flags


def read_fixture(spec,skip,limit,retain_mask, *, observe_npy=None):
    require(isinstance(spec,dict) and spec.keys()<={'manifest','dataset','source_manifest','part'}, 'unexpected fixture options')
    path=Path(spec['manifest']).resolve(); name=spec['dataset']; doc=json.loads(path.read_bytes()); timed=doc['schema']==TS
    require(doc['schema'] in (VS,TS) and (timed or 'source_manifest' not in spec), 'invalid values/paired manifest configuration')
    source=Path(spec['source_manifest']).resolve() if 'source_manifest' in spec else (
        (path.parent/doc['source']['directory']/doc['source']['manifest']).resolve() if timed else path)
    vsha,base,tsha,table=catalogs(source,path if timed else None)
    parts=(table if timed else base).get(name)
    require(parts, f"unknown dataset {name!r} in {path}")
    first=parts[0].item; total=parts[-1].end
    selected=spec.get('part')
    if selected is None:a,b=row_range(total,skip,limit)
    else:
        require(type(selected) is int and 1<=selected<=len(parts),'invalid physical part index')
        p=parts[selected-1]; a,b=row_range(p.end-p.start,skip,limit);a+=p.start;b+=p.start
    values=bytearray(); axis=bytearray() if timed else None
    flags=[bytearray() for _ in first['value_columns']]; verified=[]
    origin=verify_file(base[name][0]) if timed else None
    for p in parts:
        if max(p.start,a)>=min(p.end,b):continue
        verified.append(verify_file(p))
        v,x,m=read_window(p,max(p.start,a),min(p.end,b),observe_npy=observe_npy); values.extend(v)
        if timed:axis.extend(x)
        for target,mask in zip(flags,m,strict=True):target.extend(mask)
    source_info=None
    if timed:
        ts=first['timestamp']; source_info=dict(kind='synthetic',origin='fixture file',column=ts['column'],position=0,
            timezone='UTC',format=ts.get('format'),unit='Unix milliseconds',alignment='source row index',start_unix_ms=START,step_ms=STEP)
    return prepare(bytes(values),[first['value_dtype']]*len(flags),first['value_columns'],b-a,part_rules(parts[0]),flags,
                   bytes(axis) if timed else None,dict(format=first['format'],files=verified,manifest_sha256=tsha if timed else vsha,
                   source_manifest_sha256=vsha,source_binding=base[name][0].item['sha256'],paired_source=origin,
                   source_total_rows=total,window=[a,b],physical_part=selected,dtype_basis=dict(kind='manifest',dataset=name),
                   missing_statistics_scope='window',header=dict(present=first['format']!='npy',
                       names=([source_info['column']] if timed else [])+first['value_columns'] if first['format']!='npy' else None),
                   time_source=source_info),retain_mask)


def audit_pair(base,parts):
    source=base.item; fmt=source['format']; audit=[]; root=sha256(); k=source['value_variables']; src_counts=[0]*k
    identity=verify_file(base)
    with base.path.open('rb') as orig:
        if fmt=='npy': orig_schema=fixture_layout(orig,base)
        else: sep,quoted=text_parts(orig,base)
        for p in parts:
            detail=verify_file(p); value_hash=sha256(); time_hash=sha256(); counts=[0]*k
            with p.path.open('rb') as paired:
                if fmt=='npy': schema=fixture_layout(paired,p)
                else: require(text_parts(paired,p)==(sep,quoted),'paired text delimiters differ')
                for a in range(p.start,p.end,CHUNK):
                    b=min(a+CHUNK,p.end); axis=synthetic(p.end,START,STEP,a,b)
                    if fmt=='npy':
                        left,_,_=npy_rows(orig,orig_schema,a,b)
                        right,time,_=npy_rows(paired,schema,a-p.start,b-p.start)
                        require(left==right and time==axis,'paired NPY value or time bits differ')
                        flags=flags_for(left,base)
                    else:
                        # The raw value tokens match in all fields and both schemas share
                        # the same dtype/decimal/missing rule, so one conversion proves both.
                        left,flags=text_chunk(orig,base,sep,quoted,a,b,(paired,p))
                    root.update(left); value_hash.update(left); time_hash.update(axis)
                    for j,mask in enumerate(flags):counts[j]+=mask.count(1)
                if fmt!='npy':require(not paired.read(1),'paired fixture has trailing text rows')
            for j,count in enumerate(counts):src_counts[j]+=count
            require(counts==[p.item['missing_cells_by_column'][c] for c in source['value_columns']], 'part missing counts differ')
            audit.append(dict(detail,rows=p.end-p.start,values_sha256=value_hash.hexdigest(),time_sha256=time_hash.hexdigest(),
                              missing_by_column=counts,first_unix_ms=START+STEP*p.start,last_unix_ms=START+STEP*(p.end-1)))
        if fmt!='npy':require(not orig.read(1),'original fixture has trailing text rows')
    require(src_counts==[source['missing_cells_by_column'][c] for c in source['value_columns']], 'source missing counts differ')
    return dict(dataset=source['file'],format=fmt,dtype=source['value_dtype'],columns=source['value_columns'],
                rows=source['rows'],source=dict(identity,values_sha256=root.hexdigest(),missing_by_column=src_counts),
                parts=audit,comparison='value bit patterns' if fmt=='npy' else 'raw value tokens and exact target-dtype materialization')


def scan(source,timed):
    source,timed=source.resolve(),timed.resolve()
    vsha,base,tsha,table=catalogs(source,timed)
    rows=[audit_pair(base[name][0],table[name]) for name in sorted(base)]
    return dict(schema='basebench-typed-fixture-audit-v1',manifests=dict(values=dict(path=str(source),sha256=vsha),
                timestamped=dict(path=str(timed),sha256=tsha)),coverage=dict(values_files=len(base),timed_files=sum(map(len,table.values())),
                paired_logical_datasets=len(rows),paired_rows=sum(r['rows'] for r in rows),
                by_format=dict(Counter(r['format'] for r in rows)),partitioned=sum(len(p)>1 for p in table.values())),datasets=rows)
