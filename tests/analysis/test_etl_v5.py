import bz2
from collections import Counter
import json
from zipfile import ZipFile

import numpy as np
import pytest

from analysis.etl import binary_sources, catalog, extra_sources, missing_suite, precision_control, sequence_sources
from analysis.etl.build_canonical_pool import _jitter_ooo_controls, _missing_parents, _write_publications, build
from analysis.etl.pool import ROOTS, Pool
from tscb.inputs.published_dataset import resolve_published


def fixture(pool, name, text):
    path = pool.source / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def load(pool, entry):
    return np.load(pool.root / ROOTS[entry['representation']] / entry['path'], allow_pickle=False)


def test_compact_statistics_cover_entire_stream(tmp_path):
    pool = Pool(tmp_path / 'Forecast_TS', tmp_path / 'out', 'energy')
    values = np.zeros((1_100_000, 2), dtype='f8')
    values[550_000:, 0] = 1.125
    values[:, 1] = values[:, 0] * 3
    one = pool.emit('stream', values, compact_stats=True)
    two = pool.emit('repeat', values, compact_stats=True)
    assert one['stats_sample_rows'] == 16 * 4096
    assert one['zero_ratio'] == .5 and one['max_zero_run'] == 4096
    assert one['acf1'] == pytest.approx(4095 / 4096)
    assert one['beta_max'] == 3 and one['beta_mean'] == pytest.approx(1.5)
    assert one['pc1_var_ratio'] == pytest.approx(1)
    assert all(one[key] == two[key] for key in ('acf1', 'zero_ratio', 'beta_mean', 'pc1_var_ratio'))


@pytest.mark.parametrize(('unit', 'scale'), [('unix_ms', 1), ('unix_us', 1000), ('unix_ns', 1_000_000)])
def test_time_units_and_control_variants(tmp_path, unit, scale):
    pool = Pool(tmp_path / 'Forecast_TS', tmp_path / 'out', 'energy')
    values = np.arange(201, dtype='i4')
    ticks = (1_600_000_000_000 + values.astype('i8') * 100) * scale
    v = pool.emit('load', values, times=ticks, time_unit=unit, split_group='grid/one')
    tv = pool.entries[-1]
    assert v['etl_version'] == '5.0.0' and v['temporal_class'] == 'timestamped'
    assert tv['time_unit'] == unit and tv['sampling_rate_hz'] == 10
    assert tv['path'].startswith('natural_continuous/timestamped/')
    np.testing.assert_array_equal(load(pool, tv)['timestamp'], ticks)
    controls = list(_jitter_ooo_controls(pool.root, [tv]))
    assert len(controls) == 5
    for entry in controls:
        stored = load(pool, entry)
        assert entry['parent_dataset_id'] == v['dataset_id'] and entry['split_group'] == 'grid/one'
        assert entry['path'].startswith('jitter_ooo_control/') and entry['time_unit'] == unit
        assert entry['view'] == entry['pool'] == 'jitter_ooo_control'
        if entry['variant'].startswith('jitter'):
            delta = stored['timestamp'] - ticks
            assert np.any(delta) and max(abs(delta)) <= entry['jitter_bound_ms'] * scale
            assert entry['raw_out_of_order_count'] == 0
            np.testing.assert_array_equal(stored['value_1'], values)
        else:
            assert entry['raw_out_of_order_ratio'] == entry['target_out_of_order_ratio']
            assert np.max(abs(stored['value_1'] - values)) == 1
            np.testing.assert_array_equal(stored['timestamp'], ticks[stored['value_1']])
    (pool.root / 'publication_records').mkdir()
    for folder in ROOTS.values():
        (pool.root / folder).mkdir(exist_ok=True)
    _write_publications(pool.root, dict(v=[v], tv=[tv, *controls], spatial=[], missing_suite=[]))
    assert resolve_published(pool.root / ROOTS['tv'] / tv['path']).time == dict(column='timestamp', unit=unit)


