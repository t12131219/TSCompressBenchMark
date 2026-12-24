"""Build an offline canonical dataset pool from the read-only source tree."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import csv
import json
from hashlib import file_digest
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
import zlib

import numpy as np

from . import catalog, csv_mirror, missing_suite, precision_control, query_workloads, taxonomy, v5_sources
from .binary_sources import bearing, particle_stream, physionet, scientific, seismic
from .market_weather import blockchair, infore, neon, stocks
from .pool import COUNT_FIELDS, ROOTS, Pool, SEED, TICKS_PER_MS, VERSION, save_array, timestamp_order_stats
from .sequence_sources import har, monash, nbaiot, pamap, ucr
from .tables import basel, generic_tables, online_retail
from .extra_sources import (cmu_mocap, ett_benchmark, food_prices, forecast_ts, geolife, heterogeneous_csv,
                            intel_berkeley, iot_temperatures, phone_gyro, public_bi,
                            tfb_multivariate, tfb_pems, vehicle_charge)


SOURCES = {
    'Forecast_TS': ('general_benchmark', forecast_ts),
    'TFB-Forecasting-Bundle': ('general_benchmark', None),
    'FCBench-Phone-gyro': ('human_activity', phone_gyro),
    'IoT-Temperatures': ('environment_earth', iot_temperatures),
    'Intel-Berkeley-Lab': ('environment_earth', intel_berkeley),
    'TFB-PEMS': ('transportation', tfb_pems),
    'TFB-Multivariate': ('energy', tfb_multivariate),
    'ETT-Benchmark': ('energy', ett_benchmark),
    'Food-prices': ('commerce_economics', food_prices),
    **{key: (domain, heterogeneous_csv) for key, domain in {
        'Smoke-Detection-IoT': 'environment_earth', 'Classic-TS-Reduction': 'general_benchmark',
        'DEPADD-demand': 'energy', 'GVGS-JPSales': 'commerce_economics',
        'UCI-Accelerometer': 'human_activity', 'REDD-Part': 'energy',
    }.items()},
    'Vehicle-charge': ('transportation', vehicle_charge),
    'GeoLife': ('transportation', geolife),
    'CMU-Mocap': ('human_activity', cmu_mocap),
    'PublicBI-Arade': ('commerce_economics', public_bi),
    'PublicBI-CMSprovider': ('commerce_economics', public_bi),
    'PublicBI-CommonGovernment': ('commerce_economics', public_bi),
    'PublicBI-Medicare1': ('commerce_economics', public_bi),
    'PublicBI-Medicare2': ('commerce_economics', public_bi),
    'PublicBI-NYC': ('commerce_economics', public_bi),
    'SDR-HACC': ('scientific_simulation', particle_stream),
    'SDR-EXAALT': ('scientific_simulation', particle_stream),
    'SDR-EXAFEL': ('scientific_simulation', particle_stream),
    **dict.fromkeys(('Air-pressure', 'IR-bio-temp', 'Wind-dir-and-speed', 'Dew-point-temp', 'PM10-dust'), ('environment_earth', neon)),
    **dict.fromkeys(('Basel-temp', 'Basel-wind'), ('environment_earth', basel)),
    **dict.fromkeys(('Stocks-USA', 'Stocks-UK', 'Stocks-DE'), ('finance', stocks)),
    **dict.fromkeys(('SDR-CESM-ATM', 'SDR-Hurricane-ISABEL', 'SDR-Miranda', 'SDR-NYX', 'SDR-SCALE-LETKF', 'SDR-QMCPack'), ('scientific_simulation', scientific)),
    **dict.fromkeys(('PhysioNet-MIT-BIH', 'PhysioNet-BIDMC'), ('health', physionet)),
    **dict.fromkeys(('UCR-2015', 'UCR-2018'), ('general_benchmark', ucr)),
    'INFORE-2019': ('finance', infore),
    'N-BaIoT': ('computing_network', nbaiot),
    'Blockchair-Bitcoin': ('finance', blockchair),
    'IRIS-Seismic-Raw': ('environment_earth', seismic),
    'CWRU-Bearing': ('industrial', bearing),
    'TFB-Monash': ('general_benchmark', monash),
    'Online-retail': ('commerce_economics', online_retail),
    'PAMAP2': ('human_activity', pamap),
    'UCI-HAR': ('human_activity', har),
    **{key: (domain, generic_tables) for key, domain in {
        'ATimeSeries-Alibaba': 'computing_network', 'AMPds2': 'energy', 'Beijing-air': 'environment_earth',
        'Household-power': 'energy', 'Appliances-energy': 'energy', 'UCI-gas': 'industrial',
        'Dodgers-loop': 'transportation', 'Metro-Traffic': 'transportation', 'LW-precipitation': 'environment_earth',
        'Air-sensor': 'environment_earth', 'Bitcoin-price': 'finance', 'Bird-migration-InfluxDB': 'environment_earth',
        'Bird-migration-Movebank': 'environment_earth', 'City-temp': 'environment_earth', 'POI': 'environment_earth',
        'SD-bench': 'computing_network', 'City-lat-lon': 'environment_earth',
    }.items()},
    **{key: (taxonomy.default_domain(key), adapter) for key, adapter in {
        'IRIS-GSN-Seismic': seismic,
        'PhysioNet-NSRDB': physionet,
        'NOAA-NDBC-Buoy-NetCDF': v5_sources.ndbc_netcdf,
        'EvalImpLSTS-Wind': v5_sources.evalimplsts_wind,
        'LIGO-GWOSC-Strain': v5_sources.ligo_strain,
        'PhysioNet-EEGMMIDB': v5_sources.physionet_edf,
        'PhysioNet-Sleep-EDF': v5_sources.physionet_edf,
        'SMD-ServerMachine': v5_sources.smd_server,
        'TSB-AD-U': v5_sources.tsb_ad,
        'TSB-AD-M': v5_sources.tsb_ad,
        'UCR-Anomaly-2021': v5_sources.ucr_anomaly,
        'NAB-Anomaly': v5_sources.nab_anomaly,
        'TCPDBench': v5_sources.tcpdbench,
        'Alibaba-Cluster-2018': v5_sources.alibaba_cluster_2018,
        'Azure-VM-Traces-2019': v5_sources.azure_vm_2019,
        'Azure-Functions-2019': v5_sources.azure_functions_2019,
        'Binance-Futures-Klines': v5_sources.binance_futures_klines,
        'Binance-Spot-Trades': v5_sources.binance_spot_trades,
        'USGS-Geomagnetism': v5_sources.usgs_geomag,
        'OpenMeteo-Weather': v5_sources.openmeteo_weather,
        'FHWA-NGSIM-Trajectories': v5_sources.fhwa_ngsim,
        'NOAA-AIS-2023': v5_sources.noaa_ais,
        'UCI-HHAR': v5_sources.uci_hhar,
        'UCI-MHEALTH': v5_sources.uci_mhealth,
        'UCI-WISDM': v5_sources.uci_wisdm,
        'UCI-Online-Retail-II': v5_sources.uci_online_retail_ii,
        'UCI-Sales-Weekly': v5_sources.uci_sales_weekly,
    }.items()},
}


SOURCES = {key: (taxonomy.default_domain(key), adapter) for key, (_, adapter) in SOURCES.items()}


OUTCOMES = ('published_clean', 'published_missing_real', 'published_missing_synthetic', 'published_spatial',
            'published_control', 'published_legacy_repro', 'extracted_from_cache', 'skipped_duplicate',
            'deferred_excluded', 'skipped_unextracted', 'excluded_empty_or_degenerate', 'not_applicable', 'error')


def _process(args):
    source, output, key, cache, staging, prefer_forecast = args
    domain, adapter = SOURCES[key]
    pool = Pool(source, output, domain, extracted_cache=cache, staging=staging)
    pool.prefer_forecast = prefer_forecast
    inventory = pool.relative(sorted(p for p in source.rglob('*') if p.is_file()))
    status = 'skipped'
    if source.is_dir() or pool.extracted_source(key) is not None:
        try:
            if adapter is None:
                status = 'deferred_excluded'
                for path in inventory or [key]:
                    pool.record([path], status, 'Source package is deferred in Task Package A.')
            else:
                adapter(pool)
            if pool.counts['parse_error'] or any(row.get('status') == 'error' for row in pool.parse_stats.values()):
                status = 'partial'
            elif pool.entries or pool.candidates:
                status = 'ok'
            elif any(item['skipped_duplicate'] for item in pool.source_stats.values()):
                status = 'skipped_duplicate'
        except (OSError, ValueError, RuntimeError, KeyError, OverflowError, EOFError,
                BadZipFile, ParseError, struct.error, zlib.error) as exc:
            status = 'error'
            pool.notes.append(f'{type(exc).__name__}: {exc}')
    else:
        pool.notes.append('source directory is absent')
    for path in inventory:
        pool.source_stats[path]
    unit = ('series' if key == 'TFB-Monash' else
            'elements' if adapter in (scientific, particle_stream, phone_gyro) else 'rows')
    report = dict(source_dir=key, count_unit=unit, raw_records_read=pool.raw, **pool.counts, status=status,
                  missing_candidates=len(pool.candidates), notes='; '.join(dict.fromkeys(pool.notes)))
    return pool.entries, pool.candidates, report, dict(pool.source_stats), dict(pool.file_notes), dict(pool.parse_stats)


def _choose(entries, limit, *, per_source, preferred, include_wide=False):
    """Favor uncovered domains, dtypes, time-axis classes and dimensions."""
    keys = ('domain', 'dtype', 'temporal_class', 'layout')
    covered = [set() for _ in keys]
    used = Counter()
    remaining = sorted(entries, key=lambda e: (not preferred(e), e['row_count'], e['dataset_id']))
    for _ in range(limit):
        options = (e for e in remaining if used[e['source_dir']] < per_source)
        item = max(options, key=lambda e: (include_wide and not covered[1].intersection(('int64', 'uint64'))
                                           and e['dtype'] in ('int64', 'uint64'),
                                           sum(e[k] not in seen for k, seen in zip(keys, covered)),
                                           preferred(e), not used[e['source_dir']]), default=None)
        if item is None:
            return
        remaining.remove(item)
        used[item['source_dir']] += 1
        for k, seen in zip(keys, covered):
            seen.add(item[k])
        yield item



def _missing_parents(clean):
    eligible = [e for e in clean if 2 <= e['row_count'] <= 500_000
                and e['layout'] != '3d_temporal_tensor' and e['value_bytes'] <= 16_000_000]
    return _choose(eligible, 20, per_source=2, include_wide=True, preferred=lambda e: e['row_count'] >= 1_000)

def _controls(root, entries):
    rng = np.random.default_rng(SEED)
    eligible = [e for e in entries if e['layout'] != '3d_temporal_tensor' and e['value_bytes'] <= 16_000_000
                and e['row_count'] >= 2 and e['time_semantics'] != 'non_temporal']
    for item in _choose(eligible, 20, per_source=2, preferred=lambda e: e['row_count'] >= 256):
        data = np.load(root / ROOTS['v'] / item['path'], mmap_mode='r', allow_pickle=False)
        pool = Pool(Path(item['source_dir']), root, item['domain'])
        pool.emit(item['entity_id'], data[rng.permutation(len(data))], item['columns'],
                  name=item['dataset_id'].split('__', 1)[1] + '__shuffled',
                  view='shuffled_control', semantics='shuffled_index', source_dtype=item['source_dtype'],
                  origin=item['numeric_origin'], files=item['source_files'], control_of=item['dataset_id'],
                  parent_dataset_id=item['dataset_id'], shuffle_seed=SEED,
                  observation_id=item['observation_id'], split_group=item['split_group'],
                  transform=item['provenance_transform'] + '; permute_rows_seed_42')
        yield from pool.entries



def _jitter_ooo_controls(root, tv_entries):
    folder = root / ROOTS['tv']
    eligible = [item for item in tv_entries if item['time_semantics'] == 'regular_exact'
                and item['row_count'] >= 101]
    for item in _choose(eligible, 10, per_source=2, include_wide=True,
                        preferred=lambda entry: entry['row_count'] >= 1000):
        original = np.load(folder / item['path'], mmap_mode='r', allow_pickle=False, max_header_size=65536)
        ticks = original['timestamp']
        n = len(ticks)
        cadence = int(ticks[1]) - int(ticks[0])
        if cadence <= 0 or not np.all(np.diff(ticks) == cadence):
            continue
        rng = np.random.default_rng(SEED)
        variants = [('jitter', ms) for ms in (1, 5, 15)] + [('ooo', percent) for percent in (1, 5)]
        for kind, magnitude in variants:
            data = original.copy()
            if kind == 'jitter':
                # Keep the jitter control ordered, independently of the disorder control.
                amplitude = min(magnitude * TICKS_PER_MS[item['time_unit']], (cadence - 1) // 2)
                data['timestamp'] += rng.integers(-amplitude, amplitude + 1, size=n)
                settings = dict(jitter_bound_ms=magnitude, jitter_bound_ticks=amplitude)
                variant = f'jitter_{magnitude}ms'
            else:
                # Swap disjoint pairs of adjacent observations, including their values.
                count = round((n - 1) * magnitude / 100)
                pairs = 2 * rng.choice(n // 2, count, replace=False)
                data[pairs], data[pairs + 1] = original[pairs + 1], original[pairs]
                settings = dict(target_out_of_order_ratio=magnitude / 100, max_displacement_rows=1)
                variant = f'ooo_{magnitude}pct'
            key = f'{item["dataset_id"]}__{variant}'
            path = f'jitter_ooo_control/{key}.npy'
            size = save_array(folder / path, data)
            yield dict(item, dataset_id=key, parent_dataset_id=item['dataset_id'], parent_relpath=item['path'],
                       view='jitter_ooo_control', pool='jitter_ooo_control', variant=variant, path=path,
                       file_size_bytes=size, seed=SEED, eligible_tracks=['jitter_ooo_control'], label_path=None,
                       time_semantics='irregular_jitter' if kind == 'jitter' else 'irregular_event',
                       v_bytes_verified=kind == 'jitter', **settings,
                       **timestamp_order_stats(data['timestamp']),
                       provenance_transform=item['provenance_transform'] + f'; apply_{variant}')


def _trace(records, root, representation, item, path, variant, *, extra_step=None):
    steps = item['provenance_transform'].split('; ')
    if extra_step:
        steps.extend(extra_step.split('; '))
    with (root / path).open('rb') as stream:
        sha = file_digest(stream, 'sha256').hexdigest()
    record = dict(raw_merged_paths=item['source_files'], dataset_id=item['dataset_id'],
                  representation=representation, variant=variant, output_root=root.name,
                  output_relpath=path, output_path=path, sha256=sha, steps=steps,
                  inputs=dict(raw_merged_paths=item['source_files'], entity_id=item['entity_id'],
                              columns=item['columns'], source_members=item.get('source_members', item.get('source_member'))))
    record['outputs'] = dict(dtype=item['dtype'], shape=item['shape'], length=item['row_count'])
    for key in ('parent_dataset_id', 'parent_relpath', 'shuffle_seed', 'seed', 'missing_pattern',
                'target_missing_rate', 'slice_axis', 'slice_index', 'sensor_index', 'flatten_order', 'axis_order',
                'split_group', 'observation_id', 'field_shape', 'parent_field_shape', 'zfp_field_shape', 'input_rows', 'row_count',
                'source_row_offset', 'source_rows', 'slice_offset', 'slice_rows', 'dtype', 'shape', 'method', 'mask_path',
                'source_dtype', 'fill_rules', 'resolved_fill_values', 'before_values_sha256', 'after_values_sha256', 'impute'):
        if key in item:
            record[key] = item[key]
    records.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n')


def _write_publications(root, entries):
    masks = set()
    mask_sizes = {}
    manifests = {}
    with (root / 'publication_records' / 'transformation_trace.jsonl').open('w', encoding='utf-8') as trace:
        for representation, group in entries.items():
            group.sort(key=lambda e: (e['dataset_id'], e['representation']))
            folder = root / ROOTS[representation]
            for e in group:
                if e.get('path'):
                    e['file_size_bytes'] = (folder / e['path']).stat().st_size
                    e['storage_shape'] = [e['row_count']] if e['has_time_axis'] else e['shape']
                if mask := e.get('mask_path'):
                    if mask not in mask_sizes:
                        mask_sizes[mask] = (folder / mask).stat().st_size
                    e['mask_file_size_bytes'] = mask_sizes[mask]
                if e.get('csv_path') and representation == 'v':
                    e['csv_file_size_bytes'] = (folder / e['csv_path']).stat().st_size
            manifest = dict(schema='canonical_pool', etl_version=VERSION, seed=SEED,
                            representation=representation, datasets=group)
            (folder / 'canonical_manifest.json').write_text(
                json.dumps(manifest, ensure_ascii=False, allow_nan=False, indent=2) + '\n', encoding='utf-8')
            manifests[representation] = manifest
            for e in group:
                if e.get('path'):
                    _trace(trace, folder, e['representation'], e, e['path'], e.get('variant', e['view']))
                if e.get('csv_path') and representation == 'v':
                    _trace(trace, folder, 'v', e, e['csv_path'], 'csv_mirror', extra_step='export_complete_csv; verify_typed_round_trip')
                mask = e.get('mask_path')
                if mask and mask not in masks:
                    masks.add(mask)
                    source_transform = e['provenance_transform'].split('; apply_', 1)[0]
                    _trace(trace, folder, 'missing_suite',
                           dict(e, dataset_id=e['experiment_window_id'], provenance_transform=source_transform,
                                dtype='bool', shape=e['mask_shape'], row_count=e['mask_shape'][0]),
                           mask, 'mask', extra_step='save_shared_missing_mask')
    return manifests


def _audit(folder, reports, file_stats, file_notes, groups, csv_results, candidates, parse_rows):
    def record(item, outcome):
        for file in item['source_files']:
            file_stats.setdefault(file, Counter())[outcome] += 1

    for item in groups['v']:
        if item['pool'] == 'shuffled_control':
            record(item, 'published_control')
    failures = []
    published_real = set()
    for item in groups['missing_suite']:
        if item['status'] == 'not_applicable':
            record(item, 'not_applicable')
            failures.append(item)
        elif item.get('path') and item['representation'] == 'v':
            record(item, 'published_missing_' + item['origin'])
            if item['origin'] == 'real':
                published_real.add(item['parent_dataset_id'])
    for item, _, _ in candidates:
        if item['dataset_id'] not in published_real:
            for path in item['source_files']:
                file_stats[path]['not_applicable'] += 1
                file_notes.setdefault(path, []).append('real-missing candidate outside the representative selection')
    by_source = {r['source_dir']: r for r in reports}
    parsed = {row['raw_relpath']: row for row in parse_rows if row.get('raw_member') is None}
    files = []
    for file, counts in sorted(file_stats.items()):
        source = file.split('/', 1)[0]
        if not any(counts[k] for k in OUTCOMES):
            counts['error' if by_source.get(source, {}).get('status') == 'error' else 'not_applicable'] = 1
        info = parsed.get(file, {})
        files.append(dict(source_dir=source, source_file=file, missing_candidates=counts['missing_candidates'],
                          count_unit=by_source.get(source, {}).get('count_unit'),
                          **{key: info.get(key) for key in ('raw_records_read', *COUNT_FIELDS)},
                          status=';'.join(k for k in OUTCOMES if counts[k]),
                          notes='; '.join(dict.fromkeys(file_notes.get(file, []))),
                          **{k: counts[k] for k in OUTCOMES}))
    fieldnames = ('source_dir', 'source_file', 'count_unit', 'raw_records_read', *COUNT_FIELDS,
                  'missing_candidates', *OUTCOMES, 'status', 'notes')
    totals = {source: Counter() for source in by_source}
    for row in files:
        totals.setdefault(row['source_dir'], Counter()).update({k: row[k] for k in OUTCOMES})
    for r in reports:
        r.update({k: totals[r['source_dir']][k] for k in OUTCOMES})
    with (folder / 'reconciliation_report.csv').open('w', encoding='utf-8', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(reports)
        writer.writerows(files)
    with (folder / 'COVERAGE_AUDIT.md').open('w', encoding='utf-8') as stream:
        def line(text=''):
            print(text, file=stream)
        line('# Canonical publication coverage')
        line('\n| Representation | Manifest records | Physical arrays |\n|---|---:|---:|')
        for name, group in groups.items():
            line(f'| {name} | {len(group)} | {sum(bool(e.get("path")) for e in group)} |')
        line('\n## Source reconciliation\n')
        line('Source counts reconcile units read. File outcomes are counted separately from input units and may overlap.')
        line('\n| Source | Status | Units | Read | Valid | Metadata or duplicate | Missing | Parse errors | Missing candidates |\n'
             '|---|---|---|---:|---:|---:|---:|---:|---:|')
        for r in reports:
            line('| ' + ' | '.join(str(r[k]) for k in ('source_dir', 'status', 'count_unit', 'raw_records_read',
                                                      *COUNT_FIELDS, 'missing_candidates')) + ' |')
        line('\n| File outcome | Files |\n|---|---:|')
        for outcome in OUTCOMES:
            line(f'| {outcome} | {sum(r[outcome] > 0 for r in files)} |')
        line('\n## Clean pool coverage')
        clean = [e for e in groups['v'] if e['pool'] == 'main']
        for key in ('dtype', 'domain', 'temporal_class', 'layout', 'size_tier', 'zero_run_regime', 'coupling_regime'):
            counts = Counter(e[key] or 'undefined' for e in clean)
            line(f'\n- {key}: ' + ', '.join(f'{k} ({v})' for k, v in sorted(counts.items())))
        line('\n## Complete CSV mirrors\n')
        verified = [r for _, r in csv_results if r['status'] == 'ok']
        line(f'- Verified: {len(verified)}/{len(csv_results)}; total bytes: {sum(r["bytes"] for r in verified)}')
        for item, result in csv_results:
            detail = f'{result["rows"]} rows, {result["bytes"]} bytes' if result['status'] == 'ok' else result['reason']
            line(f'- `{item["dataset_id"]}`: {result["status"]}, {detail}')
        line('\n## Missing suite\n')
        for (origin, status), count in sorted(Counter((e['origin'], e['status']) for e in groups['missing_suite']).items()):
            line(f'- {origin}, {status}: {count}')
        line(f'- Shared masks: {len({e["mask_path"] for e in groups["missing_suite"] if e.get("mask_path")})}')
        for item in failures:
            line(f'- `{item["dataset_id"]}`: {item["reason"]}')


def _parse_rows(source, keys, reports, file_stats, file_notes, parse_stats, raw_merge_paths):
    reports = {report['source_dir']: report for report in reports}
    paths = {p.relative_to(source).as_posix() for p in source.rglob('*') if p.is_file()}
    members = {key for key in parse_stats if isinstance(key, tuple)}
    paths.update(key for key in parse_stats if isinstance(key, str))
    for rel, member in sorted(members | {(p, '') for p in paths | file_stats.keys()}):
        path = Path(rel)
        source_dir = path.parts[0]
        outcomes = file_stats.get(rel, {})
        details = parse_stats.get((rel, member) if member else rel, {})
        report = reports.get(source_dir, {})
        adapter = SOURCES[source_dir][1] if source_dir in SOURCES else None
        status = details.get('status')
        if status is None:
            if source_dir == 'TFB-Forecasting-Bundle':
                status = 'deferred_excluded'
            elif source_dir not in keys:
                status = 'not_selected'
            elif details.get('parse_error') or outcomes.get('error') or (not details and report.get('status') == 'error'):
                status = 'error'
            elif outcomes.get('skipped_duplicate') and not details:
                status = 'skipped_duplicate'
            elif outcomes.get('skipped_unextracted'):
                status = 'skipped_unextracted'
            elif details or any(outcomes.get(name) for name in ('published_clean', 'published_spatial', 'missing_candidates')):
                status = 'ok'
            else:
                status = 'not_parsed'
        counts = {key: details.get(key, 0) for key in COUNT_FIELDS}
        if status in ('deferred_excluded', 'not_selected', 'not_parsed', 'skipped_unextracted'):
            counts = dict.fromkeys(COUNT_FIELDS, 0)
        note = ([details['notes']] if details.get('notes') else file_notes.get(rel) or
                ([report['notes']] if status == 'error' and report.get('notes') else []))
        record = dict(raw_relpath=rel, source_dir=source_dir, parser=adapter.__name__ if adapter else None,
                      etl_version=VERSION, format=path.suffix.lower().lstrip('.') or None, delimiter=None,
                      decimal=None, skip_rows=None, missing_tokens=[], parsed_rows=None, parsed_values=None)
        record.update(details)
        if path.suffix in ('.zip', '.gz', '.bz2', '.npz', '.rar'):
            record.setdefault('compression', 'zip' if path.suffix == '.npz' else path.suffix[1:])
        if member:
            record['raw_member'] = member
            record['format'] = Path(member).suffix.lower().lstrip('.') or record['format']
        if rel in raw_merge_paths:
            record['raw_merge_relpath'] = rel
        record.update(counts, status=status, notes='; '.join(note),
                      count_unit=details.get('count_unit', report.get('count_unit')),
                      raw_records_read=sum(counts.values()))
        yield record


def build(input_root, output_root, *, workers=4, only=None, extracted_cache=None, raw_merge_dir=None):
    source, root = Path(input_root).resolve(), Path(output_root).resolve()
    cache = Path(extracted_cache).resolve() if extracted_cache is not None else None
    if source == root or root.is_relative_to(source) or source.is_relative_to(root):
        raise ValueError('input and output must be separate directory trees')
    if cache is not None and (cache.is_relative_to(root) or root.is_relative_to(cache)):
        raise ValueError('extracted cache and output must be separate directory trees')
    if not source.is_dir():
        raise ValueError(f'input root is not a directory: {source}')
    if workers < 1:
        raise ValueError('workers must be at least 1')
    keys = list(SOURCES) if only is None else list(dict.fromkeys(only))
    if unknown := set(keys) - SOURCES.keys():
        raise ValueError('unknown sources: ' + ', '.join(sorted(unknown)))
    if (source / 'TFB-Forecasting-Bundle').is_dir() and 'TFB-Forecasting-Bundle' not in keys:
        keys.append('TFB-Forecasting-Bundle')
    records = root / 'publication_records'
    records.mkdir(parents=True, exist_ok=True)
    if raw_merge_dir is not None:
        for name in ('raw_merge.csv', 'raw_merge_summary.csv'):
            path = Path(raw_merge_dir) / name
            if path.is_file() and path.resolve() != (records / name).resolve():
                shutil.copyfile(path, records / name)
    raw_merge_paths = set()
    if raw_merge_dir is not None and (records / 'raw_merge.csv').is_file():
        with (records / 'raw_merge.csv').open(newline='', encoding='utf-8') as stream:
            raw_merge_paths.update(rel for row in csv.DictReader(stream) if (rel := row.get('merged_rel_path')))
    natural = tuple(f'natural_continuous/{folder}' for folder in ('timestamped', 'indexed', 'non_temporal'))
    for name, subfolders in dict(v=(*natural, 'legacy_repro', 'shuffled_control', 'csv_mirror'),
                                tv=('natural_continuous/timestamped', 'jitter_ooo_control'), spatial=('Spatial_Field/fields_2d',
                                'Spatial_Field/volumes_3d', 'Spatial_Field/planes_2d'),
                                missing_suite=('masks', 'real', 'synthetic')).items():
        for subfolder in subfolders:
            (root / ROOTS[name] / subfolder).mkdir(parents=True, exist_ok=True)
    (root / 'text_regression_fixtures').mkdir(exist_ok=True)
    (root / 'downstream_labels').mkdir(exist_ok=True)
    with TemporaryDirectory(prefix='.missing_candidates_', dir=root) as staging:
        jobs = [(source / key, root, key, cache, staging, 'Forecast_TS' in keys) for key in sorted(keys)]
        if workers == 1:
            results = list(map(_process, jobs))
        else:
            with ProcessPoolExecutor(max_workers=workers) as executor:
                results = list(executor.map(_process, jobs))
        groups = {key: [] for key in ROOTS}
        reports, candidates, file_stats, file_notes, parse_stats = [], [], {}, {}, {}
        for entries, pending, report, stats, notes, parsed in results:
            for item in entries:
                groups[item['representation']].append(item)
            reports.append(report)
            candidates.extend(pending)
            file_stats.update(stats)
            file_notes.update(notes)
            parse_stats.update(parsed)
        clean = [e for e in groups['v'] if e['pool'] == 'main']
        groups['v'].extend(precision_control.publish(root, clean))
        groups['v'].extend(_controls(root, clean))
        mirror_candidates = list(_choose([e for e in clean if e['layout'] != '3d_temporal_tensor'
                                          and e['value_bytes'] <= 16_000_000], 20, per_source=2, include_wide=True,
                                         preferred=lambda e: 1_000 <= e['row_count'] <= 20_000))
        csv_results = list(csv_mirror.publish(root, mirror_candidates))
        for item, result in csv_results:
            if result['status'] == 'error':
                for file in item['source_files']:
                    file_stats[file]['error'] += 1
                    file_notes.setdefault(file, []).append(result['reason'])
                next(r for r in reports if r['source_dir'] == item['source_dir'])['status'] = 'error'
        csv_mirror.text_fixtures(root, clean)
        groups['missing_suite'].extend(missing_suite.publish(root, candidates, _missing_parents(clean),
                                                            {e['dataset_id'] for e in groups['tv']}))
        groups['tv'].extend(_jitter_ooo_controls(root, groups['tv']))
        manifests = _write_publications(root, groups)
        query_workloads.generate(root, [*groups['v'], *groups['tv']], seed=SEED)
        parse_rows = list(_parse_rows(source, keys, reports, file_stats, file_notes, parse_stats, raw_merge_paths))
        with (records / 'source_parse_audit.jsonl').open('w', encoding='utf-8') as stream:
            for row in parse_rows:
                stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + '\n')
        _audit(records, reports, file_stats, file_notes, groups, csv_results, candidates, parse_rows)
        catalog.generate(root, raw_root=source)
    return manifests['v'], reports


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input-root', type=Path, required=True)
    parser.add_argument('--output-root', type=Path, required=True)
    parser.add_argument('--extracted-cache', type=Path)
    parser.add_argument('--raw-merge-dir', type=Path)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--sources', '--only', help='comma-separated source directory names')
    args = parser.parse_args(argv)
    try:
        manifest, reports = build(args.input_root, args.output_root, workers=args.workers,
                                  only=[k.strip() for k in args.sources.split(',')] if args.sources else None,
                                  extracted_cache=args.extracted_cache, raw_merge_dir=args.raw_merge_dir)
    except ValueError as exc:
        parser.error(str(exc))
    status = Counter(r['status'] for r in reports)
    print(f'{len(manifest["datasets"])} value-only canonical records; ' +
          ', '.join(f'{v} {k}' for k, v in sorted(status.items())))
    return int(any(row['status'] == 'error' for row in reports))


if __name__ == '__main__':
    raise SystemExit(main())
