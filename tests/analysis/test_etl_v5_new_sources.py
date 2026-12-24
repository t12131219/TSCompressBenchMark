import gzip
import io
import json
import tarfile
from zipfile import ZipFile

import numpy as np
import pytest
from scipy.io import netcdf_file

from analysis.etl import binary_sources, decoders, query_workloads, taxonomy, v5_sources
from analysis.etl.build_canonical_pool import SOURCES, build
from analysis.etl.pool import Pool, ROOTS


def source(tmp_path, name):
    pool = Pool(tmp_path / 'raw' / name, tmp_path / 'out', taxonomy.default_domain(name))
    pool.source.mkdir(parents=True)
    return pool


def put(pool, name, contents=''):
    path = pool.source / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents.encode() if isinstance(contents, str) else contents)
    return path


def zip_bytes(members):
    output = io.BytesIO()
    with ZipFile(output, 'w') as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return output.getvalue()


def zipped(pool, name, members):
    return put(pool, name, zip_bytes(members))


def tarred(pool, name, compression, members):
    with tarfile.open(pool.source / name, 'w:' + compression) as archive:
        for name, text in members.items():
            payload = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))


def run(pool):
    SOURCES[pool.source.name][1](pool)
    assert pool.entries or pool.candidates
    for entry in pool.entries:
        assert taxonomy.classify_entry(entry, strict=True)['domain'] == entry['domain']


def read(pool, entry):
    return np.load(pool.root / ROOTS[entry['representation']] / entry['path'], allow_pickle=False)


def first(pool, rep='v', **attrs):
    return next(e for e in pool.entries if e['representation'] == rep and all(e[k] == v for k, v in attrs.items()))


def labels(pool, entry):
    return np.load(pool.root / entry['label_path'], allow_pickle=False)


def edf(channels, records, n_records=-1):
    def pack(values, widths):
        return ''.join(str(v).ljust(w) for v, w in zip(values, widths, strict=True)).encode()

    count = len(channels)
    header = pack([0, 'patient', 'recording', '01.02.20', '03.04.05', 256 * (1 + count),
                   'EDF+C', n_records, 1, count], [8, 80, 80, 8, 8, 8, 44, 8, 8, 4])
    fields = zip(*(tuple((name, '', 'uV', -2, 2, -2, 2, '', samples, '')) for name, samples in channels))
    for field, width in zip(fields, [16, 80, 8, 8, 8, 8, 8, 80, 8, 32], strict=True):
        header += pack(field, [width] * count)
    return header + np.asarray(records, dtype='<i2').tobytes()


def test_read_edf_equal_rates_annotations_and_bad_record(tmp_path):
    path = tmp_path / 'sample.edf'
    fixture = edf([('A', 2), ('EDF Annotations', 1), ('B', 2)], [[-2, 1, 5100, 0, 2], [0, 2, -9, -1, -2]])
    path.write_bytes(fixture)
    data = decoders.read_edf(path)
    assert data['equal_rate_names'] == ['A', 'B']
    assert data['sampling_rate_hz'] == 2 and data['start_unix_ms'] == 1580526245000
    assert data['equal_rate_adc'].dtype == np.int16 and data['equal_rate_physical'].dtype == np.float64
    np.testing.assert_array_equal(data['equal_rate_adc'], [[-2, 0], [1, 2], [0, -1], [2, -2]])
    np.testing.assert_array_equal(data['equal_rate_adc'], data['equal_rate_physical'])
    path.write_bytes(fixture[:-1])
    with pytest.raises(ValueError, match='data length'):
        decoders.read_edf(path)


