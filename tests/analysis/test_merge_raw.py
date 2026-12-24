import csv
import errno
import os
import stat
import subprocess
import sys

import pytest

from analysis.etl.merge_raw import merge_raw_versions


def _write(root, relative, content):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _report(path, key):
    with path.open(newline='', encoding='utf-8') as file:
        return {row[key]: row for row in csv.DictReader(file)}


def _snapshot(path):
    info = path.stat()
    return path.read_bytes(), info.st_mtime_ns, stat.S_IMODE(info.st_mode)


def test_merge_union_and_reports_preserve_originals(tmp_path):
    old, new, merged, reports = (tmp_path / name for name in ('old', 'new', 'merged', 'reports'))
    a = _write(old, 'ECG/old.dat', b'old only')
    b = _write(new, 'ECG/new.dat', b'new only')
    shared = _write(old, 'ECG/shared.dat', b'same inode')
    new_shared = new / 'ECG/shared.dat'
    os.link(shared, new_shared)
    large = b'a' * (1 << 20) + b'tail'
    same = _write(old, 'weather/daily.csv', large)
    new_same = _write(new, 'weather/daily.csv', large)
    assert not same.samefile(new_same)
    a.chmod(0o640)
    os.utime(a, (1600000000, 1600000000))
    originals = {path: _snapshot(path) for path in (a, b, shared, new_shared, same, new_same)}
    sources = [('old', old), ('new', new)]

    merge_raw_versions(sources, merged, reports, dry_run=True)
    assert not merged.exists()
    merge_raw_versions(sources, merged, reports)

    rows = _report(reports / 'raw_merge.csv', 'rel_path')
    assert {path: row['status'] for path, row in rows.items()} == {
        'ECG/old.dat': 'unique', 'ECG/new.dat': 'unique', 'ECG/shared.dat': 'identical_inode',
        'weather/daily.csv': 'identical_content'}
    assert (rows['ECG/old.dat']['present_old'], rows['ECG/old.dat']['present_new']) == ('1', '0')
    assert rows['weather/daily.csv']['chosen_version'] == 'old'
    for relative, source in [('ECG/old.dat', a), ('ECG/new.dat', b), ('ECG/shared.dat', shared),
                             ('weather/daily.csv', same)]:
        assert rows[relative]['merged_rel_path'] == relative
        assert rows[relative]['reason']
        assert (merged / relative).samefile(source)
        assert _snapshot(merged / relative) == originals[source]
    assert {path: _snapshot(path) for path in originals} == originals
    with pytest.raises(ValueError, match='merged_root must be new or empty'):
        merge_raw_versions(sources, merged, reports)
    assert {path: _snapshot(path) for path in originals} == originals
    summary = _report(reports / 'raw_merge_summary.csv', 'top_level')
    assert summary['ECG'] == dict(top_level='ECG', total='3', unique='2', identical_inode='1',
                                  identical_content='0', conflict='0', unresolved='0')
    assert summary['weather']['identical_content'] == '1'


def test_conflicts_require_explicit_file_resolution(tmp_path):
    old, new, merged, reports = (tmp_path / name for name in ('old', 'new', 'merged', 'reports'))
    _write(old, 'a/unique', b'unique')
    prefix = b'x' * (1 << 20)
    a = _write(old, 'b/data', prefix + b'a')
    b = _write(new, 'b/data', prefix + b'b')
    _write(old, 'b/unequal', b'short')
    _write(new, 'b/unequal', b'longer')
    originals = {path: _snapshot(path) for path in (a, b)}
    sources = [('old', old), ('new', new)]
    with pytest.raises(ValueError, match='2 unresolved raw merge selections'):
        merge_raw_versions(sources, merged, reports)
    assert not merged.exists()
    rows = _report(reports / 'raw_merge.csv', 'rel_path')
    assert rows['b/data']['status'] == rows['b/unequal']['status'] == 'conflict'
    assert rows['b/data']['chosen_version'] == rows['b/data']['merged_rel_path'] == ''
    assert _report(reports / 'raw_merge_summary.csv', 'top_level')['b']['unresolved'] == '2'
    merge_raw_versions(sources, merged, reports, resolutions={'b/data': 'new', 'b/unequal': 'old'})
    assert (merged / 'b/data').samefile(b)
    assert (merged / 'b/unequal').read_bytes() == b'short'
    assert {path: _snapshot(path) for path in originals} == originals


def test_wfdb_resolution_selects_both_members_from_one_version(tmp_path):
    old, new, merged, reports = (tmp_path / name for name in ('old', 'new', 'merged', 'reports'))
    _write(old, 'ECG/201.hea', b'old header')
    _write(old, 'ECG/201.dat', b'same samples')
    header = _write(new, 'ECG/201.hea', b'new header')
    samples = _write(new, 'ECG/201.dat', b'same samples')
    _write(old, 'ECG/202.hea', b'unrelated record')
    sources = [('old', old), ('new', new)]
    with pytest.raises(ValueError, match='1 unresolved raw merge selections'):
        merge_raw_versions(sources, merged, reports, resolutions={'ECG/201': 'new', 'ECG/201.dat': 'old'})
    assert not merged.exists()
    merge_raw_versions(sources, merged, reports, resolutions={'ECG/201': 'new'})
    assert (merged / 'ECG/201.hea').samefile(header)
    assert (merged / 'ECG/201.dat').samefile(samples)
    rows = _report(reports / 'raw_merge.csv', 'rel_path')
    assert rows['ECG/201.hea']['chosen_version'] == rows['ECG/201.dat']['chosen_version'] == 'new'
    assert rows['ECG/202.hea']['chosen_version'] == 'old'
    samples.unlink()
    with pytest.raises(ValueError, match='1 unresolved raw merge selections'):
        merge_raw_versions(sources, tmp_path / 'second', reports, resolutions={'ECG/201': 'new'})
    assert not (tmp_path / 'second').exists()


def test_merge_copies_across_filesystems(tmp_path, monkeypatch):
    old, merged, reports = (tmp_path / name for name in ('old', 'merged', 'reports'))
    source = _write(old, 'data', b'copy')
    source.chmod(0o640)
    os.utime(source, (1600000000, 1600000000))
    before = _snapshot(source)

    def cross_device(*args, **kwargs):
        raise OSError(errno.EXDEV, 'Invalid cross-device link')

    monkeypatch.setattr(os, 'link', cross_device)
    merge_raw_versions([('old', old)], merged, reports)
    destination = merged / 'data'
    assert not destination.samefile(source)
    assert _snapshot(destination) == _snapshot(source) == before


def test_merge_cli_accepts_ordered_sources_and_resolutions(tmp_path):
    old, new, merged, reports = (tmp_path / name for name in ('old', 'new', 'merged', 'reports'))
    _write(old, 'record', b'old')
    source = _write(new, 'record', b'new')
    cmd = [sys.executable, '-m', 'analysis.etl.merge_raw', '--source', f'old={old}', '--source', f'new={new}',
           '--merged-root', str(merged), '--report-dir', str(reports), '--resolution', 'record=new']
    subprocess.run([*cmd, '--dry-run'], check=True)
    assert not merged.exists()
    assert _report(reports / 'raw_merge.csv', 'rel_path')['record']['chosen_version'] == 'new'
    subprocess.run(cmd, check=True)
    assert (merged / 'record').samefile(source)
