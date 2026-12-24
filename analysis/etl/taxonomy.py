"""Canonical four-field dataset taxonomy and publication migration."""

import argparse
import csv
import json
import os
from pathlib import Path
import re
import tempfile

VALID_DOMAINS = frozenset((
    'energy', 'transportation', 'environment_earth', 'finance', 'commerce_economics',
    'health', 'human_activity', 'industrial', 'computing_network', 'scientific_simulation',
    'general_benchmark',
))
VALID_DOWNSTREAM_TASKS = frozenset((
    'forecasting', 'classification', 'anomaly_detection', 'changepoint_detection', 'scientific_qoi', 'general_storage',
))
VALID_TEMPORAL_NATURES = frozenset((
    'spatial_field', 'non_temporal_table', 'time_series_timestamped', 'time_series_indexed',
))
NON_TEMPORAL_SOURCES = frozenset((
    'POI', 'City-lat-lon', 'SD-bench', 'PublicBI-Arade', 'PublicBI-CMSprovider',
    'PublicBI-CommonGovernment', 'PublicBI-Medicare1', 'PublicBI-Medicare2',
    'PublicBI-NYC', 'Food-prices', 'SDR-HACC', 'SDR-EXAALT', 'SDR-EXAFEL',
))

_DIRECT = {}
def _add(names, domain, subdomain, task='general_storage'):
    for name in names.split():
        _DIRECT[name] = (domain, subdomain, task)

_add('AMPds2 Appliances-energy Household-power REDD-Part', 'energy', 'building_energy')
_add('DEPADD-demand', 'energy', 'grid_load', 'forecasting')
_add('ETT-Benchmark', 'energy', 'transformer_load', 'forecasting')
_add('TFB-Multivariate', 'energy', 'renewable_generation', 'forecasting')
_add('TFB-PEMS Metro-Traffic', 'transportation', 'traffic_flow', 'forecasting')
_add('Dodgers-loop', 'transportation', 'traffic_flow', 'anomaly_detection')
_add('GeoLife', 'transportation', 'gps_trajectory')
_add('Vehicle-charge', 'transportation', 'ev_charging')
_add('Air-pressure Air-sensor Basel-temp Basel-wind City-temp Dew-point-temp IR-bio-temp LW-precipitation Wind-dir-and-speed', 'environment_earth', 'meteorology')
_add('Beijing-air PM10-dust', 'environment_earth', 'air_quality')
_add('Intel-Berkeley-Lab IoT-Temperatures', 'environment_earth', 'indoor_environment_iot')
_add('Smoke-Detection-IoT', 'environment_earth', 'indoor_environment_iot', 'anomaly_detection')
_add('Bird-migration-InfluxDB Bird-migration-Movebank', 'environment_earth', 'ecology')
_add('IRIS-Seismic-Raw', 'environment_earth', 'seismology')
_add('POI City-lat-lon', 'environment_earth', 'geospatial')
_add('Stocks-USA Stocks-UK Stocks-DE INFORE-2019', 'finance', 'equities')
_add('Bitcoin-price Blockchair-Bitcoin', 'finance', 'crypto_blockchain')
_add('PublicBI-Arade PublicBI-CMSprovider PublicBI-CommonGovernment PublicBI-Medicare1 PublicBI-Medicare2 PublicBI-NYC', 'commerce_economics', 'public_bi')
_add('Online-retail GVGS-JPSales', 'commerce_economics', 'retail_sales')
_add('Food-prices', 'commerce_economics', 'commodity_prices')
_add('PhysioNet-MIT-BIH PhysioNet-BIDMC', 'health', 'physiology_waveform')
_add('PAMAP2 UCI-HAR UCI-Accelerometer', 'human_activity', 'wearable_imu', 'classification')
_add('FCBench-Phone-gyro', 'human_activity', 'wearable_imu')
_add('CMU-Mocap', 'human_activity', 'motion_capture')
_add('CWRU-Bearing', 'industrial', 'rotating_machinery', 'classification')
_add('UCI-gas', 'industrial', 'chemical_gas')
_add('ATimeSeries-Alibaba', 'computing_network', 'cloud_operations', 'anomaly_detection')
_add('N-BaIoT', 'computing_network', 'network_security', 'anomaly_detection')
_add('SD-bench', 'computing_network', 'storage_hardware')
_add('SDR-CESM-ATM SDR-Hurricane-ISABEL SDR-SCALE-LETKF', 'scientific_simulation', 'hpc_climate_atmosphere', 'scientific_qoi')
_add('SDR-Miranda', 'scientific_simulation', 'hpc_fluid_turbulence', 'scientific_qoi')
_add('SDR-HACC SDR-NYX', 'scientific_simulation', 'hpc_cosmology_particles', 'scientific_qoi')
_add('SDR-EXAALT SDR-EXAFEL SDR-QMCPack', 'scientific_simulation', 'hpc_molecular_quantum', 'scientific_qoi')
_add('TFB-Forecasting-Bundle', 'general_benchmark', 'cross_domain_competition', 'forecasting')