@pytest.mark.parametrize('name,filenames', [
    ('PhysioNet-EEGMMIDB', ('S001/S001R01.edf', 'S001/S001R02.edf', 'S001/S001R03.edf', 'S002/S002R01.edf')),
    ('PhysioNet-Sleep-EDF', ('SC4001E0-PSG.edf', 'SC4002E0-PSG.edf', 'SC4001EC-Hypnogram.edf')),
])
def test_edf_adapters(tmp_path, name, filenames):
    pool = source(tmp_path, name)
    eeg = 'EEGMMIDB' in name
    for file in filenames:
        content = edf([('A', 2), ('B', 2), ('EDF Annotations' if eeg else 'C', 1)],
                      [[-2, 1, 0, 2, 0], [2, 1, -1, 0, 1]], n_records=2)
        if 'Hypnogram' in file:
            content = b'not a PSG'
        put(pool, file, content)
    put(pool, 'RECORDS')
    run(pool)
    groups = {e['split_group'].split('/')[1] for e in pool.entries}
    assert groups == ({'S001', 'S002'} if eeg else {'SC400'})
    assert len({e['entity_id'] for e in pool.entries}) == (3 if eeg else 2)
    joint = first(pool, shape=[4, 2], dtype='uint16')
    np.testing.assert_array_equal(read(pool, joint), [[0, 2], [3, 4], [4, 1], [3, 2]])
    assert {e['dtype'] for e in pool.entries} == {'int16', 'uint16', 'float64'}
    if eeg:
        assert any(e['derived_from_multivariate'] for e in pool.entries)
    else:
        record = decoders.read_edf(pool.source / filenames[0])
        assert record['equal_rate_adc'] is None and len(first(pool, columns=['C'])['shape']) == 1


