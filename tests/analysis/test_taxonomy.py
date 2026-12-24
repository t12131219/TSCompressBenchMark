import csv
import json
from pathlib import Path

import numpy as np
import pytest

from analysis.etl import taxonomy
from analysis.etl.pool import ROOTS
from analysis.features.catalog import DESCRIPTION_COLUMNS


def test_known_source_registry_uses_only_canonical_domains():
    from analysis.etl.build_canonical_pool import SOURCES

    assert len(SOURCES) == 100
    forbidden = {'classification', 'mixed_forecasting', 'non_temporal', 'sensor_network', 'traffic',
                 'retail', 'economics', 'business', 'cloud_operations', 'network_telemetry',
                 'ecology', 'seismology', 'meteorology'}
    for source, (domain, _) in SOURCES.items():
        assert taxonomy.default_domain(source) == domain
        result = taxonomy.classify_entry({'source_dir': source, 'dataset_id': source}, strict=True)
        assert result['domain'] in taxonomy.VALID_DOMAINS
        assert result['domain'] not in forbidden
        assert result['downstream_task'] in taxonomy.VALID_DOWNSTREAM_TASKS
        assert result['temporal_nature'] in taxonomy.VALID_TEMPORAL_NATURES


def test_multi_domain_dispatch_and_unknown_strictness():
    forecast = {
        **dict.fromkeys(('ETTh1', 'ETTh2', 'ETTm1', 'ETTm2'), 'energy'),
        **dict.fromkeys(('electricity', 'LD2011', 'LD2012', 'LD2013', 'LD2014', 'MT_123'), 'energy'),
        'traffic': 'transportation', 'weather': 'environment_earth',
        'exchange_rate': 'finance', 'national_illness': 'health',
    }
    for dataset, expected in forecast.items():
        result = taxonomy.classify_entry({'source_dir': 'Forecast_TS', 'dataset_id': dataset})
        assert result['domain'] == expected
        assert result['downstream_task'] == 'forecasting'

    monash = {
        'australian_electricity_demand_weekly': 'energy', 'elecdemand': 'energy',
        'electricity_weekly': 'energy', 'london_smart_meters': 'energy',
        'solar_10_minutes': 'energy', 'wind_farms': 'energy',
        'traffic_hourly': 'transportation', 'pedestrian_counts': 'transportation',
        'covid_mobility': 'transportation', 'rideshare': 'transportation',
        'vehicle_trips': 'transportation', 'weather': 'environment_earth',
        'oikolab_weather': 'environment_earth', 'temperature_rain': 'environment_earth',
        'kdd_cup_2018': 'environment_earth', 'saugeenday': 'environment_earth',
        'sunspot': 'environment_earth', 'bitcoin': 'finance', 'nn5_weekly': 'finance',
        'cif_2016': 'finance', 'dominick': 'commerce_economics', 'car_parts': 'commerce_economics',
        'fred_md': 'commerce_economics', 'tourism_monthly': 'commerce_economics',
        'hospital': 'health', 'covid_deaths': 'health', 'us_births': 'health',
        'kaggle_web_traffic': 'computing_network',
        'kaggle_web_traffic_dataset_without_missing_values': 'computing_network',
        'kaggle_web_traffic_weekly_dataset': 'computing_network',
        'm1_yearly': 'general_benchmark',
        'm3_monthly': 'general_benchmark', 'm4_hourly': 'general_benchmark',
    }
    for dataset, expected in monash.items():
        result = taxonomy.classify_entry({'source_dir': 'TFB-Monash', 'dataset_id': dataset})
        assert result['domain'] == expected
        assert result['downstream_task'] == 'forecasting'

    ucr = {
        'ACSF1': 'energy', 'AllGestureWiimoteX': 'human_activity',
        'AllGestureWiimoteY': 'human_activity', 'AllGestureWiimoteZ': 'human_activity',
        'Beef': 'industrial', 'Adiac': 'general_benchmark', 'ArrowHead': 'general_benchmark',
        'BeetleFly': 'general_benchmark', 'BirdChicken': 'general_benchmark',
        'Car': 'general_benchmark', 'BME': 'general_benchmark', 'CBF': 'general_benchmark',
    }
    for dataset, expected in ucr.items():
        result = taxonomy.classify_entry({'source_dir': 'UCR-2018', 'dataset_id': dataset})
        assert result['domain'] == expected
        assert result['downstream_task'] == 'classification'

    classics = {
        'daily-min-temperatures': 'environment_earth', 'monthly-beer-production': 'commerce_economics',
        'power': 'energy', 'elec': 'energy',
    }
    for dataset, expected in classics.items():
        assert taxonomy.classify_entry({'source_dir': 'Classic-TS-Reduction', 'dataset_id': dataset})['domain'] == expected

    assert taxonomy.classify_entry({'source_dir': 'unknown'})['domain'] == 'general_benchmark'
    with pytest.raises(ValueError):
        taxonomy.classify_entry({'source_dir': 'unknown'}, strict=True)