_add('NOAA-NDBC-Buoy-NetCDF', 'environment_earth', 'ocean_buoys')
_add('USGS-Geomagnetism', 'environment_earth', 'geomagnetism')
_add('OpenMeteo-Weather', 'environment_earth', 'meteorology')
_add('IRIS-GSN-Seismic', 'environment_earth', 'seismology')
_add('EvalImpLSTS-Wind', 'energy', 'wind_generation', 'forecasting')
_add('LIGO-GWOSC-Strain', 'scientific_simulation', 'gravitational_waves', 'scientific_qoi')
_add('PhysioNet-NSRDB', 'health', 'physiology_waveform')
_add('PhysioNet-EEGMMIDB', 'health', 'electroencephalography', 'classification')
_add('PhysioNet-Sleep-EDF', 'health', 'polysomnography', 'classification')
_add('SMD-ServerMachine', 'computing_network', 'cloud_operations', 'anomaly_detection')
_add('Alibaba-Cluster-2018 Azure-VM-Traces-2019 Azure-Functions-2019', 'computing_network', 'cloud_operations')
_add('Binance-Futures-Klines Binance-Spot-Trades', 'finance', 'crypto_markets')
_add('FHWA-NGSIM-Trajectories', 'transportation', 'road_trajectory')
_add('NOAA-AIS-2023', 'transportation', 'maritime_trajectory')
_add('UCI-HHAR UCI-MHEALTH UCI-WISDM', 'human_activity', 'wearable_imu', 'classification')
_add('UCI-Online-Retail-II UCI-Sales-Weekly', 'commerce_economics', 'retail_sales')
_add('TSB-AD-U TSB-AD-M UCR-Anomaly-2021 NAB-Anomaly', 'general_benchmark', 'cross_domain_anomaly',
     'anomaly_detection')
_add('TCPDBench', 'general_benchmark', 'cross_domain_changepoint', 'changepoint_detection')