def test_monash_actual_filenames(tmp_path):
    pool = Pool(tmp_path / 'TFB-Monash', tmp_path / 'out', 'energy')
    header = '@attribute series_name string\n@frequency 10_minutes\n@equallength true\n@data\n'
    for stem in ('solar_4_seconds', 'wind_4_seconds', 'australian_electricity_demand'):
        fixture(pool, stem + '_dataset.tsf', header + ''.join(f'T{i}:' + ','.join(['1'] * (i + 1)) + '\n' for i in range(10)))
    fixture(pool, 'solar_10_minutes_dataset.tsf', header + ''.join(f'T{i}:' + ','.join(['1'] * 1000) + '\n' for i in range(2)))
    sequence_sources.monash(pool)
    for stem in ('solar_4_seconds', 'wind_4_seconds', 'australian_electricity_demand'):
        assert sorted(e['row_count'] for e in pool.entries if stem in e['entity_id']) == list(range(3, 11))
    assert any('solar_10_minutes' in e['entity_id'] and e['shape'] == [1000, 2] for e in pool.entries)


def test_ucr_curated_categories_and_fallback(tmp_path):
    expected = {
        'health': 'ECG5000 ECG200 ECGFiveDays TwoLeadECG',
        'industrial': 'FordA FordB Wafer Beef Coffee Strawberry',
        'energy': 'ElectricDevices ACSF1 FreezerRegularTrain HouseTwenty PowerCons ItalyPowerDemand',
        'environment_earth': 'Earthquakes StarLightCurves InsectWingbeatSound Lightning2 MoteStrain SonyAIBORobotSurface1',
        'transportation': 'MelbournePedestrian Plane Chinatown',
        'human_activity': 'CricketX GunPoint UWaveGestureLibraryAll',
    }
    domains = {name: domain for domain, names in expected.items() for name in names.split()}
    pool = Pool(tmp_path / 'UCR-2018', tmp_path / 'out', 'general_benchmark')
    pool.source.mkdir()
    with ZipFile(pool.source / 'archive.zip', 'w') as archive:
        for name in sorted([*domains, 'AAAA', 'Trace']):
            for split in ('TRAIN', 'TEST'):
                archive.writestr(f'{name}/{name}_{split}.tsv', '2\t4\t8\n')
    sequence_sources.ucr(pool)
    assert len(pool.entries) == 56 and pool.counts['excluded_meta_or_dup'] == 4
    for entry in pool.entries:
        name, split, _ = entry['entity_id'].split('__')
        assert entry['domain'] == domains[name] and entry['temporal_class'] == 'indexed'
        assert json.loads((pool.root / entry['label_path']).read_text()) == dict(task='classification', label=2, split=split)
    fallback = Pool(tmp_path / 'other' / 'UCR-2018', pool.root, 'general_benchmark')
    for index in reversed(range(30)):
        fixture(fallback, f'Sample{index:02}_TEST.tsv', '1,2,3\n')
    sequence_sources.ucr(fallback)
    assert [e['entity_id'].split('__')[0] for e in fallback.entries] == [f'Sample{i:02}' for i in range(28)]


def test_har_selects_across_subjects(tmp_path):
    pool = Pool(tmp_path / 'UCI-HAR', tmp_path / 'out', 'human_activity')
    people = [1] * 15 + list(range(2, 15))
    for split, subjects in [('train', people), ('test', [15])]:
        fixture(pool, f'{split}/y_{split}.txt', '1\n' * len(subjects))
        fixture(pool, f'{split}/subject_{split}.txt', ''.join(f'{p}\n' for p in subjects))
        for axis in 'xyz':
            fixture(pool, f'{split}/Inertial Signals/body_acc_{axis}_{split}.txt', '1.0 2.0 3.0\n' * len(subjects))
    sequence_sources.har(pool)
    assert len(pool.entries) == 15 and pool.counts['excluded_meta_or_dup'] == 14
    for e in pool.entries:
        meta = json.loads((pool.root / e['label_path']).read_text())
        assert meta == e['downstream_meta']
        assert meta['split'] == ('test' if meta['subject_id'] == 15 else 'train')
        assert e['split_group'] == f'UCI-HAR/subject_{meta["subject_id"]}'