@pytest.mark.parametrize('source', ['POI', 'City-lat-lon', 'SD-bench'])
def test_non_temporal_sources(source):
    entry = {'source_dir': source, 'time_semantics': 'non_temporal'}
    assert taxonomy.is_non_temporal_source(source)
    assert taxonomy.classify_entry(entry)['temporal_nature'] == 'non_temporal_table'


def test_taxonomy_temporal_precedence():
    assert taxonomy.classify_entry({'source_dir': 'x', 'representation': 'spatial'})['temporal_nature'] == 'spatial_field'
    assert taxonomy.classify_entry({'source_dir': 'x', 'source_has_timestamp': True})['temporal_nature'] == 'time_series_timestamped'


def test_migrate_outputs_and_feature_csvs(tmp_path):
    root = tmp_path / 'outputs'
    root.mkdir()
    entries = []
    for index, (kind, publish_root) in enumerate(ROOTS.items()):
        folder = root / publish_root
        folder.mkdir()
        arr = np.array([index, index + 1], dtype=np.int16)
        relpath = f'{kind}/sample.npy'
        (folder / relpath).parent.mkdir(parents=True)
        np.save(folder / relpath, arr)
        entry = {
            'dataset_id': f'sample-{kind}', 'source_dir': 'POI', 'entity_id': 'x', 'path': relpath,
            'representation': kind, 'layout': '1d_values', 'time_semantics': 'non_temporal',
            'dtype': 'int16', 'shape': [2], 'row_count': 2, 'file_size_bytes': (folder / relpath).stat().st_size,
            'value_bytes': 4, 'time_bytes': 0, 'has_time_axis': False, 'temporal_class': 'NoTS',
        }
        entries.append((publish_root, relpath, entry))
        (folder / 'canonical_manifest.json').write_text(json.dumps({'datasets': [entry]}), encoding='utf-8')
    features = tmp_path / 'features'
    features.mkdir()
    feature_path = features / 'all_univariate.csv'
    publish_root, relpath, item = entries[0]
    with feature_path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=['dataset_id', 'publish_root', 'relpath', 'domain', 'feature'])
        writer.writeheader()
        writer.writerow({'dataset_id': item['dataset_id'], 'publish_root': publish_root,
                         'relpath': relpath, 'domain': 'old', 'feature': '1'})
    original = (root / publish_root / relpath).read_bytes()

    result = taxonomy.migrate_outputs(root, features_dir=features)

    assert result['manifests'] == {name: 1 for name in ROOTS.values()}
    for name in ROOTS.values():
        migrated = json.loads((root / name / 'canonical_manifest.json').read_text())['datasets'][0]
        assert migrated['domain'] == 'environment_earth'
        assert migrated['temporal_nature'] == ('spatial_field' if name == ROOTS['spatial'] else 'non_temporal_table')
        assert migrated['temporal_class'] == 'NoTS'
        assert migrated['path'] == f'{next(kind for kind, publish in ROOTS.items() if publish == name)}/sample.npy'
    assert (root / publish_root / relpath).read_bytes() == original
    with feature_path.open(newline='', encoding='utf-8') as stream:
        reader = csv.DictReader(stream)
        assert reader.fieldnames == ['dataset_id', 'publish_root', 'relpath', 'domain',
                                     'subdomain', 'downstream_task', 'temporal_nature', 'feature']
        rows = list(reader)
    assert len(rows) == 1
    assert result['features'] == {'all_univariate.csv': 1}
    assert rows[0]['subdomain'] == 'geospatial'
    with (root / 'dataset_catalog.csv').open(newline='', encoding='utf-8') as stream:
        assert 'subdomain' in csv.DictReader(stream).fieldnames
    assert (root / 'DATASET_SUMMARY.md').is_file()