_BENCHMARK_SOURCES = frozenset(('TSB-AD-U', 'TSB-AD-M', 'UCR-Anomaly-2021', 'NAB-Anomaly', 'TCPDBench'))
_TSB_DOMAINS = {
    'medical': ('health', 'physiology_waveform'),
    'humanactivity': ('human_activity', 'wearable_imu'),
    'webservice': ('computing_network', 'cloud_operations'),
    'facility': ('industrial', 'equipment_telemetry'),
    'environment': ('environment_earth', 'environmental_signals'),
    'finance': ('finance', 'financial_markets'),
    'traffic': ('transportation', 'traffic_flow'),
}
_TCPD_DOMAINS = {
    'finance': ('financial_markets', 'bank brent_spot usd_isk'),
    'commerce_economics': ('economic_indicators', 'businv children_per_woman construction debt_ireland '
                          'gdp_argentina gdp_croatia gdp_iran gdp_japan uk_coal_employ unemployment_nl us_population'),
    'environment_earth': ('environmental_signals', 'co2_canada global_co2 nile ozone'),
    'transportation': ('traffic_flow', 'jfk_passengers lga_passengers rail_lines seatbelts shanghai_license'),
    'industrial': ('equipment_telemetry', 'centralia quality_control_1 quality_control_2 quality_control_3 '
                   'quality_control_4 quality_control_5 well_log'),
    'human_activity': ('exercise', 'run_log'),
}
_BENCHMARK_HINTS = (
    (r'ecg|ekg|eeg|ppg|apnea|mitbih|mitdb|ltdb|svdb|sddb|heartbeat|respiration|resperation|nihrr|'
     r'internalbleeding|fantasia|staffiiidatabase|tilt(?:apb|table|\d)', 'health', 'physiology_waveform'),
    (r'daphnet|opportunity|humanactivity|walk|gesture|accelerometer|gait|mocap|taichi', 'human_activity', 'wearable_imu'),
    (r'^smap|^msl|spacecraft|satellite', 'industrial', 'spacecraft_telemetry'),
    (r'machine|bearing|swat|wadi|valve|pump|gearbox|industrial', 'industrial', 'equipment_telemetry'),
    (r'utilization|aws|cloud|server|network|cpu|latency|request|iops|webservice|twitter|tweets|adexchange|^smd',
     'computing_network', 'cloud_operations'),
    (r'traffic|dodgers|taxi|pedestrian|metro|vehicle|rideshare', 'transportation', 'traffic_flow'),
    (r'power|energy|electricity|solar|wind[_ -]?turbine|ausgrid|windfarms', 'energy', 'grid_load'),
    (r'bours|stock|bitcoin|currency|exchange_rate|sp500|nasdaq|dow_jones|usd|creditcard', 'finance', 'financial_markets'),
    (r'sales|retail|gdp|unemployment|inflation|wholesale', 'commerce_economics', 'economic_indicators'),
    (r'weather|temperature|precip|climate|seismic|quake|ozone|co2|beach|airquality|nile|sea_level|rainfall|insect',
     'environment_earth', 'environmental_signals'),
)


def _benchmark_domain(entry):
    source = entry['source_dir']
    name = str(entry.get('source_member') or entry.get('entity_id') or entry.get('dataset_id', '')).lower()
    entity = Path(name).stem
    if source == 'TCPDBench':
        for domain, (subdomain, members) in _TCPD_DOMAINS.items():
            if entity in members.split():
                return domain, subdomain
    if source.startswith('TSB-AD'):
        if match := re.search(r'_(\w+?)_tr_\d+', entity):
            category = match[1].rsplit('_', 1)[-1]
            if category == 'synthetic':
                return None
            if category in _TSB_DOMAINS:
                return _TSB_DOMAINS[category]
    if source == 'UCR-Anomaly-2021':
        entity = re.sub(r'^\d+_ucr_anomaly_(?:distorted|noise)?', '', entity)
    for hints, domain, subdomain in _BENCHMARK_HINTS:
        if re.search(hints, entity) or (source == 'NAB-Anomaly' and re.search(hints, str(Path(name).parent))):
            return domain, subdomain
    return None


def is_non_temporal_source(source_dir):
    return source_dir in NON_TEMPORAL_SOURCES


def default_domain(source_dir):
    value = _DIRECT.get(str(source_dir))
    if value:
        return value[0]
    return {
        'Forecast_TS': 'general_benchmark', 'Classic-TS-Reduction': 'general_benchmark',
        'TFB-Monash': 'general_benchmark', 'UCR-2015': 'general_benchmark',
        'UCR-2018': 'general_benchmark', 'TFB-Forecasting-Bundle': 'general_benchmark',
        'ETT-Benchmark': 'energy', 'TFB-Multivariate': 'energy', 'TFB-PEMS': 'transportation',
        'Smoke-Detection-IoT': 'environment_earth', 'Intel-Berkeley-Lab': 'environment_earth',
        'IoT-Temperatures': 'environment_earth', 'FCBench-Phone-gyro': 'human_activity',
    }.get(str(source_dir), 'general_benchmark')


def _identity(entry):
    fields = (entry.get('dataset_id'), entry.get('parent_dataset_id'), entry.get('entity_id'))
    return ' '.join(str(value) for value in fields if value is not None).lower().replace(' ', '_')