def test_physionet_native_joint_and_subject_groups(tmp_path):
    pool = Pool(tmp_path / 'PhysioNet-MIT-BIH', tmp_path / 'out', 'health')
    for record in ('201', '202'):
        path = fixture(pool, f'{record}.hea', f'{record} 2 360 3\n{record}.dat 16 2/mV 16 0 0 0 0 MLII\n'
                       f'{record}.dat 16 4/mV 16 0 0 0 0 V1\n')
        data = np.array([[1, 4], [-3, 5], [2, -6]], dtype='<i2')
        data.tofile(path.with_suffix('.dat'))
    binary_sources.physionet(pool)
    assert {e['split_group'] for e in pool.entries} == {'PhysioNet-MIT-BIH/201'}
    joint = {e['numeric_origin']: e for e in pool.entries if e['shape'] == [3, 2]}
    assert len(pool.entries) == 18 and len(joint) == 3
    for origin, array in [('integer_adc', data), ('offset_integer_adc', (data.astype('i4') + 32768).astype('u2')),
                          ('calibrated_adc', data / [2, 4])]:
        e = joint[origin]
        assert e['dtype'] == array.dtype.name and not e['derived_from_multivariate']
        np.testing.assert_array_equal(load(pool, e), array)
        for c, column in enumerate(e['columns']):
            scalar = next(item for item in pool.entries if item['numeric_origin'] == origin and item['columns'] == [column])
            assert scalar['derived_from_multivariate']
            np.testing.assert_array_equal(load(pool, scalar), array[:, c])


def test_seismic_widening_only_in_precision_control(tmp_path, monkeypatch):
    pool = Pool(tmp_path / 'IRIS-Seismic-Raw', tmp_path / 'out', 'environment_earth')
    fixture(pool, 'signal.mseed', '')
    monkeypatch.setattr(binary_sources, 'read_miniseed', lambda _: [
        dict(net='IU', sta='ANMO', loc='00', cha=axis, sampling_rate_hz=40, encoding=3,
             start_unix_us=1_234_567, samples=np.arange(6, dtype='i4')) for axis in ('BHZ', 'BH1', 'BH2')])
    binary_sources.seismic(pool)
    assert len(pool.entries) == 4 and {e['dtype'] for e in pool.entries} == {'int32'}
    assert any(e['shape'] == [6, 3] for e in pool.entries)
    widened = precision_control.publish(pool.root, pool.entries)
    assert len(widened) == 4 and all(e['dtype'] == 'int64' and e['path'].startswith('precision_control/int_widened/') for e in widened)


