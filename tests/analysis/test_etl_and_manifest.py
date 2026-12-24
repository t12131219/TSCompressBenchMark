import csv
import gzip
import json
import struct
from zipfile import ZipFile
import zlib

import numpy as np
import pytest

from analysis.etl.build_canonical_pool import SOURCES, build
from analysis.etl.decoders import (iter_tsf_series, iter_xlsx_rows, read_mat_v5,
                                   read_miniseed, read_wfdb)
from analysis.etl.metrics_p2 import (classify_size_tier, compute_acf1, compute_beta_stats,
                                    compute_multivariate_pc1, compute_zero_run_stats,
                                    infer_exact_int_dtype)
from tscb.inputs.typed_input import impute, load
from analysis.etl.pool import ROOTS, Pool
from analysis.etl.tables import emit_rows


def test_p2():
    from analysis.etl.metrics_p2 import valid_mask_for_values

    assert compute_beta_stats(np.array([np.nan, 1.002, 0.1])) == {'beta_mean': 2., 'beta_max': 3}
    assert compute_beta_stats(np.array([12]))['beta_mean'] is None
    for data, regime in (([2, 1, 0, 1, 2, 1], 'dense'), ([1, 0, 2], 'moderate_sparse'),
                         ([0, 1] * 20, 'short_pulse'), ([0] * 20 + [1, 1], 'long_run')):
        assert compute_zero_run_stats(data)['zero_run_regime'] == regime
    assert compute_zero_run_stats([0, 0, 1, 0, 3, 3])['max_zero_run'] == 2
    assert compute_zero_run_stats([])['nonzero_run_mean'] == 0
    assert compute_acf1([1., -1., 1., -1.]) == -.75
    assert compute_acf1([2, 2, 2]) is None
    a = np.arange(100.)
    c = compute_multivariate_pc1(np.column_stack((a, -a, a * 0)))
    assert c['pc1_var_ratio'] == pytest.approx(1.)
    assert c['mean_abs_col_corr'] == pytest.approx(1.)
    rng = np.random.default_rng(42)
    assert compute_multivariate_pc1(rng.normal(size=(10000, 4)))['coupling_regime'] == 'weak_coupling'
    assert compute_multivariate_pc1(np.ones((5, 2)))['pc1_var_ratio'] is None
    assert [classify_size_tier(x) for x in (0, 999, 1000, 9999, 10000, 99999, 100000, 999999, 1000000)] == [
        'S0_tiny', 'S0_tiny', 'S1_short', 'S1_short', 'S2_medium', 'S2_medium', 'S3_long', 'S3_long', 'S4_ultralong']
    values = np.array([1, 0, 2, 0, 0], dtype=np.uint16)
    valid = valid_mask_for_values(values, {'kind': 'reserved-in-band-integer', 'value_decimal': '0'})
    np.testing.assert_array_equal(valid, [True, False, True, False, False])
    assert compute_zero_run_stats(values, valid_mask=valid)['zero_ratio'] == 0
    assert compute_zero_run_stats(values, valid_mask=valid)['nonzero_run_mean'] == 1
    assert compute_zero_run_stats([0], valid_mask=[False])['zero_run_regime'] == 'dense'
    values = np.array([0, 0, -99, 0, 2], dtype=np.int16)
    valid = valid_mask_for_values(values, {'kind': 'sentinel', 'value': -99})
    runs = compute_zero_run_stats(values, valid_mask=valid)
    assert (runs['zero_ratio'], runs['mean_zero_run'], runs['max_zero_run']) == (.75, 1.5, 2)
    assert compute_acf1([1., -1., 90., 1., -1.], valid_mask=[True, True, False, True, True]) == -.5
    assert compute_acf1([1., 90., -1.], valid_mask=[True, False, True]) is None
    assert compute_beta_stats([1.002, .1, .125], valid_mask=[True, True, False]) == {'beta_mean': 2., 'beta_max': 3}
    np.testing.assert_array_equal(valid_mask_for_values([np.nan, np.inf, 0.]), [False, False, True])
    mat = [[1, -1, 7, 0], [2, -2, 0, 0], [9, 0, 7, 0], [3, -3, 0, 0]]
    mask = [[1, 1, 1, 0], [1, 1, 0, 0], [1, 0, 1, 0], [1, 1, 0, 0]]
    c = compute_multivariate_pc1(mat, valid_mask=mask)
    assert c['pc1_var_ratio'] == pytest.approx(1.)
    assert c['mean_abs_col_corr'] == pytest.approx(1.)
    assert infer_exact_int_dtype(0, 2**64 - 1) == np.dtype('uint64')
    assert infer_exact_int_dtype(-129, 32767) == np.dtype('int16')
    with pytest.raises(OverflowError):
        infer_exact_int_dtype(-1, 2**64 - 1)


@pytest.mark.parametrize('endian', ['<', '>'])
def test_mat_v5(tmp_path, endian):
    def tag(kind, payload):
        return struct.pack(endian + 'II', kind, len(payload)) + payload + (b'\0' * (-len(payload) % 8) if kind != 15 else b'')

    def matrix(name, kind, dtype, values):
        return tag(14, tag(6, struct.pack(endian + 'II', 6, 0))
                   + tag(5, struct.pack(endian + 'ii', 2, 2))
                   + struct.pack(endian + 'HH', 1, len(name)) + name.ljust(4, b'\0')
                   + tag(kind, np.array(values, dtype=endian + dtype).tobytes()))

    file = tmp_path / 'fixture.mat'
    file.write_bytes(bytes(124) + b'\0\1' + (b'IM' if endian == '<' else b'MI')
                     + tag(15, zlib.compress(matrix(b'DE', 9, 'f8', [1, 2, 3, 4])))
                     + matrix(b'FE', 4, 'u2', [10, 20, 30, 40]))
    arrays = read_mat_v5(file)
    np.testing.assert_array_equal(arrays['DE'], [[1, 3], [2, 4]])
    assert arrays['FE'].dtype == np.dtype(endian + 'u2')