def _multi(entry):
    source = entry.get('source_dir', '')
    identity = _identity(entry)
    files = entry.get('source_files', [])
    if isinstance(files, str):
        try:
            files = json.loads(files)
        except (ValueError, TypeError):
            files = [files]
    names = ' '.join(str(value).lower().replace(' ', '_') for value in files)
    key = identity + ' ' + names
    def has(*terms):
        return any(term in key for term in terms)
    if source == 'Forecast_TS':
        if has('etth1','etth2','ettm1','ettm2'): return 'energy','transformer_load','forecasting'
        if has('electricity','ld201','mt_'): return 'energy','grid_load','forecasting'
        if has('traffic'): return 'transportation','traffic_flow','forecasting'
        if has('weather'): return 'environment_earth','meteorology','forecasting'
        if has('exchange_rate'): return 'finance','fx_rates','forecasting'
        if has('national_illness'): return 'health','epidemiology_clinical','forecasting'
        return 'general_benchmark', 'cross_domain_competition', 'forecasting'
    if source == 'Classic-TS-Reduction':
        if has('daily-min-temperatures') or has('temp'): return 'environment_earth','meteorology','forecasting'
        if has('monthly-beer-production') or has('beer'): return 'commerce_economics','retail_sales','forecasting'
        if has('power','elec'): return 'energy','grid_load','forecasting'
        return 'general_benchmark', 'cross_domain_competition', 'forecasting'
    if source == 'TFB-Monash':
        rules = [
            (('kaggle_web_traffic',), ('computing_network', 'web_traffic')),
            (('australian_electricity_demand', 'elecdemand', 'electricity_', 'london_smart_meters'), ('energy', 'grid_load')),
            (('solar_', 'wind_'), ('energy', 'renewable_generation')),
            (('traffic_', 'pedestrian_counts', 'covid_mobility'), ('transportation', 'traffic_flow')),
            (('rideshare', 'vehicle_trips'), ('transportation', 'mobility_rideshare')),
            (('weather', 'oikolab_weather', 'temperature_rain'), ('environment_earth', 'meteorology')),
            (('kdd_cup_2018',), ('environment_earth', 'air_quality')),
            (('saugeenday', 'sunspot'), ('environment_earth', 'hydrology_astronomy')),
            (('bitcoin',), ('finance', 'crypto_blockchain')),
            (('nn5_', 'cif_2016'), ('finance', 'banking_cashflow')),
            (('dominick', 'car_parts'), ('commerce_economics', 'retail_sales')),
            (('fred_md',), ('commerce_economics', 'macro_economics')),
            (('tourism_',), ('commerce_economics', 'tourism')),
            (('hospital', 'covid_deaths', 'us_births'), ('health', 'epidemiology_clinical')),
        ]
        for prefixes, pair in rules:
            if has(*prefixes):
                return (*pair, 'forecasting')
        return 'general_benchmark', 'cross_domain_competition', 'forecasting'
    if source in ('UCR-2018', 'UCR-2015'):
        tokens = set(key.replace('/', ' ').replace('.', ' ').replace('-', ' ').replace('_', ' ').split())
        if any(token.startswith('ecg') or token == 'twoleadecg' for token in tokens):
            return 'health', 'cardiac_ecg', 'classification'
        rules = (
            ({'forda', 'fordb', 'wafer'}, 'industrial', 'industrial_sensors'),
            ({'beef', 'coffee', 'strawberry'}, 'industrial', 'spectroscopy'),
            ({'electricdevices', 'acsf1', 'freezerregulartrain', 'housetwenty', 'powercons', 'italypowerdemand'},
             'energy', 'building_energy'),
            ({'earthquakes', 'starlightcurves', 'insectwingbeatsound', 'lightning2', 'motestrain', 'sonyaiborobotsurface1'},
             'environment_earth', 'environmental_signals'),
            ({'melbournepedestrian', 'plane', 'chinatown'}, 'transportation', 'traffic_flow'),
            ({'cricketx', 'gunpoint', 'uwavegesturelibraryall'}, 'human_activity', 'gesture_motion'),
        )
        for datasets, domain, subdomain in rules:
            if tokens & datasets:
                return domain, subdomain, 'classification'
        if any(token.startswith('freezer') for token in tokens):
            return 'energy', 'building_energy', 'classification'
        if has('allgesturewiimote'):
            return 'human_activity', 'gesture_motion', 'classification'
        if tokens & {'adiac', 'arrowhead', 'beetlefly', 'birdchicken', 'car'}:
            return 'general_benchmark', 'image_contour', 'classification'
        if tokens & {'bme', 'cbf', 'trace'}:
            return 'general_benchmark', 'synthetic_waveform', 'classification'
        return 'general_benchmark', 'cross_domain_classification', 'classification'
    return None