def test_netcdf_reader_and_buoys(tmp_path):
    pool = source(tmp_path, 'NOAA-NDBC-Buoy-NetCDF')
    for year, times, values in [(2019, [3, 4], [7, 99]), (2020, [1, 2], [5, 6])]:
        path = put(pool, f'stdmet/41001h{year}.nc')
        with netcdf_file(path, 'w') as nc:
            nc.createDimension('time', 2)
            nc.createDimension('singleton', 1)
            nc.createVariable('time', 'i4', ('time',))[:] = times
            speed = nc.createVariable('wind_spd', 'f4', ('time', 'singleton', 'singleton'))
            speed[:, 0, 0] = values
            speed.missing_value = np.float32(99)
            direction = nc.createVariable('wind_dir', 'i4', ('time',))
            direction[:] = [1, 2]
            direction._FillValue = np.int32(999)
    data = decoders.read_netcdf3(path)
    assert data['wind_spd'][0].shape == (2,) and data['wind_spd'][0].dtype == np.dtype('<f4')
    assert data['time'][0].dtype == np.dtype('<i4') and data['wind_dir'][1]['_FillValue'] == 999
    run(pool)
    tv = first(pool, 'tv', dtype='int32')
    assert tv['split_group'].endswith('/41001') and tv['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(read(pool, tv)['timestamp'], [1000, 2000, 3000, 4000])
    entry, values, _ = pool.candidates[0]
    assert entry['numeric_origin'] == 'binary_ieee754' and values.dtype == np.float32
    np.testing.assert_array_equal(values, [5, 6, 7, np.nan])
    observed = first(pool, 'tv', columns=['wind_spd'])
    assert observed['dtype'] == 'float32' and observed['missing_policy'] == 'drop_missing'
    np.testing.assert_array_equal(read(pool, observed)['wind_spd'], [5, 6, 7])


def test_ligo_reader_and_adapter(tmp_path):
    h5py = pytest.importorskip('h5py')
    pool = source(tmp_path, 'LIGO-GWOSC-Strain')
    path = put(pool, 'GW150914/strain.hdf5')
    with h5py.File(path, 'w') as h5:
        strain = h5.create_dataset('strain/Strain', data=[1., -2.])
        strain.attrs.update(Xspacing=1 / 4096, Xstart=1126259462)
        h5['meta/Detector'] = np.bytes_('H1')
    data = decoders.read_ligo_hdf5(path)
    assert data['detector'] == 'H1' and data['rate_hz'] == 4096
    assert data['start_unix_us'] == 1442224244000000
    run(pool)
    entry = first(pool)
    assert entry['source_time_unit'] == 'unix_us' and entry['time_semantics'] == 'regular_exact'
    assert entry['split_group'] == 'LIGO-GWOSC-Strain/GW150914_H1'
    np.testing.assert_array_equal(read(pool, entry), [1., -2.])


def test_parquet_reader_and_wind_adapter(tmp_path):
    pa = pytest.importorskip('pyarrow')
    parquet = pytest.importorskip('pyarrow.parquet')
    pool = source(tmp_path, 'EvalImpLSTS-Wind')
    times = pa.array([1_700_000_000_000_000, 1_700_000_002_000_000], type=pa.timestamp('us'))
    for name in ('wind.parquet', 'test_wind.parquet'):
        path = pool.source / name
        parquet.write_table(pa.table({'datetime': times, 'wind speed': np.array([2, 3], dtype='f4'),
                                      'active power': np.array([4, 5], dtype='f4')}), path)
    raw = decoders.read_parquet_columns(path)
    assert list(raw) == ['datetime', 'wind speed', 'active power'] and raw['datetime'].dtype == np.int64
    assert raw['active power'].dtype == np.float32
    table = pa.table({'f64': [1.5, 2.5], 'i64': [123, 456],
                      'date': pa.array([1000, 2000], type=pa.timestamp('ms'))})
    parquet.write_table(table, tmp_path / 'other.parquet')
    raw = decoders.read_parquet_columns(tmp_path / 'other.parquet')
    assert raw['f64'].dtype == np.float64 and raw['i64'].dtype == np.int64
    np.testing.assert_array_equal(raw['date'], [1000, 2000])
    run(pool)
    e = first(pool, 'tv', columns=['wind speed'])
    assert e['dtype'] == 'float32' and e['downstream_meta']['pred_len'] == 72
    np.testing.assert_array_equal(read(pool, e)['timestamp'], [1_700_000_000_000, 1_700_000_002_000])


def test_gsn_all_networks_and_axis_bands(tmp_path, monkeypatch):
    pool = source(tmp_path, 'IRIS-GSN-Seismic')
    put(pool, 'GSN.mseed')
    monkeypatch.setattr(binary_sources, 'read_miniseed', lambda _: [
        dict(net='II', sta='KDAK', loc='00', cha=ch, sampling_rate_hz=40, encoding=3,
             start_unix_us=1_234_567, samples=np.arange(4, dtype='i4'))
        for ch in ('LHZ', 'LHN', 'LHE', 'HHZ', 'HH1', 'HH2', 'BHZ', 'VMZ')])
    run(pool)
    assert {e['split_group'] for e in pool.entries} == {'IRIS-GSN-Seismic/II.KDAK'}
    assert len(pool.entries) == 9 and pool.counts['excluded_meta_or_dup'] == 4
    assert first(pool, columns=['LHZ', 'LHN', 'LHE'])['dtype'] == 'int32'
    assert first(pool, columns=['HHZ', 'HH1', 'HH2'])['shape'] == [4, 3]


def test_nsrdb_format_212(tmp_path):
    pool = source(tmp_path, 'PhysioNet-NSRDB')
    put(pool, '16265.hea', '16265 2 128 2\n16265.dat 212 2 12 0 0 0 0 ECG1\n16265.dat 212 4 12 0 0 0 0 ECG2\n')
    put(pool, '16265.dat', bytes((0xFE, 0x0F, 4, 1, 0xF0, 0xFC)))
    run(pool)
    joint = first(pool, shape=[2, 2], dtype='int16')
    np.testing.assert_array_equal(read(pool, joint), [[-2, 4], [1, -4]])
    assert joint['sampling_rate_hz'] == 128
    np.testing.assert_array_equal(read(pool, first(pool, shape=[2, 2], dtype='float64')), [[-1, 1], [0.5, -1]])


def test_smd_test_mask_and_no_scalar_copies(tmp_path):
    pool = source(tmp_path, 'SMD-ServerMachine')
    series = ','.join(str(v) for v in range(38)) + '\n'
    put(pool, 'test/machine-1-1.txt', series * 2)
    put(pool, 'test_label/machine-1-1.txt', '0\n1\n')
    put(pool, 'train/machine-1-1.txt', series)
    run(pool)
    e, = pool.entries
    assert e['shape'] == [2, 38] and pool.source_stats['SMD-ServerMachine/train/machine-1-1.txt']['not_applicable']
    np.testing.assert_array_equal(labels(pool, e), [False, True])
    assert labels(pool, e).dtype == bool


@pytest.mark.parametrize('kind,width', [('U', 1), ('M', 7)])
def test_tsb_anomaly(tmp_path, kind, width):
    pool = source(tmp_path, 'TSB-AD-' + kind)
    entity = '42_ECG_tr_1_case'
    row = ','.join(str(i) for i in range(width))
    data = ','.join(f'Data{i}' for i in range(width)) + ',Label\n' + row + ',0\n' + row + ',1\n\n'
    zipped(pool, f'TSB-AD-{kind}.zip', {f'TSB/{entity}.csv': data})
    run(pool)
    e, = pool.entries
    assert e['shape'] == ([2] if kind == 'U' else [2, width])
    assert e['domain'] == 'health' and e['downstream_meta']['split_train_end'] == 1
    assert pool.counts['parse_error'] == 1
    np.testing.assert_array_equal(labels(pool, e), [False, True])


def test_ucr_anomaly_inclusive_window(tmp_path):
    pool = source(tmp_path, 'UCR-Anomaly-2021')
    zipped(pool, 'UCR_TimeSeriesAnomalyDatasets2021.zip', {
        'UCR_Anomaly_FullData/001_UCR_Anomaly_ECG_1_2_3.txt': '1   2 3 4 5\n',
        'introducingMERLIN/readme.txt': 'skip', 'duplicate.zip': 'skip'})
    run(pool)
    e, = pool.entries
    assert e['downstream_meta']['train_end'] == 1 and e['domain'] == 'health'
    np.testing.assert_array_equal(labels(pool, e), [False, False, True, True, False])


def test_nab_anomaly_sort_and_mask(tmp_path):
    pool = source(tmp_path, 'NAB-Anomaly')
    entity = 'realAWSCloudwatch/ec2_cpu.csv'
    begin = '2015-01-01 00:00:00'
    end = '2015-01-01 00:00:01'
    zipped(pool, 'NAB-master.zip', {f'NAB-master/data/{entity}': f'timestamp,value\n{end},2\n{begin},1\n2015-01-01 00:00:02,3\n',
           'NAB-master/labels/combined_windows.json': json.dumps({entity: [[begin, end]]})})
    run(pool)
    e = first(pool, 'tv')
    assert e['downstream_meta']['n_windows'] == 1 and e['domain'] == 'computing_network'
    assert e['raw_out_of_order_count'] == 1 and e['time_unit'] == 'unix_ms'
    np.testing.assert_array_equal(read(pool, e)['value'], [1, 2, 3])
    np.testing.assert_array_equal(labels(pool, e), [True, True, False])


def test_tcpd_annotations(tmp_path):
    pool = source(tmp_path, 'TCPDBench')
    annotations = {'1': [1], '2': [2]}
    zipped(pool, 'TCPD-master.zip', {
        'TCPD-master/annotations.json': json.dumps({'nile': annotations}),
        'TCPD-master/datasets/nile/nile.json': json.dumps({'series': [{'label': 'volume', 'raw': [3, 6, 4]},
                                                                     {'label': 'flow', 'raw': [5, 2, 5]}]}),
    })
    run(pool)
    entry, = pool.entries
    assert entry['downstream_task'] == 'changepoint_detection' and entry['domain'] == 'environment_earth'
    assert entry['shape'] == [3, 2] and entry['downstream_meta']['n_annotators'] == 2
    assert json.loads((pool.root / entry['label_path']).read_text()) == annotations


def test_alibaba_stream(tmp_path):
    pool = source(tmp_path, 'Alibaba-Cluster-2018')
    tarred(pool, 'machine_usage.tar.gz', 'gz', {'machine_usage.csv':
           'm1,2,20,21,0,0,23,24,25\nm2,1,1,2,0,0,3,4,5\nm1,1,10,11,0,0,13,14,15\n\n'})
    put(pool, 'machine_meta.tar.gz')
    run(pool)
    e = first(pool, 'tv', entity_id='m1', columns=['disk_io'])
    assert e['raw_out_of_order_count'] == 1 and pool.counts['parse_error'] == 1
    np.testing.assert_array_equal(read(pool, e)['disk_io'], [15, 25])


def test_azure_vm_keeps_history_across_files(tmp_path):
    pool = source(tmp_path, 'Azure-VM-Traces-2019')
    put(pool, 'vm_cpu_readings-file-1.csv.gz', gzip.compress(b'3,virtual-machine-id,1,3,2\n'))
    put(pool, 'vm_cpu_readings-file-2.csv.gz', gzip.compress(b'1,virtual-machine-id,1,1,1\n2,vm2,1,2,1.5\n'))
    put(pool, 'vmtable.csv.gz')
    run(pool)
    e = first(pool, 'tv', entity_id='virtual-machine-id', columns=['avg_cpu'])
    assert e['split_group'] == 'Azure-VM-Traces-2019/virtual-mach' and e['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(read(pool, e)['timestamp'], [1000, 3000])


def test_azure_functions_integer_counts_and_days(tmp_path):
    pool = source(tmp_path, 'Azure-Functions-2019')
    header = 'HashOwner,HashApp,HashFunction,Trigger,1,2\n'
    tarred(pool, 'azurefunctions-dataset2019.tar.xz', 'xz', {
        f'invocations_per_function_md.anon.d{day:02d}.csv': header + line
        for day, line in [(3, 'o,a,fun,http,3,4\n'), (1, 'o,a,fun,http,1,2\n'),
                          (2, 'o,a,other,http,1,2\n'), (4, 'o,a,fun,http,50,60\n')]})
    run(pool)
    e = first(pool, entity_id='fun')
    assert e['dtype'] == 'int32' and e['sampling_rate_hz'] == 1 / 60
    np.testing.assert_array_equal(read(pool, e), [1, 2, 0, 0, 3, 4])


def test_binance_klines_native_count(tmp_path):
    pool = source(tmp_path, 'Binance-Futures-Klines')
    for month, tick in [('02', 2000), ('01', 1000)]:
        zipped(pool, f'ADAUSDT/ADAUSDT-1m-2024-{month}.zip',
               {'data.csv': f'{tick},1,2,3,4,5,{tick + 999},6,7,8,9,0\n'})
    run(pool)
    assert not any(e['columns'] == ['close_time'] for e in pool.entries)
    count = first(pool, 'tv', columns=['count'])
    assert count['dtype'] == 'int64' and count['entity_id'] == 'ADAUSDT'
    np.testing.assert_array_equal(read(pool, count)['timestamp'], [1000, 2000])


def test_binance_spot_cap_and_order(tmp_path, monkeypatch):
    pool = source(tmp_path, 'Binance-Spot-Trades')
    monkeypatch.setattr(v5_sources, '_SPOT_CAP', 2)
    zipped(pool, 'BTCUSDT-trades.zip', {'BTCUSDT.csv': '1,10,1,10,3000,true,true\n\n'
                                       '2,20,2,40,1000,true,true\n3,30,2,60,2000,true,true\n'
                                       '4,50,1,50,4000,true,true\n'})
    run(pool)
    entry = first(pool, 'tv', columns=['price'])
    assert entry['raw_out_of_order_count'] == 1 and entry['source_rows'] == 5
    assert pool.counts['parse_error'] == 1 and pool.counts['excluded_meta_or_dup'] == 2
    np.testing.assert_array_equal(read(pool, entry)['price'], [20, 10])


def test_usgs_iaga_missing_values(tmp_path):
    pool = source(tmp_path, 'USGS-Geomagnetism')
    content = ('Format IAGA-2002 |\nDATE TIME DOY BOUX BOUY BOUZ BOUF |\n'
               '2024-01-01 00:00:00.000 001 1 88888.00 3 4\n'
               '2024-01-01 00:00:01.000 001 2 99999.00 4 5\n\n')
    put(pool, 'bou20240101.sec.gz', gzip.compress(content.encode()))
    run(pool)
    e = first(pool, 'tv', columns=['BOUX'])
    assert e['split_group'] == 'USGS-Geomagnetism/BOU' and pool.counts['parse_error'] == 1
    assert np.isnan(next(v for item, v, _ in pool.candidates if item['columns'] == ['BOUY'])).all()


def test_openmeteo_header_and_malformed_lines(tmp_path):
    pool = source(tmp_path, 'OpenMeteo-Weather')
    put(pool, 'Berlin.csv.gz', gzip.compress(b'latitude,longitude\n1,2\n\ntime,temp,wind\n'
                                             b'2024-05-01T00:00,1.5,2.0\nbad\n2024-05-01T00:15,2.5,3.0\n'))
    run(pool)
    e = first(pool, 'tv', columns=['temp'])
    assert e['split_group'] == 'OpenMeteo-Weather/Berlin' and pool.counts['parse_error'] == 1
    assert np.diff(read(pool, e)['timestamp']).tolist() == [900_000]


def test_ngsim_longest_track_selection(tmp_path):
    pool = source(tmp_path, 'FHWA-NGSIM-Trajectories')
    text = 'Vehicle_ID,Global_Time,Local_X,Local_Y,v_Vel,v_Acc\n'
    text += ''.join(f'{i},1000,1,2,3,4\n' for i in range(65))
    text += '64,999,2,3,4,5\n\n'
    put(pool, 'part.csv.gz', gzip.compress(text.encode()))
    run(pool)
    assert len({e['entity_id'] for e in pool.entries}) == 64 and pool.counts['parse_error'] == 1
    e = first(pool, 'tv', entity_id='part_64', columns=['local_x'])
    assert e['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(read(pool, e)['timestamp'], [999, 1000])


def test_ais_combines_dates_and_keeps_positions(tmp_path):
    pool = source(tmp_path, 'NOAA-AIS-2023')
    for suffix, instant in [(1, '2023-01-02T00:00:00'), (2, '2023-01-01T00:00:00')]:
        zipped(pool, f'AIS{suffix}.zip', {f'AIS{suffix}.csv':
               f'MMSI,BaseDateTime,LAT,LON,SOG,COG,Heading\n1234,{instant},4,{suffix},6,7,8\n'})
    run(pool)
    e = first(pool, 'tv', columns=['LON'])
    assert e['split_group'] == 'NOAA-AIS-2023/1234' and e['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(read(pool, e)['LON'], [2, 1])


def test_hhar_nested_csv_and_labels_follow_sort(tmp_path):
    pool = source(tmp_path, 'UCI-HHAR')
    zipped(pool, 'heterogeneity_activity_recognition.zip', {'Activity recognition exp.zip': zip_bytes({
        'Activity recognition exp/Phones_accelerometer.csv': 'Creation_Time,x,y,z,User,Device,gt\n'
        '1700000000000000001,1,2,3,a,d1,walk\n1700000000000000000,4,2,3,a,d1,sit\n\n'})})
    run(pool)
    e = first(pool, 'tv', columns=['x', 'y', 'z'])
    assert e['time_unit'] == 'unix_ns' and e['split_group'] == 'UCI-HHAR/a' and pool.counts['parse_error'] == 1
    np.testing.assert_array_equal(labels(pool, e), ['sit', 'walk'])


def test_mhealth_label_column(tmp_path):
    pool = source(tmp_path, 'UCI-MHEALTH')
    rows = '\t'.join(str(i) for i in range(23))
    zipped(pool, 'mhealth_dataset.zip', {'mHealth_subject2.log': rows + '\t0\n' + rows + '\t7\n'})
    run(pool)
    e, = pool.entries
    assert e['shape'] == [2, 23] and e['sampling_rate_hz'] == 50
    np.testing.assert_array_equal(labels(pool, e), [0, 7])


def test_wisdm_nested_tracks_and_time_precision(tmp_path):
    pool = source(tmp_path, 'UCI-WISDM')
    zipped(pool, 'wisdm_smartphone_smartwatch.zip', {'wisdm-dataset.zip': zip_bytes({
        'wisdm-dataset/raw/phone/accel/data_1600_accel_phone.txt':
        '1600,A,1700000000000000001,1,2,3;\n1600,B,1700000000000000000,4,5,6;\n',
        'wisdm-dataset/raw/watch/gyro/data_1601_gyro_watch.txt': '1601,A,1000000000000,1,2,3;\n',
        'wisdm-dataset/raw/watch/gyro/data_1602_gyro_watch.txt':
        '1602,A,252207666810782,1,2,3;\n1602,A,252207717164786,2,2,3;\n'})})
    run(pool)
    e = first(pool, 'tv', entity_id='1600/phone/accel', columns=['x', 'y', 'z'])
    assert e['time_unit'] == 'unix_ns' and e['split_group'] == 'UCI-WISDM/subject_1600'
    np.testing.assert_array_equal(labels(pool, e), ['B', 'A'])
    assert first(pool, 'tv', entity_id='1601/watch/gyro')['time_unit'] == 'unix_us'
    assert first(pool, 'tv', entity_id='1602/watch/gyro')['time_unit'] == 'unix_ns'


def test_online_retail_xlsx_file_like_and_native_quantity(tmp_path):
    pool = source(tmp_path, 'UCI-Online-Retail-II')
    xml = '''<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>
    <row><c r="A1" t="inlineStr"><is><t>Quantity</t></is></c><c r="B1" t="inlineStr"><is><t>Price</t></is></c>
    <c r="D1" t="inlineStr"><is><t>InvoiceDate</t></is></c></row>
    <row><c r="A2"><v>-7</v></c><c r="B2"><v>1.25</v></c><c r="D2"><v>25570.5</v></c></row>
    <row><c r="A3"><v>3</v></c><c r="B3"><v>2</v></c><c r="D3" t="d"><v>1970-01-01T00:00:00</v></c></row>
    </sheetData></worksheet>'''
    xlsx = zip_bytes({'xl/worksheets/sheet1.xml': xml})
    assert list(decoders.iter_xlsx_rows(io.BytesIO(xlsx)))[1] == [-7, 1.25, None, 25570.5]
    zipped(pool, 'online_retail_ii.zip', {'online_retail_II.xlsx': xlsx})
    run(pool)
    e = first(pool, 'tv', columns=['Quantity'])
    assert e['dtype'] == 'int64' and e['raw_out_of_order_count'] == 1
    np.testing.assert_array_equal(read(pool, e)['timestamp'], [0, 129_600_000])
    np.testing.assert_array_equal(read(pool, e)['Quantity'], [3, -7])


def test_sales_weekly_matrix_and_48_products(tmp_path):
    pool = source(tmp_path, 'UCI-Sales-Weekly')
    data = 'Product_Code,' + ','.join(f'W{i}' for i in range(52)) + ',Normalized 0\n'
    data += ''.join(f'P{i},' + ','.join(str(i + j) for j in range(52)) + ',0\n' for i in range(811))
    zipped(pool, 'sales_transactions_weekly.zip', {'Sales_Transactions_Dataset_Weekly.csv': data})
    run(pool)
    e = first(pool, shape=[52, 811])
    assert e['dtype'] == 'int32' and len(pool.entries) == 49
    np.testing.assert_array_equal(read(pool, e)[:, -1], np.arange(52) + 810)
    assert sum(item['derived_from_multivariate'] for item in pool.entries) == 48


def test_query_workloads_representations_coverage_and_bounds(tmp_path):
    entries = [dict(dataset_id=str(i), representation=rep, domain=['finance', 'health', 'transportation'][i % 3],
                    dtype=['int32', 'float64'][i % 2], row_count=100_000, size_tier='S3_long')
               for i in range(30) for rep in ('v', 'tv')]
    entries.append(dict(entries[0], dataset_id='control', pool='shuffled_control'))
    path = query_workloads.generate(tmp_path, entries)
    original = path.read_bytes()
    query_workloads.generate(tmp_path, reversed(entries))
    assert original == path.read_bytes()
    data = json.loads(original)
    assert data['seed'] == 42 and len(data['workloads']) == 24
    assert {entry['representation'] for entry in data['workloads']} == {'v', 'tv'}
    assert len({(e['domain'], e['dtype']) for e in data['workloads']}) == 6
    for e in data['workloads']:
        assert e['dataset_id'] != 'control' and len(set(e['point_indices'])) == 100
        assert all(0 <= i < e['row_count'] for i in e['point_indices'])
        for p, windows in e['range_windows'].items():
            assert len(windows) == 20
            assert all(0 <= w['start'] < w['stop'] <= e['row_count'] and
                       w['stop'] - w['start'] == float(p) * e['row_count'] for w in windows)
        agg = e['aggregation_windows']
        assert len(agg) == 20 and {w['operation'] for w in agg} == {'MIN', 'MAX', 'AVG', 'SUM'}
        assert all(0 <= w['start'] < w['stop'] <= e['row_count'] for w in agg)


def test_registry_and_strict_taxonomy():
    assert len(SOURCES) == 100 and SOURCES['TFB-Forecasting-Bundle'][1] is None
    assert sum(adapter is not None for _, adapter in SOURCES.values()) == 99
    for name, (domain, _) in SOURCES.items():
        result = taxonomy.classify_entry({'source_dir': name}, strict=True)
        assert result['domain'] == domain and result['downstream_task'] in taxonomy.VALID_DOWNSTREAM_TASKS
    for source_name, entity, domain in [
        ('NAB-Anomaly', 'realTraffic/speed_6005.csv', 'transportation'),
        ('TSB-AD-M', 'SWaT_tr_100', 'industrial'),
        ('TSB-AD-U', 'unknown_tr_100', 'general_benchmark'),
        ('UCR-Anomaly-2021', '015_UCR_Anomaly_POWERDEMAND_100_101_102', 'energy'),
        ('TCPDBench', 'bitcoin', 'finance'),
    ]:
        assert taxonomy.classify_entry({'source_dir': source_name, 'entity_id': entity}, strict=True)['domain'] == domain


def test_build_publishes_query_workload_file(tmp_path):
    pool = source(tmp_path, 'UCI-Sales-Weekly')
    text = 'Product_Code,' + ','.join(f'W{i}' for i in range(52)) + '\n'
    text += 'P1,' + ','.join(str(i) for i in range(52)) + '\n'
    zipped(pool, 'sales_transactions_weekly.zip', {'Sales_Transactions_Dataset_Weekly.csv': text})
    manifest, reports = build(pool.source.parent, pool.root, only=[pool.source.name], workers=1)
    assert manifest['datasets'] and reports[0]['status'] == 'ok'
    assert json.loads((pool.root / 'query_workloads.json').read_text()) == {'seed': 42, 'workloads': []}


def test_compact_stats_keep_exact_missing_counts(tmp_path):
    pool = source(tmp_path, 'LIGO-GWOSC-Strain')
    data = np.ones(2_100_000, dtype=np.float64)
    data[5:9] = np.nan
    data[2_000_000] = np.inf
    entry = pool.emit('strain', data, compact_stats=True)
    assert entry['stats_sample_rows'] == 16 * 4096
    assert entry['has_missing'] and entry['valid_row_count'] == len(data) - 5
    assert entry['missing_count'] == 5 and entry['missing_rule'] == {'kind': 'nan'}
    assert np.isinf(data[-100_000]) and np.isnan(pool.candidates[0][1][-100_000])