def _seed_record(encoding, endian, size=512, cha='BHZ', xn=96):
    header = bytearray(size)
    header[:20] = b'000001D ANMO 00' + cha.encode() + b'IU'
    struct.pack_into(endian + 'HHBBBBHHhhBBBBiHH', header, 20,
                     2024, 60, 12, 0, 0, 0, 0, 4, 40, 1, 0, 0, 0, 1, 0, 64, 48)
    struct.pack_into(endian + 'HHBBBB', header, 48, 1000, 0, encoding, endian == '>', size.bit_length() - 1, 0)
    if encoding == 3:
        struct.pack_into(endian + '4i', header, 64, 100, 98, 101, 96)
    else:
        struct.pack_into(endian + 'Iii', header, 64, (1 if encoding == 10 else 3) << 24, 100, xn)
        if encoding == 10:
            struct.pack_into('4b', header, 76, 13, -2, 3, -5)
        else:
            struct.pack_into(endian + 'I', header, 76, (13 << 24) | (62 << 18) | (3 << 12) | (59 << 6))
    return header


@pytest.mark.parametrize('encoding', [3, 10, 11])
@pytest.mark.parametrize('endian', ['<', '>'])
def test_miniseed(tmp_path, encoding, endian):
    path = tmp_path / 'test.mseed'
    path.write_bytes(_seed_record(encoding, endian) + _seed_record(encoding, endian, 4096, 'BH1'))
    a, b = read_miniseed(path)
    assert (a['net'], a['sta'], a['loc'], a['cha'], b['cha']) == ('IU', 'ANMO', '00', 'BHZ', 'BH1')
    assert a['sampling_rate_hz'] == 40
    assert a['start_unix_ms'] == 1709208000000
    np.testing.assert_array_equal(a['samples'], [100, 98, 101, 96])
    if encoding != 3:
        path.write_bytes(_seed_record(encoding, endian, xn=101))
        with pytest.raises(ValueError, match='reverse integration'):
            read_miniseed(path)


@pytest.mark.parametrize('fmt', [16, 212])
def test_wfdb(tmp_path, fmt):
    invalid = -2048 if fmt == 212 else -32768
    samples = [-1, 40, 15, invalid]
    path = tmp_path / '201.hea'
    path.write_text(f'201 2 360 2\n201.dat {fmt} 2(3)/mV 12 0 0 0 0 MLII\n'
                    f'201.dat {fmt} 4/mV 12 8 0 0 0 V1\n')
    if fmt == 16:
        packed = struct.pack('<4h', *samples)
    else:
        packed = bytes(v for a, b in zip(samples[::2], samples[1::2])
                       for v in (a & 255, ((a >> 8) & 15) | ((b >> 4) & 240), b & 255))
    path.with_suffix('.dat').write_bytes(packed)
    record = read_wfdb(path)
    assert record['channel_names'] == ['MLII', 'V1']
    assert record['adc'].dtype == np.dtype('int16')
    assert record['sampling_rate_hz'] == 360
    np.testing.assert_array_equal(record['adc'], np.array(samples).reshape(2, 2))
    np.testing.assert_allclose(record['physical'], [[-2., 8.], [6., np.nan]])


_TSF = ('@attribute series_name string\n@attribute start_timestamp date\n@frequency daily\n'
        '@horizon 2\n@missing true\n@equallength false\n@data\n'
        'A:1900-01-01 00-00-00:1,2,3\nB:1900-01-01 00-00-00:4,5\n'
        'C:1900-01-01 00-00-00:1.25,?,3.5\nD:1900-01-01 00-00-00:9007199254740999,9007199254741001\n')


def test_tsf_and_xlsx(tmp_path):
    path = tmp_path / 'm4_monthly.tsf'
    path.write_text(_TSF)
    reader = iter_tsf_series(path)
    records = list(reader)
    assert reader.metadata == dict(frequency='daily', horizon=2, missing=True, equallength=False)
    assert records[1][:2] == ('B', '1900-01-01 00-00-00')
    assert np.isnan(records[2][2][1])
    assert int(records[3][2][0]) == 9007199254740999
    xlsx = tmp_path / 'retail.xlsx'
    ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    with ZipFile(xlsx, 'w') as z:
        z.writestr('xl/sharedStrings.xml', f'<sst xmlns="{ns}"><si><r><t>Quan</t></r><r><t>tity</t></r></si></sst>')
        z.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData><row>'
                   '<c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>Price</t></is></c>'
                   '</row><row><c r="A2"><v>-2</v></c><c r="C2"><v>4.25</v></c></row></sheetData></worksheet>')
    assert list(iter_xlsx_rows(xlsx, 1)) == [['Quantity', None, 'Price']]
    assert list(iter_xlsx_rows(xlsx))[1] == [-2, None, 4.25]


def _typed(path, names=None, **kwargs):
    spec = dict(path=str(path), format='npy')
    if names:
        spec['columns'] = names
    config = {k: kwargs.pop(k) for k in ('skip_rows', 'max_rows') if k in kwargs}
    return load(dict(input_mode='typed', source=dict(spec, **kwargs), **config))


@pytest.mark.parametrize('dtype', ['uint64', 'int64', 'int16', 'float32', 'float64'])
@pytest.mark.parametrize('layout', ['vector', 'matrix', 'timed'])
def test_reader_compatibility(tmp_path, dtype, layout):
    n = 2**63 + 7 if dtype == 'uint64' else -(2**60 + 3) if dtype == 'int64' else 2
    x = np.array([n, n + 1, n + 2], dtype=dtype)
    path = tmp_path / 'values' / 'v.npy'
    path.parent.mkdir()
    names, spec = ['a'], {}
    if layout == 'matrix':
        values, names = np.column_stack((x, x[::-1])), ['a', 'b']
    elif layout == 'timed':
        values = np.empty(3, dtype=[('timestamp', '<i8'), ('start_timestamp', '<i8'), ('a', np.dtype(dtype).newbyteorder('<'))])
        values['timestamp'], values['start_timestamp'], values['a'] = [1000, 5000, 9000], 100, x
        spec = {key: {'column': col, 'unit': 'unix_ms'} for key, col in [('time', 'timestamp'), ('start_time', 'start_timestamp')]}
    else:
        values = x
    np.save(path, values)
    prepared = _typed(path, names, skip_rows=1, **spec)
    assert prepared.shape == (2, len(names))
    np.testing.assert_array_equal(np.frombuffer(prepared.values, dtype=dtype)[::len(names)], x[1:])


def _manifest(out, representation):
    data = json.loads((out / ROOTS[representation] / 'canonical_manifest.json').read_text())
    assert data['representation'] == representation
    return data['datasets']


def _from_entry(out, representation, entry, **kwargs):
    spec = dict(path=str(out / ROOTS[representation] / entry['path']), format='npy',
                dtype=entry['dtype'], columns=entry['columns'], missing=entry['missing_rule'])
    if entry['has_time_axis']:
        spec['time'] = dict(column='timestamp', unit='unix_ms')
    return load(dict(input_mode='typed', source=spec, **kwargs), need_masks=True, apply_operations=False)