def classify_entry(entry, *, strict=False):
    source = entry.get('source_dir', '')
    direct = _DIRECT.get(source)
    if direct:
        domain, subdomain, task = direct
        if source in _BENCHMARK_SOURCES and (hint := _benchmark_domain(entry)):
            domain, subdomain = hint
    else:
        multi = _multi(entry)
        if multi:
            domain, subdomain, task = multi
        elif strict:
            raise ValueError(f'unknown dataset source: {source!r} ({entry.get("dataset_id", "")})')
        else:
            domain, subdomain, task = 'general_benchmark', 'unclassified', 'general_storage'
    if (entry.get('layout') == 'scientific_field' or entry.get('time_semantics') == 'spatial_grid'
            or entry.get('representation') == 'spatial'):
        temporal = 'spatial_field'
    elif entry.get('time_semantics') == 'non_temporal' or is_non_temporal_source(source):
        temporal = 'non_temporal_table'
    elif entry.get('has_time_axis') or entry.get('source_has_timestamp'):
        temporal = 'time_series_timestamped'
    else:
        temporal = 'time_series_indexed'
    return dict(domain=domain, subdomain=subdomain, downstream_task=task, temporal_nature=temporal)


def apply_taxonomy(entry, *, strict=False):
    entry.update(classify_entry(entry, strict=strict))
    return entry


def _atomic_json(path, data):
    path = Path(path)
    fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def migrate_outputs(outputs_root, *, features_dir=None, strict=True):
    from .pool import ROOTS
    from . import catalog

    root = Path(outputs_root)
    lookup, counts = {}, {}
    for publish_root in ROOTS.values():
        path = root / publish_root / 'canonical_manifest.json'
        manifest = json.loads(path.read_text(encoding='utf-8'))
        for entry in manifest['datasets']:
            apply_taxonomy(entry, strict=strict)
            counts[publish_root] = counts.get(publish_root, 0) + 1
            for relpath_key in ('path', 'csv_path', 'mask_path'):
                relpath = entry.get(relpath_key)
                if relpath:
                    lookup[(publish_root, relpath)] = entry
            lookup.setdefault(('', str(entry.get('dataset_id', ''))), entry)
        _atomic_json(path, manifest)
    catalog.generate(root)
    feature_counts = {}
    if features_dir is not None:
        from analysis.features.catalog import TABLE_COLUMNS
        for path in sorted(Path(features_dir).glob('*.csv')):
            with path.open(encoding='utf-8', newline='') as stream:
                reader = csv.DictReader(stream)
                fields = reader.fieldnames or []
                if not {'dataset_id', 'domain'}.issubset(fields):
                    continue
                new_fields = [name for name in fields if name not in {'subdomain','downstream_task','temporal_nature'}]
                at = new_fields.index('domain') + 1
                new_fields[at:at] = ['subdomain','downstream_task','temporal_nature']
                fd, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent, text=True)
                matched = rows = written = 0
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8', newline='') as output:
                        writer = csv.DictWriter(output, fieldnames=new_fields, extrasaction='ignore')
                        writer.writeheader()
                        for row in reader:
                            rows += 1
                            entry = lookup.get((row.get('publish_root',''), row.get('relpath','')))
                            entry = entry or lookup.get(('', row.get('dataset_id','')))
                            if entry is None:
                                raise ValueError(f'unmatched feature row in {path}: {row.get("dataset_id")}')
                            matched += 1
                            row.update({key: entry[key] for key in ('domain','subdomain','downstream_task','temporal_nature')})
                            writer.writerow(row)
                            written += 1
                        if matched != rows or written != rows:
                            raise AssertionError(f'{path}: matched {matched} and wrote {written} of {rows} rows')
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary, path)
                finally:
                    if os.path.exists(temporary): os.unlink(temporary)
                feature_counts[path.name] = rows
    return {'manifests': counts, 'features': feature_counts}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--outputs-root', required=True)
    parser.add_argument('--features-dir')
    args = parser.parse_args(argv)
    migrate_outputs(args.outputs_root, features_dir=args.features_dir)


if __name__ == '__main__':
    main()