def test_generic_parse_audit_and_raw_order(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    pool = Pool(raw / 'City-temp', out, 'environment_earth')
    fixture(pool, 'city.csv', 'city,date,temperature\nA,2024-01-03,3\nA,2024-01-01,1\n'
            'A,2024-01-02,bad\nA,2024-01-04,18446744073709551616\nA,2024-01-05,5\n')
    manifest, reports = build(raw, out, only=['City-temp'], workers=1)
    assert reports[0]['parse_error'] == 2 and reports[0]['missing_or_sentinel'] == 0
    parsed = json.loads((out / 'publication_records/source_parse_audit.jsonl').read_text().splitlines()[0])
    assert parsed['parse_error'] == 2
    entry = next(e for e in manifest['datasets'] if e['pool'] == 'main')
    assert (entry['raw_out_of_order_count'], entry['raw_out_of_order_ratio']) == (1, .5)
    np.testing.assert_array_equal(load(pool, entry), [1, 3, 5])


def test_iot_temperature_real_headers_and_sorted_groups(tmp_path):
    pool = Pool(tmp_path / 'IoT-Temperatures', tmp_path / 'out', 'environment_earth')
    fixture(pool, 'IOT-temp.csv', 'id,room_id/id,noted_date,temp,out/in\n'
            'a,Room A,08-12-2018 09:30,24,In\nb,Room A,08-12-2018 09:00,22,In\n'
            'c,Room A,08-12-2018 09:00,31,Out\nd,Room B,08-12-2018 09:00,30,In\n')
    extra_sources.iot_temperatures(pool)
    assert pool.counts['parse_error'] == 0 and pool.counts['retained_valid'] == 4
    entries = {e['entity_id']: e for e in pool.entries if e['representation'] == 'tv'}
    assert set(entries) == {'Room A__In', 'Room A__Out', 'Room B__In'}
    entry = entries['Room A__In']
    assert (entry['raw_out_of_order_count'], entry['raw_out_of_order_ratio']) == (1, 1.)
    data = load(pool, entry)
    np.testing.assert_array_equal(data['temperature'], [22, 24])
    assert data['timestamp'][0] == 1_544_259_600_000


def test_public_bi_native_types_and_parse_errors(tmp_path):
    pool = Pool(tmp_path / 'PublicBI-Arade', tmp_path / 'out', 'commerce_economics')
    path = fixture(pool, 'table.csv.bz2', '')
    with bz2.open(path, 'wt') as stream:
        stream.write('1|-9007199254740999|18446744073709551615|1.5|9|text\n'
                     '2|-9007199254741001|9223372036854775809|2|NULL|text\n'
                     'oops|0|0|0|0|text\n1|2\n'
                     '1|18446744073709551616|0|0|0|text\n')
    extra_sources.public_bi(pool)
    assert pool.counts == dict(retained_valid=1, excluded_meta_or_dup=0, parse_error=3, missing_or_sentinel=1)
    expectations = [('int32', [1, 2]), ('int64', [-9007199254740999, -9007199254741001]),
                    ('uint64', [18446744073709551615, 9223372036854775809]), ('float64', [1.5, 2.0])]
    for entry, (dtype, expected) in zip(pool.entries, expectations, strict=True):
        assert entry['dtype'] == dtype and entry['temporal_class'] == 'non_temporal'
        assert entry['path'].startswith('natural_continuous/non_temporal/')
        assert load(pool, entry).tolist() == expected
    assert pool.candidates[0][0]['dtype'] == 'int32'


def test_vehicle_parse_errors_and_cadence_gap(tmp_path):
    pool = Pool(tmp_path / 'Vehicle-charge', tmp_path / 'out', 'transportation')
    fixture(pool, 'archive (34)/charges.csv', 'date;energy\n01.02.2020 10:00;1,25\n01.02.2020 13:00;4,75\n'
            '01.02.2020 11:00;2,25\n01.02.2020 12:00;bad\n')
    extra_sources.vehicle_charge(pool)
    assert pool.counts['parse_error'] == 1
    v = next(e for e in pool.entries if e['representation'] == 'v')
    assert v['gap_count'] == v['max_gap_steps'] == v['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(load(pool, v).ravel(), [1.25, 2.25, 4.75])


def test_classic_sales_and_intel_formats(tmp_path):
    classic = Pool(tmp_path / 'Classic-TS-Reduction', tmp_path / 'out', 'energy')
    fixture(classic, 'Electric_Production.csv', 'DATE,IPG\n1/2/2020,1.25\n1/1/2020,3.5\n')
    fixture(classic, 'monthly-beer-production.csv', 'Month,Beer\n2020-01,1\n2020-02,2\n')
    extra_sources.heterogeneous_csv(classic)
    assert classic.counts['parse_error'] == 0
    assert all(e['temporal_class'] == 'timestamped' for e in classic.entries)
    sales = Pool(tmp_path / 'GVGS-JPSales', classic.root, 'commerce_economics')
    fixture(sales, 'sales.csv', 'Name,Sales\nGame A,1.25\nGame B,tbd\nGame C,0\n')
    extra_sources.heterogeneous_csv(sales)
    assert sales.counts['parse_error'] == 0 and sales.counts['missing_or_sentinel'] == 1
    np.testing.assert_array_equal(sales.candidates[0][1], [1.25, np.nan, 0.])
    intel = Pool(tmp_path / 'Intel-Berkeley-Lab', classic.root, 'environment_earth')
    fixture(intel, 'data.txt', '2004-03-01 00:00:01.000010 2 1 22 40 90 2.5\n'
            '2004-03-01 00:00:00.000010 1 1 21 41\n2004-03-01 00:00:02.000010 3 1 bad 40 90 2.5\n')
    extra_sources.intel_berkeley(intel)
    e, values, ticks = intel.candidates[0]
    assert intel.counts['parse_error'] == 1 and intel.counts['missing_or_sentinel'] == 1
    assert e['raw_out_of_order_count'] == 1 and ticks[0] < ticks[1]
    np.testing.assert_array_equal(values[:, 0], [21, 22])


def test_forecasting_metadata_and_derived_ld_columns(tmp_path):
    pool = Pool(tmp_path / 'Forecast_TS', tmp_path / 'out', 'energy')
    frequencies = {'ETTh1': '1h', 'ETTh2': '1h', 'ETTm1': '15min', 'ETTm2': '15min', 'electricity': '1h',
                   'exchange_rate': '1d', 'national_illness': '1w', 'traffic': '1h', 'weather': '10min'}
    for stem in frequencies:
        fixture(pool, f'{stem}.csv', 'date,a,b\n2020-01-01,1,2\n')
    for year in range(2011, 2015):
        frequencies[f'LD{year}'] = '15min'
        fixture(pool, f'LD{year}.txt', 'date;a;b\n2020-01-01;1,2;2,3\n')
    extra_sources.forecast_ts(pool)
    for e in pool.entries:
        meta = e['downstream_meta']
        assert meta['task'] == 'forecasting' and meta['target_columns'] == e['columns']
        assert meta['freq'] == frequencies[e['entity_id']]
        assert sum(meta['split_ratios']) == pytest.approx(1) and min(meta['seq_len'], meta['pred_len']) > 0
        assert e['derived_from_multivariate'] == (len(e['columns']) == 1)
        assert e['observation_id'] == e['split_group'] == f'Forecast_TS/{e["entity_id"]}'
    pems = Pool(tmp_path / 'TFB-PEMS', pool.root, 'transportation')
    pems.source.mkdir()
    for code in ('03', '04', '07', '08'):
        np.savez(pems.source / f'PEMS{code}.npz', data=np.arange(6, dtype='f4').reshape(3, 2, 1))
    extra_sources.tfb_pems(pems)
    assert len(pems.entries) == 16
    for e in pems.entries:
        assert e['downstream_meta'] == dict(task='forecasting', freq='5min', seq_len=96, pred_len=12,
                                            split_ratios=[.6, .2, .2], target_columns=e['columns'])
        assert e['derived_from_multivariate'] == (e['layout'] == '1d_values')


def test_smoke_alarm_label_and_catalog_license_join(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    pool = Pool(raw / 'Smoke-Detection-IoT', out, 'industrial')
    fixture(pool, 'smoke_detection_iot.csv', 'UTC,Temperature,Humidity,Fire Alarm\n'
            '1700000002,21.5,32,0\n1700000001,22.5,33,1\n1700000000,23.5,34,0\n')
    other = Pool(raw / 'Classic-TS-Reduction', out, 'energy')
    fixture(other, 'Electric_Production.csv', 'DATE,Value\n1/1/2020,2\n1/2/2020,3\n')
    ledger = raw / 'DATA_LICENSES_AND_REPRODUCIBILITY.csv'
    ledger.write_text('dataset_dir,license,open_reproducible_core\nSmoke-Detection-IoT,CC BY 4.0,yes\n'
                      'Classic-TS-Reduction,Manual,no\n')
    _, _ = build(raw, out, only=['Smoke-Detection-IoT', 'Classic-TS-Reduction'], workers=1)
    tv = json.loads((out / ROOTS['tv'] / 'canonical_manifest.json').read_text())['datasets']
    e = next(e for e in tv if e['source_dir'] == pool.source.name)
    assert e['columns'] == ['Temperature', 'Humidity'] and e['downstream_meta'] == {'task': 'anomaly_detection'}
    assert e['label_path'] == 'downstream_labels/anomaly/smoke_detection_iot__alarm_mask.npy'
    labels = np.load(out / e['label_path'], allow_pickle=False)
    assert labels.dtype == np.dtype('bool') and labels.tolist() == [False, True, False]
    assert (out / 'publication_records' / ledger.name).read_bytes() == ledger.read_bytes()
    rows = catalog.generate(out)
    for dataset, license_name, core, tier in [('Smoke-Detection-IoT', 'CC BY 4.0', 'true', 'open_reproducible_core'),
                                                ('Classic-TS-Reduction', 'Manual', 'false', 'auth_or_manual')]:
        row = next(row for row in rows if row['source_dataset'] == dataset and row['view_type'] == 'natural_continuous')
        assert (row['license'], row['open_reproducible_core'], row['reproducibility_tier']) == (license_name, core, tier)
        if dataset == pool.source.name:
            assert row['raw_out_of_order_count'] == 2 and row['raw_out_of_order_ratio'] == 1
            assert row['label_path'] == e['label_path']
    assert (out / ROOTS['v'] / 'natural_continuous/non_temporal').is_dir()


@pytest.mark.parametrize(('dtype', 'values', 'placeholder', 'sentinel', 'expected'), [
    ('i2', [10, 99, 40], None, 99, -20), ('f4', [10, 99, 40], -77, None, -77),
    ('u2', [0, 99, 40], None, 99, 80), ('u1', [0, 99, 200], None, 99, None),
    ('i2', [10, 99, 10], None, 99, None), ('i2', [0, -10, 10], None, -10, None),
])
def test_adaptive_diagnostic_constant(tmp_path, dtype, values, placeholder, sentinel, expected):
    pool = Pool(tmp_path / 'SD-bench', tmp_path / 'out', 'general_benchmark')
    data = np.array(values, dtype=dtype)
    rule = dict(kind='sentinel', value=sentinel) if sentinel is not None else dict(kind='nan')
    if sentinel is None:
        data[1] = np.nan
    pool.emit('window', data, source_placeholder=placeholder, missing_rule=rule)
    rows = missing_suite.publish(pool.root, pool.candidates, [], set())
    constant = next(e for e in rows if e['variant'] == 'constant_diagnostic')
    if expected is None:
        assert constant['status'] == 'not_applicable' and constant['path'] is None
    else:
        assert constant['status'] == 'ok' and constant['impute']['fill_value'] == expected
        result = np.load(pool.root / ROOTS['missing_suite'] / constant['path'])
        assert result[1] == expected


@pytest.mark.parametrize('rate', [.01, .05, .10, .20])
def test_multi_burst_disjoint_and_exact_rate(rate):
    mask, blocks = missing_suite._mask((1000, 3), rate, 'multi_burst', 42, 'single_channel')
    assert 5 <= len(blocks) <= 8
    assert mask.sum() == round(1000 * rate) and not mask[[0, -1]].any()
    assert all(a['start'] + a['rows'] < b['start'] for a, b in zip(blocks, blocks[1:]))
    assert [i for block in blocks for i in range(block['start'], block['start'] + block['rows'])] == list(np.flatnonzero(mask[:, 0]))
    assert missing_suite._mask((10, 1), .01, 'multi_burst', 42, 'synchronous') == (None, None)


def test_precision_defaults_and_round_robin(tmp_path, monkeypatch):
    def entries(dtype, count=500, layout='1d_values', cols=('v1',)):
        for index in range(count):
            yield dict(dataset_id=f'{dtype}_{layout}_{index:03}', dtype=dtype, domain='energy', source_dir='Forecast_TS',
                       size_tier='S1_short' if index < count - 10 else 'S2_medium', layout=layout, columns=list(cols),
                       representation='v', view='natural_continuous', pool='main')

    monkeypatch.setattr(precision_control, '_cast',
                        lambda _, entry, mode, target, **kw: (entry, mode, target, kw.get('quota_bucket')))
    parents = [
        *entries('float64', 500),
        *entries('float64', 300, layout='2d_values', cols=('x', 'y')),
        *entries('int16', 400),
        *entries('uint16', 400),
    ]
    variants = precision_control.publish(tmp_path, parents)
    assert Counter(bucket for _, _, _, bucket in variants) == {
        'float32_2col': 250, 'float32_general': 400, 'float16_gated': 200,
        'int_widened_to_int64': 250, 'int_widened_to_uint64': 250, 'int_widened_mid': 150,
    }
    variants = precision_control.publish(tmp_path, [*entries('float64', 500), *entries('int16', 500)],
                                         f32_limit=2, f32_2col_limit=0, f16_limit=0, int_limit=2)
    assert [(e['size_tier'], mode) for e, mode, _, _ in variants] == [
        ('S1_short', 'float32'), ('S2_medium', 'float32'), ('S1_short', 'int_widened'), ('S2_medium', 'int_widened')]


def test_missing_parent_selection_keeps_long_and_native_precision(tmp_path):
    def entry(i, dtype='float64', rows=2000, nbytes=16000, layout='1d_values'):
        return dict(dataset_id=f'd{i}', domain=f'domain_{i % 10}', source_dir=f'source_{i}', dtype=dtype,
                    row_count=rows, value_bytes=nbytes, layout=layout, temporal_class='indexed')

    entries = [entry(i) for i in range(30)] + [entry(30, 'float32', 500_000, 2_000_000),
                                              entry(31, 'uint64', 400_000, 3_200_000),
                                              entry(32, 'int64', 500_001),
                                              entry(33, 'int64', nbytes=16_000_001),
                                              entry(34, 'int64', layout='3d_temporal_tensor')]
    selected = list(_missing_parents(entries))
    assert len(selected) == 20 and len({e['domain'] for e in selected}) == 10
    assert {'d30', 'd31'} <= {e['dataset_id'] for e in selected}
    assert not {'d32', 'd33', 'd34'} & {e['dataset_id'] for e in selected}


def test_build_publishes_jitter_controls(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    pool = Pool(raw / 'Smoke-Detection-IoT', out, 'industrial')
    fixture(pool, 'smoke_detection_iot.csv', 'UTC,Temperature,Fire Alarm\n' +
            ''.join(f'{1700000000 + i},{i / 4},{i % 2}\n' for i in range(101)))
    build(raw, out, only=[pool.source.name], workers=1)
    manifest = json.loads((out / ROOTS['tv'] / 'canonical_manifest.json').read_text())
    entries = manifest['datasets']
    assert Counter(e['pool'] for e in entries) == {'main': 1, 'jitter_ooo_control': 5}
    assert all(e['parent_dataset_id'] == entries[0]['dataset_id'] for e in entries if e['pool'] != 'main')


def test_fast_impute_matches_typed_input_bit_exact():
    from hashlib import sha256
    from tscb.inputs.typed_input import checked_rule, impute, prepare

    cases = [
        (np.array([1.25, np.nan, np.nan, 4.75, np.nan, 10.5], dtype='<f8'),
         np.array([[False], [True], [True], [False], [True], [False]]), {'kind': 'nan'}),
        (np.array([[1.0, 10.0], [np.nan, 20.0], [np.nan, np.nan], [7.0, 40.0]], dtype='<f4'),
         np.array([[False, False], [True, False], [True, True], [False, False]]), {'kind': 'nan'}),
        (np.array([10, -999, -999, 40, 50], dtype='<i4'),
         np.array([[False], [True], [True], [False], [False]]), {'kind': 'sentinel', 'value': -999}),
        (np.array([10, -999, 15, 20], dtype='<i2'),
         np.array([[False], [True], [False], [False]]), {'kind': 'sentinel', 'value': -999}),
    ]
    for values, mask, rule in cases:
        n, width = mask.shape
        c_rule = checked_rule(rule, values.dtype.name)
        prepared = prepare(values.tobytes(), [values.dtype.name] * width, [f'c{i}' for i in range(width)], n,
                           [c_rule] * width, [mask[:, i].tobytes() for i in range(width)], None, {'window': [0, n]}, keep_masks=True)
        before_sha = sha256(values.tobytes()).hexdigest()
        for method in ('zero', 'median', 'forward_fill', 'backward_fill', 'linear', 'constant'):
            opts = {'method': method, 'integer_rounding': 'exact'}
            if method == 'constant':
                opts['fill_value'] = -100 if values.dtype.kind in 'iu' else -100.0
            try:
                expected = impute(prepared, opts)
            except ValueError:
                with pytest.raises(ValueError):
                    missing_suite._fast_impute(values, mask, c_rule, method, 'exact', before_sha, fill_value=opts.get('fill_value'))
                continue
            got, prov = missing_suite._fast_impute(values, mask, c_rule, method, 'exact', before_sha, fill_value=opts.get('fill_value'))
            assert got.tobytes() == expected.values
            for key in ('fill_rules', 'resolved_fill_values', 'valid_counts', 'before_values_sha256', 'after_values_sha256'):
                assert prov[key] == expected.provenance['imputation'][key]


def test_precision_control_rejects_float32_overflow(tmp_path):
    pool = Pool(tmp_path / 'PublicBI-CommonGovernment', tmp_path / 'out', 'commerce_economics')
    good = pool.emit('ok', np.array([1.0, 2.5, 3.75], dtype='<f8'))
    overflow = pool.emit('huge', np.array([1.0, 1e100, 3.0], dtype='<f8'))
    variants = precision_control.publish(pool.root, [overflow, good], f32_limit=2, f16_limit=0, int_limit=0)
    assert len(variants) == 1 and variants[0]['parent_dataset_id'] == good['dataset_id']
    assert json.dumps(variants, allow_nan=False)


def test_precision_control_hot_refresh(tmp_path):
    raw, out = tmp_path / 'raw', tmp_path / 'out'
    pool = Pool(raw / 'Smoke-Detection-IoT', out, 'industrial')
    fixture(pool, 'smoke_detection_iot.csv', 'UTC,Temperature,Humidity,Fire Alarm\n'
            '1700000000,21.5,32.5,0\n1700000001,22.5,33.5,1\n1700000002,23.5,34.5,0\n')
    build(raw, out, only=['Smoke-Detection-IoT'], workers=1)
    created = precision_control.refresh_published(out, raw_root=raw)
    assert any(e['precision_quota_bucket'] == 'float32_2col' and len(e['columns']) == 2 for e in created)
    v_manifest = json.loads((out / ROOTS['v'] / 'canonical_manifest.json').read_text())['datasets']
    pc_entries = [e for e in v_manifest if e['pool'] == 'precision_control']
    assert len(pc_entries) == len(created)
    trace_lines = [json.loads(line) for line in (out / 'publication_records/transformation_trace.jsonl').read_text().splitlines()]
    pc_traces = [r for r in trace_lines if r['output_relpath'].startswith('precision_control/')]
    assert len(pc_traces) == len(created)
    assert (out / 'dataset_catalog.csv').is_file() and (out / 'DATASET_SUMMARY.md').is_file()