def _source(root, key, name, text):
    path = root / key / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_four_root_publication_and_audit(tmp_path, monkeypatch):
    from hashlib import file_digest

    from analysis.etl import binary_sources

    raw, out, merge = (tmp_path / name for name in ('raw', 'out', 'merge'))
    _source(raw, 'TFB-Monash', 'm4_monthly.tsf', _TSF)
    _source(raw, 'AMPds2', 'Weather_Billing.csv',
            'UNIX_TS,Pt,P,Q\n1700000000,9007199254740999,1.5,3.2\n'
            '1700000060,?,?,4.5\n1700000120,9007199254741001,2.5,5.3\n1700000180,9007199254741002,3.5,6.3\n')
    _source(raw, 'LW-precipitation', 'weather.csv', 'snow_depth,sunshine\n1,1\n?,2\n5,4\n')
    _source(raw, 'City-temp', 'city.txt', 'Chicago,2024-01-01,15.2\nChicago,2024-01-02,-99\nChicago,2024-01-03,17.3\n')
    _source(raw, 'Dodgers-loop', 'loop.csv', 'timestamp,count\n2024-01-01T00:00:00,-99\n'
            '2024-01-01T00:05:00,-1\n2024-01-01T00:10:00,8\n')
    _source(raw, 'Air-pressure', 'NEON.D01.ABBY.000.025.001.1min.basic.csv',
            'startDateTime,staPresMean,staPresMin\n2024-01-01T00:00:00,1,0\n'
            '2024-01-01T00:01:00,,1\n2024-02-01T00:00:00,7,6\n')
    field = np.arange(24, dtype='<f8').reshape(3, 2, 4)
    field_path = _source(raw, 'SDR-Miranda', 'p.d64', '')
    field.tofile(field_path)
    monkeypatch.setitem(binary_sources._SDR, 'SDR-Miranda', (field.shape, '<f8'))
    _source(raw, 'PhysioNet-BIDMC', 'bidmc01.hea', 'bidmc01 1 125 4\nbidmc01.dat 16 2(0)/mV 16 0 0 0 0 ECG\n')
    (raw / 'PhysioNet-BIDMC' / 'bidmc01.dat').write_bytes(struct.pack('<4h', -32767, -32768, -32768, 0))
    merge.mkdir()
    for name in ('raw_merge.csv', 'raw_merge_summary.csv'):
        (merge / name).write_text('source,rows\nexample,1\n')
    manifest, reports = build(raw, out, workers=1, only=sorted(p.name for p in raw.iterdir()), raw_merge_dir=merge)
    assert {r['status'] for r in reports} == {'ok'}
    assert all(r['raw_records_read'] == sum(r[k] for k in ('retained_valid', 'missing_or_sentinel',
                                                           'excluded_meta_or_dup', 'parse_error')) for r in reports)
    groups = {rep: _manifest(out, rep) for rep in ROOTS}
    with (out / 'dataset_catalog.csv').open(newline='', encoding='utf-8') as stream:
        catalog_rows = list(csv.DictReader(stream))
    assert len({(r['publish_root'], r['relpath']) for r in catalog_rows}) == len(catalog_rows)
    assert {r['artifact_role'] for r in catalog_rows} <= {'data', 'mask', 'csv_mirror'}
    assert {r['publish_root'] for r in catalog_rows} == set(ROOTS.values())
    summary = (out / 'DATASET_SUMMARY.md').read_text()
    assert all(f'## {name}' in summary for name in ('publish_root × representation × view_type',
                                                        'domain × source_dataset × dtype × numeric_origin',
                                                        'layout × logical_dimensions × size_tier × has_timestamp',
                                                        'missing_origin × missing_kind × method'))
    assert all('file_size_bytes' in row for row in groups['v'] if row.get('path'))
    assert manifest['datasets'] == groups['v']
    clean = {e['dataset_id']: e for e in groups['v'] if e['pool'] == 'main'}
    assert all(not e['has_missing'] and e['missing_policy'] == 'none' for e in clean.values())
    assert all('segmented_clean' not in e['path'] for e in clean.values())
    assert all(e['slice_offset'] == 0 and e['slice_rows'] == e['row_count'] for e in clean.values())
    assert len({e['path'] for e in clean.values()}) == len(clean)
    assert len([e for e in clean.values() if e['source_dir'] == 'TFB-Monash']) == 3
    assert any(e['columns'] == ['sunshine'] and e['derived_from_multivariate'] for e in clean.values())
    assert all(e['columns'] != ['snow_depth'] for e in clean.values())
    main_tv = [e for e in groups['tv'] if e['pool'] == 'main']
    assert main_tv and {e['dataset_id'] for e in main_tv} == {k for k, e in clean.items() if e['temporal_class'] == 'timestamped'}
    for e in main_tv:
        v = clean[e['dataset_id']]
        assert v['path'] == e['path'] and e['v_bytes_verified'] and not v['has_time_axis']
        assert _from_entry(out, 'tv', e).values == _from_entry(out, 'v', v).values
    volume = next(e for e in groups['spatial'] if e['spatial_view'] == 'full_3d')
    assert volume['field_shape'] == list(field.shape) and volume['shape'] == [24]
    assert volume['order'] == 'C' and volume['n_elements'] == 24 and volume['value_bytes'] == field.nbytes
    np.testing.assert_array_equal(np.load(out / ROOTS['spatial'] / volume['path']), field.ravel(order='C'))
    plane = next(e for e in groups['spatial'] if 'parent_dataset_id' in e)
    assert plane['parent_dataset_id'] == volume['dataset_id'] and plane['slice_axis'] == 0 and plane['slice_index'] == 1
    np.testing.assert_array_equal(np.load(out / ROOTS['spatial'] / plane['path']), field[1])
    missing = groups['missing_suite']
    real = [e for e in missing if e['origin'] == 'real' and e['method'] == 'raw_missing' and e['representation'] == 'v']
    dodgers = next(e for e in real if e['source_dir'] == 'Dodgers-loop')
    city = next(e for e in real if e['source_dir'] == 'City-temp')
    assert dodgers['raw_missing_rule'] == {'kind': 'sentinel', 'value': -1}
    assert city['raw_missing_rule'] == {'kind': 'nan'}
    assert city['source_missing_rule'] == {'kind': 'sentinel', 'value': -99}
    legacy = next(e for e in groups['v'] if e['source_dir'] == 'City-temp' and e['pool'] == 'legacy_repro')
    assert legacy['missing_rule'] == {'kind': 'none'}
    assert not any(e['source_dir'] == 'Air-pressure' for e in clean.values())
    gaps = next(e for e in real if e['missing_kind'] == 'time_gap_only')
    assert gaps['time_gap_boundaries'] == [2] and gaps['valid_row_count'] == 3
    assert all(e['status'] == 'not_applicable' for e in missing if e['experiment_window_id'] == gaps['experiment_window_id']
               and e['method'] != 'raw_missing')
    wide = next(e for e in real if e['source_dir'] == 'AMPds2' and e['columns'] == ['Pt'])
    assert wide['dtype'] == 'uint64'
    assert wide['input_slots'] == 4 and wide['input_missing_count'] == 1
    assert wide['input_missing_rate'] == pytest.approx(0.25) and wide['missing_rate'] == pytest.approx(0.25)
    assert np.load(out / ROOTS['missing_suite'] / wide['path'])[[0, 2]].tolist() == [9007199254740999, 9007199254741001]
    measured = next(e for e in real if e['source_dir'] == 'AMPds2' and e['columns'] == ['P', 'Q'])
    assert measured['input_rows'] == 4 and measured['missing_counts'] == [1, 0]
    shifted = next(e for e in real if e['source_dir'] == 'PhysioNet-BIDMC' and e['dtype'] == 'uint16')
    assert shifted['valid_row_count'] == 2 and shifted['zero_ratio'] == shifted['max_zero_run'] == 0
    np.testing.assert_array_equal(np.load(out / ROOTS['missing_suite'] / shifted['mask_path'])[:, 0], [False, True, True, False])
    joint = next(e for e in real if e['columns'] == ['snow_depth', 'sunshine'])
    drop = next(e for e in missing if e['parent_dataset_id'] == joint['parent_dataset_id'] and e['method'] == 'drop_missing')
    np.testing.assert_array_equal(np.load(out / ROOTS['missing_suite'] / drop['path']), [[1, 1], [5, 4]])
    assert drop['missing_rate'] == 0 and drop['input_missing_rate'] > 0
    mirrors = [e for e in clean.values() if e.get('csv_path')]
    assert mirrors and any(e['dtype'] == 'uint64' for e in mirrors)
    for e in mirrors:
        actual = load(dict(input_mode='typed', source=dict(path=str(out / ROOTS['v'] / e['csv_path']),
                                                            format='csv', dtype=e['dtype'], header=True, columns=e['columns'])))
        assert actual.values == _from_entry(out, 'v', e).values and e['csv_round_trip_verified']
    fixtures = sorted((out / 'text_regression_fixtures').iterdir())
    assert len(fixtures) == 6 and all(len(p.read_text().splitlines()) == 257 for p in fixtures)
    for group in groups.values():
        assert all('text_regression' not in (e.get('path') or '') for e in group)
    records = out / 'publication_records'
    assert all((records / p.name).read_bytes() == p.read_bytes() for p in merge.iterdir())
    trace = [json.loads(line) for line in (records / 'transformation_trace.jsonl').read_text().splitlines()]
    artifacts = {p for folder in ROOTS.values() for p in (out / folder).rglob('*') if p.suffix in ('.npy', '.csv')}
    assert len(trace) == len(artifacts)
    assert {out / t['output_root'] / t['output_relpath'] for t in trace} == artifacts
    for t in trace:
        with (out / t['output_root'] / t['output_relpath']).open('rb') as stream:
            assert file_digest(stream, 'sha256').hexdigest() == t['sha256']
        assert t['steps'] and t['raw_merged_paths']
    with (records / 'reconciliation_report.csv').open(newline='') as stream:
        reconciled = list(csv.DictReader(stream))
    assert {e['source_file'] for e in reconciled if e['source_file']} == {
        p.relative_to(raw).as_posix() for p in raw.rglob('*') if p.is_file()}
    audit = (records / 'COVERAGE_AUDIT.md').read_text()
    assert '## Complete CSV mirrors' in audit and 'real, not_applicable' in audit
    for control in (e for e in groups['v'] if e['pool'] == 'shuffled_control'):
        parent = clean[control['control_of']]
        before, after = (np.load(out / ROOTS['v'] / item['path']).tolist() for item in (parent, control))
        assert sorted(before) == sorted(after) and parent['dtype'] == control['dtype']


def test_size_tiers_and_ultralong_emit_rows(tmp_path):
    pool = Pool(tmp_path / 'AMPds2', tmp_path / 'out', 'energy')
    for n in (999, 1_000, 10_000, 100_000, 1_000_005):
        emit_rows(pool, str(n), ['value'], [(None, (i,)) for i in range(n)], files=())
    assert [e['size_tier'] for e in pool.entries] == ['S0_tiny', 'S1_short', 'S2_medium', 'S3_long', 'S4_ultralong']
    last = pool.entries[-1]
    values = np.load(pool.root / ROOTS['v'] / last['path'])
    assert values.shape == (1_000_005,) and values[-1] == 1_000_004


def test_missing_suite_offline_online_and_parent_reference(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    _source(raw, 'SD-bench', 'clean.csv', 'a,b\n' + '\n'.join(f'{i/4:.2f},{-i/8:.3f}' for i in range(25)))
    _source(raw, 'SD-bench', 'real.csv', 'x,y\n?,1.5\n1.5,2.25\n?,?\n3.25,4.0\n')
    build(raw, out, workers=1, only=['SD-bench'])
    entries = _manifest(out, 'missing_suite')
    controls = [e for e in entries if e['method'] == 'control']
    assert controls and all(e['missing_rate'] == 0 and e['path'] is None and e['parent_dataset_id'] for e in controls)
    assert all((out / ROOTS['v'] / e['parent_relpath']).is_file() for e in controls)
    key = controls[0]['parent_dataset_id']
    cases = [e for e in entries if e['parent_dataset_id'] == key and e['method'] == 'raw_missing']
    assert {(e['target_missing_rate'], e['missing_pattern'], e['seed']) for e in cases} == {
        (r, p, seed) for r in (.01, .05, .10, .20) for p in ('random_point', 'contiguous_block') for seed in range(5)} | {(.20, 'multi_burst', seed) for seed in range(5)}
    raw_missing = {e['experiment_window_id']: e for e in entries if e['method'] == 'raw_missing'}
    cases_2d = [e for e in raw_missing.values() if e['origin'] == 'synthetic' and e['layout'] == '2d_values']
    assert {e['channel_sync'] for e in cases_2d} == {'synchronous', 'single_channel'}
    for e in cases_2d:
        mask = np.load(out / ROOTS['missing_suite'] / e['mask_path'])
        assert not (mask[0].any() or mask[-1].any())
        assert np.count_nonzero(mask.any(axis=0)) == (1 if e['channel_sync'] == 'single_channel' else 2)
    tested = set()
    for e in entries:
        if 'impute' not in e:
            continue
        source = raw_missing[e['experiment_window_id']]
        given = _from_entry(out, 'missing_suite', source)
        expected = impute(given, e['impute'])
        assert _from_entry(out, 'missing_suite', e).values == expected.values
        assert all(e[k] == expected.provenance['imputation'][k] for k in ('fill_rules', 'resolved_fill_values',
            'valid_counts', 'before_values_sha256', 'after_values_sha256'))
        assert e['mask_path'] == source['mask_path']
        tested.add(e['method'])
    assert tested == {'linear', 'forward_fill', 'backward_fill', 'zero', 'median', 'constant'}
    failed = next(e for e in entries if e['origin'] == 'real' and e['method'] == 'forward_fill' and e['status'] == 'not_applicable')
    assert failed['path'] is None and failed['reason'] in (out / 'publication_records' / 'COVERAGE_AUDIT.md').read_text()


def test_pamap_and_extracted_sources(tmp_path):
    raw, out, cache = (tmp_path / p for p in ('raw', 'out', 'cache'))
    _source(raw, 'INFORE-2019', 'FinancialData.rar', 'original financial archive')
    _source(raw, 'N-BaIoT', 'attacks.rar', 'original attack archive')
    lines = []
    for i in range(5):
        row = [str(i / 100), '1', '70' if i in (1, 3) else 'NaN', *([str(i + 1)] * 51)]
        if i == 2:
            row[4] = 'NaN'
        lines.append(' '.join(row))
    _source(raw, 'PAMAP2', 'subject101.dat', '\n'.join(lines))
    output = tmp_path / 'unextracted'
    _, skipped = build(raw, output, workers=1, only=['INFORE-2019', 'N-BaIoT'])
    assert all(r['skipped_unextracted'] == 1 for r in skipped)
    for duplicate in ('Stocks USA', 'Stocks_United_Kingdom', 'Stocks·Germany'):
        _source(cache, 'INFORE-2019', f'{duplicate}/history/duplicate.zip', 'duplicate')
    _source(cache, 'INFORE-2019', 'FinancialData/history/duplicate.zip-min', 'duplicate')
    history = cache / 'INFORE-2019' / 'FinancialData' / 'history'
    quotes = history.parent / 'quotes' / '20240101'
    quotes.mkdir(parents=True)
    with ZipFile(history / 'market.zip', 'w') as z:
        z.writestr('XYZ.his', '20240101,09:30:00,1,2,1,2,7\n20240101,09:31:00,2,3,2,3,8\n')
    with ZipFile(quotes / 'quotes.zip', 'w') as z:
        z.writestr('XYZ.txt', '20240101,09:30:00,1.5,9\n20240101,09:31:00,2.5,10\n')
    _source(cache, 'N-BaIoT', 'device/attack.csv', 'packet_size\n1\n2\n')
    _, reports = build(raw, out, workers=2, only=['PAMAP2', 'INFORE-2019', 'N-BaIoT'], extracted_cache=cache)
    by_source = {r['source_dir']: r for r in reports}
    assert {r['status'] for r in reports} == {'ok'}
    assert by_source['INFORE-2019']['skipped_duplicate'] == 4 and by_source['N-BaIoT']['extracted_from_cache'] == 2
    assert (raw / 'INFORE-2019' / 'FinancialData.rar').read_text() == 'original financial archive'
    assert (raw / 'N-BaIoT' / 'attacks.rar').read_text() == 'original attack archive'
    v = _manifest(out, 'v')
    tv = _manifest(out, 'tv')
    hr = next(e for e in v if e['columns'] == ['heart_rate'] and e['pool'] == 'main')
    assert hr['temporal_class'] == 'indexed' and np.load(out / ROOTS['v'] / hr['path']).tolist() == [70., 70.]
    assert all(e['source_dir'] != 'PAMAP2' for e in tv)
    assert {e['columns'][0] for e in tv if e['layout'] == 'structured_tv' and e['source_dir'] == 'INFORE-2019'} >= {'open', 'close', 'price'}
    real_hr = next(e for e in _manifest(out, 'missing_suite') if e['origin'] == 'real' and e['method'] == 'raw_missing'
                   and e['missing_kind'] == 'asynchronous_channel')
    assert real_hr['columns'] == ['heart_rate'] and real_hr['input_rows'] == 5 and real_hr['missing_counts'] == [3]
    imu = next(e for e in _manifest(out, 'missing_suite') if e['origin'] == 'real' and e['method'] == 'raw_missing'
               and e['columns'] == ['hand_acceleration_x'])
    assert imu['input_rows'] == 5 and imu['missing_counts'] == [1]
    assert any(e['columns'] == ['hand_acceleration_y'] and e['pool'] == 'main' for e in v)


def test_merge_reports_reference_published_inputs(tmp_path):
    from analysis.etl.merge_raw import merge_raw_versions

    old, new, merged, records, out = (tmp_path / name for name in ('old', 'new', 'merged', 'records', 'out'))
    original = _source(old, 'SD-bench', 'table.csv', 'a,b\n1,2\n2,3\n')
    changed = _source(new, 'SD-bench', 'table.csv', 'a,b\n4,5\n6,?\n')
    other = _source(old, 'SD-bench', 'shared.csv', 'value\n1\n2\n')
    _source(new, 'SD-bench', 'shared.csv', other.read_text())
    with pytest.raises(ValueError, match='1 unresolved'):
        merge_raw_versions([('old', old), ('new', new)], merged, records)
    assert not merged.exists()
    merge_raw_versions([('old', old), ('new', new)], merged, records,
                       resolutions={'SD-bench/table.csv': 'new'})
    build(merged, out, workers=1, only=['SD-bench'], raw_merge_dir=records)
    publication = out / 'publication_records'
    with (publication / 'raw_merge.csv').open(newline='') as stream:
        path_map = {r['merged_rel_path']: r['chosen_version'] for r in csv.DictReader(stream)}
    trace = [json.loads(line) for line in (publication / 'transformation_trace.jsonl').read_text().splitlines()]
    assert all(set(entry['raw_merged_paths']) <= path_map.keys() for entry in trace)
    assert path_map == {'SD-bench/shared.csv': 'old', 'SD-bench/table.csv': 'new'}
    assert original.read_text() == 'a,b\n1,2\n2,3\n' and changed.samefile(merged / 'SD-bench/table.csv')


def test_real_drop_rows_keeps_active_columns_and_times_across_batches(tmp_path):
    from analysis.etl.missing_suite import publish

    root = tmp_path / 'out'
    pool = Pool(tmp_path / 'Household-power', root, 'energy')
    rows = 65539
    values = np.full((rows, 2), 2., dtype='<f4')
    values[[65535, 65537], [0, 1]] = np.nan
    ticks = 1700000000000 + np.arange(rows, dtype='<i8') * 60_000
    pool.series('minute_samples', (values[:, 0], values[:, 1]), ['first', 'second'], times=ticks)
    entries = list(publish(root, pool.candidates, [], set()))
    folder = root / ROOTS['missing_suite']
    dropped = [r for r in entries if r['method'] == 'drop_missing' and r['representation'] == 'tv']
    assert {tuple(r['columns']) for r in dropped} == {('first',), ('first', 'second')}
    for row in dropped:
        mask = np.load(folder / row['mask_path'])
        kept = ~mask.any(axis=1)
        actual = np.load(folder / row['path'])
        np.testing.assert_array_equal(actual['timestamp'], ticks[kept])
        assert len(actual) == rows - len(row['columns'])
        assert row['observed_retention'] == (kept.sum() * mask.shape[1]) / (~mask).sum()


def test_synthetic_exhausted_integer_sentinel_keeps_mask_based_variants(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    _source(raw, 'SD-bench', 'uint8.csv', 'value\n' + '\n'.join(map(str, range(256))))
    build(raw, out, workers=1, only=['SD-bench'])
    selected = [e for e in _manifest(out, 'missing_suite') if e['origin'] == 'synthetic'
                and e.get('target_missing_rate') == 0.10 and e.get('missing_pattern') == 'random_point'
                and e.get('seed') == 0]
    rows = {e['method']: e for e in selected}
    raw_missing = rows['raw_missing']
    assert raw_missing['status'] == 'not_applicable' and raw_missing['path'] is None
    assert 'no unused integer sentinel' in raw_missing['reason']
    mask = np.load(out / ROOTS['missing_suite'] / raw_missing['mask_path'])[:, 0]
    original = np.arange(256, dtype='u1')
    np.testing.assert_array_equal(np.load(out / ROOTS['missing_suite'] / rows['drop_missing']['path']), original[~mask])
    original[mask] = 0
    assert _from_entry(out, 'missing_suite', rows['zero']).values == original.tobytes()


def test_precision_control_casts_and_gates(tmp_path):
    from analysis.etl.precision_control import publish

    root = tmp_path
    values = np.array([1.25, 2.5, 3.75], dtype=np.float64)
    path = root / 'datasets_final' / 'natural_continuous' / 'NoTS' / 'univariate' / 'S0_tiny' / 'parent.npy'
    path.parent.mkdir(parents=True)
    np.save(path, values)
    integer_path = root / 'datasets_final' / 'natural_continuous' / 'NoTS' / 'univariate' / 'S0_tiny' / 'integer.npy'
    np.save(integer_path, np.array([1, 2, 3], dtype=np.int16))
    shared = dict(view='natural_continuous', pool='main', representation='v', domain='test',
                  source_dir='source', entity_id='entity', split_group='subject-1', shape=[3], columns=['value'],
                  row_count=3, n_elements=3, has_missing=False, time_semantics='non_temporal',
                  size_tier='S0_tiny', source_files=[], provenance_transform='native')
    entries = [dict(shared, dataset_id='float', path=path.relative_to(root / 'datasets_final').as_posix(),
                    dtype='float64'),
               dict(shared, dataset_id='integer', path=integer_path.relative_to(root / 'datasets_final').as_posix(),
                    dtype='int16')]
    result = publish(root, entries)
    by_mode = {item['variant']: item for item in result}
    assert {'float32', 'float16', 'int_widened'} <= by_mode.keys()
    assert by_mode['float32']['split_group'] == by_mode['float16']['split_group'] == 'subject-1'
    assert by_mode['int_widened']['numeric_origin'] == 'widened_from_int16'
    assert by_mode['float32']['cast_changed_count'] == 0
    assert np.load(root / 'datasets_final' / by_mode['int_widened']['path']).dtype == np.dtype('int64')


def test_forecast_ld_and_cross_source_adapters(tmp_path):
    import bz2

    from analysis.etl.extra_sources import forecast_ts, public_bi, vehicle_charge

    forecast = tmp_path / 'Forecast_TS'
    forecast.mkdir()
    (forecast / 'ETTh1.csv').write_text('date,a,b\n2020-01-01 00:00:00,1.5,2\n2020-01-01 01:00:00,3,4\n')
    (forecast / 'LD2011.txt').write_text('"";"MT_001";"MT_002"\n"2011-01-01 00:15:00";"1,269";"2,5"\n"2011-01-01 00:30:00";"3,4";"4,5"\n')
    pool = Pool(forecast, tmp_path / 'out', 'mixed_forecasting')
    forecast_ts(pool)
    assert any(item['layout'] == '2d_values' and item['has_time_axis'] is False for item in pool.entries)
    assert any(item.get('time_semantics') == 'regular_exact' for item in pool.entries)
    ld = next(item for item in pool.entries if 'LD2011' in item['entity_id'] and item['representation'] == 'v')
    assert ld['shape'] == [2, 2]
    assert pool.parse_stats['Forecast_TS/LD2011.txt']['decimal'] == ','
    np.testing.assert_allclose(np.load(tmp_path / 'out' / ROOTS['v'] / ld['path']), [[1.269, 2.5], [3.4, 4.5]])

    public = tmp_path / 'PublicBI-Arade'
    public.mkdir()
    with bz2.open(public / 'table.csv.bz2', 'wt') as stream:
        stream.write('1|null|3.5\n2|4|5.5\n')
    pb = Pool(public, tmp_path / 'out2', 'business')
    public_bi(pb)
    assert len(pb.entries) == 2 and len(pb.candidates) == 1

    vehicles = tmp_path / 'Vehicle-charge'
    (vehicles / 'archive (34)').mkdir(parents=True)
    (vehicles / 'archive (34)' / 'archive.csv').write_text('date;energy\n01.02.2020 10:00;0,3\n01.02.2020 11:00;0,5\n')
    (vehicles / 'ev_charging_patterns.csv').write_text('date,energy\n2020-02-01 10:00:00,1.25\n2020-02-01 11:00:00,2.5\n')
    vp = Pool(vehicles, tmp_path / 'out3', 'transportation')
    vehicle_charge(vp)
    assert len(vp.entries) == 4
    assert all(item['time_semantics'] == 'regular_exact' for item in vp.entries)


def test_pems_three_views_and_qmc_4d(tmp_path, monkeypatch):
    from analysis.etl import binary_sources

    source = tmp_path / 'raw' / 'TFB-PEMS'
    source.mkdir(parents=True)
    values = np.arange(24, dtype=np.float64).reshape(4, 3, 2)
    np.savez(source / 'PEMS03.npz', data=values)
    out = tmp_path / 'out'
    build(source.parent, out, workers=1, only=['TFB-PEMS'])
    native = [item for item in _manifest(out, 'v') if item['pool'] == 'main']
    tensors = [item for item in native if item.get('layout') == '3d_temporal_tensor']
    views = [item for item in native if item.get('parent_dataset_id')]
    assert len(tensors) == 1 and len(views) == 4
    assert {item['split_group'] for item in native} == {tensors[0]['split_group']}
    assert tensors[0]['axis_order'] == ['time', 'sensor', 'feature']
    assert sum(item.get('sensor_index') is not None for item in views) == 3
    assert _manifest(out, 'tv') == []
    for item in native:
        payload = np.load(out / ROOTS['v'] / item['path'])
        assert payload.dtype == np.dtype('<f8')
        assert item['path'].startswith('natural_continuous/indexed/')
        if item is tensors[0]:
            np.testing.assert_array_equal(payload, values)
        elif item.get('flatten_order'):
            assert item['columns'] == ['s0__f0', 's0__f1', 's1__f0', 's1__f1', 's2__f0', 's2__f1']
            np.testing.assert_array_equal(payload, values.reshape(4, 6))
        else:
            np.testing.assert_array_equal(payload, values[:, item['sensor_index'], :])

    qmc = tmp_path / 'SDR-QMCPack'
    qmc.mkdir()
    shape = (2, 3, 4, 5)
    field = np.arange(np.prod(shape), dtype='<f4').reshape(shape)
    field.tofile(qmc / 'fixture.f32')
    monkeypatch.setitem(binary_sources._SDR, 'SDR-QMCPack', (shape, '<f4'))
    spatial = Pool(qmc, tmp_path / 'qout', 'scientific_simulation')
    binary_sources.scientific(spatial)
    volume = next(item for item in spatial.entries if item.get('spatial_view') == 'full_4d')
    assert volume['field_shape'] == list(shape) and 'volumes_4d' in volume['path']
    assert volume['zfp_field_shape'] == list(reversed(shape))
    sliced = next(item for item in spatial.entries if item.get('spatial_view') == 'central_3d_slice')
    assert sliced['parent_dataset_id'] == volume['dataset_id'] and sliced['slice_index'] == 1
    assert sliced['field_shape'] == list(shape[1:])
    for item, expected in ((volume, field), (sliced, field[1])):
        assert item['path'].startswith('Spatial_Field/')
        np.testing.assert_array_equal(np.load(tmp_path / 'qout' / ROOTS['spatial'] / item['path']), expected.ravel())


def test_geolife_mocap_and_iot_temperature_parsers(tmp_path):
    from analysis.etl.extra_sources import cmu_mocap, geolife, iot_temperatures

    geo = tmp_path / 'GeoLife'
    trajectory = geo / 'Data' / '001' / 'Trajectory' / 'one.plt'
    trajectory.parent.mkdir(parents=True)
    trajectory.write_text('header\n' * 6 + '39.1,116.2,0,50,39744.1201967593,2008-10-23,02:53:05\n'
                          '39.2,116.3,0,55,39744.1208912037,2008-10-23,02:54:05\n'
                          '39.3,116.4,0,50,40000,2008-10-23,02:55:05\n')
    gp = Pool(geo, tmp_path / 'gout', 'transportation')
    geolife(gp)
    assert gp.entries and gp.entries[0]['columns'] == ['latitude', 'longitude', 'altitude_ft']
    assert gp.entries[0]['row_count'] == 2
    assert gp.parse_stats['GeoLife/Data/001/Trajectory/one.plt']['parse_error'] == 1

    mocap = tmp_path / 'CMU-Mocap'
    motion = mocap / 'subject' / 'walk.bvh'
    motion.parent.mkdir(parents=True)
    motion.write_text('HIERARCHY\nROOT Hips\nCHANNELS 2 Xposition Yposition\nMOTION\nFrames: 2\nFrame Time: 0.01\n0 1\n2 3\n')
    mp = Pool(mocap, tmp_path / 'mout', 'human_activity')
    cmu_mocap(mp)
    assert mp.entries[0]['sampling_rate_hz'] == 100
    assert mp.parse_stats['CMU-Mocap/subject/walk.bvh']['excluded_meta_or_dup'] == 6

    iot = tmp_path / 'IoT-Temperatures'
    iot.mkdir()
    (iot / 'temps.csv').write_text('Room,In/Out,Date,Temperature\nA,In,02-01-2020 10:00,20.5\nA,In,02-01-2020 09:00,19.5\n')
    ip = Pool(iot, tmp_path / 'iout', 'sensor_network')
    iot_temperatures(ip)
    v_entry = next(item for item in ip.entries if item['representation'] == 'v')
    assert v_entry['row_count'] == 2
    assert v_entry['source_rows'] == [[0, 3], [0, 2]]
    assert np.load(tmp_path / 'iout' / ROOTS['v'] / v_entry['path']).tolist() == [19.5, 20.5]


def test_duplicate_and_deferred_source_audit(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    _source(raw, 'Forecast_TS', 'ETTh1.csv', 'date,value\n2020-01-01 00:00:00,1\n2020-01-01 01:00:00,2\n')
    _source(raw, 'ETT-Benchmark', 'ETTh1.csv', 'date,value\n2020-01-01 00:00:00,1.0\n2020-01-01 01:00:00,2\n')
    _source(raw, 'Forecast_TS', 'electricity.csv', 'date,value\n2020-01-01 00:00:00,1\n')
    _source(raw, 'TFB-Multivariate', 'electricity.csv', 'date,value\n2020-01-01 00:00:00,1\n')
    _source(raw, 'Forecast_TS', 'weather.csv', 'date,value\n2020-01-01,9\n')
    _source(raw, 'TFB-Multivariate', 'weather.csv', 'date,value\n2020-01-01,10\n')
    _source(raw, 'TFB-Multivariate', 'solar_AL.txt', '1,2,3\n4,5,6\n')
    _source(raw, 'TFB-Forecasting-Bundle', 'series.csv', 'date,data,cols\n')
    build(raw, out, workers=1, only=['Forecast_TS', 'ETT-Benchmark', 'TFB-Multivariate'])
    audit = [json.loads(line) for line in (out / 'publication_records' / 'source_parse_audit.jsonl').read_text().splitlines()]
    states = {row['raw_relpath']: row for row in audit}
    assert states['ETT-Benchmark/ETTh1.csv']['status'] == 'skipped_duplicate'
    assert states['TFB-Multivariate/electricity.csv']['status'] == 'skipped_duplicate'
    assert states['TFB-Forecasting-Bundle/series.csv']['status'] == 'deferred_excluded'
    with (out / 'publication_records' / 'reconciliation_report.csv').open(newline='') as stream:
        report = list(csv.DictReader(stream))
    assert any(row.get('source_file') == 'ETT-Benchmark/ETTh1.csv' and row.get('skipped_duplicate') == '1' for row in report)
    assert any(row.get('source_file') == 'TFB-Forecasting-Bundle/series.csv' for row in report)
    assert any(item['source_dir'] == 'TFB-Multivariate' and item['entity_id'] == 'solar_AL'
               for item in _manifest(out, 'v'))
    assert states['TFB-Multivariate/weather.csv']['status'] == 'ok'
    assert states['ETT-Benchmark/ETTh1.csv']['duplicate_of'] == 'Forecast_TS/ETTh1.csv'
    parsed = states['Forecast_TS/ETTh1.csv']
    assert parsed['parsed_rows'] == parsed['retained_valid'] == parsed['parsed_values'] == 2
    assert parsed['raw_records_read'] == 3 and parsed['parse_error'] == 0


def test_forecast_wide_tv_and_missing_row_audit(tmp_path):
    from analysis.etl.extra_sources import forecast_ts
    from analysis.etl.missing_suite import publish

    root = tmp_path / 'out'
    columns = [f'sensor_{index:03}' for index in range(862)]
    _source(tmp_path, 'Forecast_TS', 'traffic.csv',
            ','.join(['date', *columns]) + '\n' + '2020-01-01,' + ','.join(['1.25'] * len(columns)) + '\n')
    _source(tmp_path, 'Forecast_TS', 'exchange_rate.csv', 'date,x\n1990/1/2 0:00,NA\n'
            '1990/1/1 0:00,2.5\nnot_a_date,0\n')
    pool = Pool(tmp_path / 'Forecast_TS', root, 'mixed_forecasting')
    forecast_ts(pool)
    tv = next(item for item in pool.entries if item['representation'] == 'tv')
    stored = np.load(root / ROOTS['tv'] / tv['path'], max_header_size=65_536)
    assert stored.dtype.names == ('timestamp', *columns)
    assert stored['timestamp'][0] == 1_577_836_800_000
    assert stored[columns[-1]][0] == 1.25
    variants = list(publish(root, pool.candidates, [], set()))
    raw_tv = next(item for item in variants if item['method'] == 'raw_missing' and item['representation'] == 'tv')
    assert raw_tv['input_slots'] == 2 and raw_tv['missing_rate'] == 0.5
    parsed = pool.parse_stats['Forecast_TS/exchange_rate.csv']
    assert [parsed[key] for key in ('retained_valid', 'missing_or_sentinel', 'parse_error', 'excluded_meta_or_dup')] == [1, 1, 1, 1]


def test_parse_audit_counts_archive_members_and_duplicate_timestamp_rows(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    archive = raw / 'UCR-2018' / 'inputs.zip'
    archive.parent.mkdir(parents=True)
    with ZipFile(archive, 'w') as zip_file:
        zip_file.writestr('A/Demo_TRAIN.tsv', '1\t1\t2\t3\ninvalid\t9\n')
        zip_file.writestr('A/Demo_TEST.tsv', '1\t3\t4\t5\n1\t?\t9\n\n')
        zip_file.writestr('README.txt', 'metadata\n')
    for day, content in [(1, '2020-01-01T00:00:00,1\n'),
                         (2, '2020-01-01T00:00:00,2\n2020-01-01T00:01:00,NA\nbad,3\n')]:
        _source(raw, 'Air-pressure', f'NEON.D01.ABBY.000.025.001.1min.basic.{day}.csv',
                'startDateTime,staPresMean\n' + content)
    build(raw, out, workers=1, only=['UCR-2018', 'Air-pressure'])
    records = out / 'publication_records'
    audit = [json.loads(line) for line in (records / 'source_parse_audit.jsonl').read_text().splitlines()]
    entries = {(row['raw_relpath'], row.get('raw_member')): row for row in audit}
    assert len(entries) == len(audit)
    columns = ('raw_records_read', 'retained_valid', 'excluded_meta_or_dup', 'missing_or_sentinel', 'parse_error')

    def counts(path, member=None):
        return tuple(entries[path, member][column] for column in columns)

    path = 'UCR-2018/inputs.zip'
    assert counts(path, 'A/Demo_TRAIN.tsv') == (2, 1, 0, 0, 1)
    assert counts(path, 'A/Demo_TEST.tsv') == (3, 1, 1, 1, 0)
    assert counts(path, 'README.txt') == (0, 0, 0, 0, 0)
    assert counts(path) == (5, 2, 1, 1, 1)
    assert counts('Air-pressure/NEON.D01.ABBY.000.025.001.1min.basic.1.csv') == (2, 1, 1, 0, 0)
    assert counts('Air-pressure/NEON.D01.ABBY.000.025.001.1min.basic.2.csv') == (4, 0, 2, 1, 1)
    with (records / 'reconciliation_report.csv').open(newline='') as stream:
        archive_row = next(row for row in csv.DictReader(stream) if row.get('source_file') == path)
    assert archive_row['raw_records_read'] == '5'
