"""Merge read-only raw dataset versions and report each file's origin."""

import argparse
from collections import Counter, defaultdict
import csv
import errno
import os
from pathlib import Path
import shutil
from tempfile import NamedTemporaryFile


_CHUNK_SIZE = 1 << 20
_STATUSES = ('unique', 'identical_inode', 'identical_content', 'conflict')


def _same_bytes(left, right):
    with left.open('rb') as a, right.open('rb') as b:
        while chunk := a.read(_CHUNK_SIZE):
            if chunk != b.read(_CHUNK_SIZE):
                return False
        return not b.read(1)


def _compare(files):
    if len(files) == 1:
        return 'unique', 'present in one version'
    first, *others = files.values()
    reference = first.stat()
    seen = {(reference.st_dev, reference.st_ino)}
    for path in others:
        info = path.stat()
        inode = (info.st_dev, info.st_ino)
        if inode in seen:
            continue
        if info.st_size != reference.st_size or not _same_bytes(first, path):
            return 'conflict', 'versions differ in content'
        seen.add(inode)
    if len(seen) == 1:
        return 'identical_inode', 'same device and inode'
    return 'identical_content', 'same file bytes'


def _resolution_keys(path):
    yield path.as_posix()
    if path.suffix.lower() in ('.hea', '.dat'):
        yield path.with_suffix('').as_posix()
    yield from (parent.as_posix() for parent in path.parents if parent != Path('.'))


def _write_csv(path, fieldnames, rows):
    # Replace the report without writing through an existing hard link.
    with NamedTemporaryFile(mode='w', encoding='utf-8', newline='', dir=path.parent,
                            delete=False) as file:
        temp = Path(file.name)
        try:
            writer = csv.DictWriter(file, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
            file.close()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def merge_raw_versions(sources, merged_root, report_dir, *, resolutions=None, dry_run=False):
    """Merge ordered (version, root) pairs into a new or empty directory.

    A resolution maps a relative file path, directory prefix, or WFDB record
    stem (relative path without .hea/.dat) to a version name. All matching
    resolutions must agree, and the chosen version must contain each matched
    file. Reports are written before unresolved selections raise ValueError,
    including in dry runs. Treat the merged files as read-only.
    """
    sources = [(name, Path(root).resolve()) for name, root in sources]
    names = [name for name, _ in sources]
    if not names or not all(names) or len(set(names)) != len(names):
        raise ValueError('provide at least one source with a distinct version name')
    merged_root, report_dir = Path(merged_root).resolve(), Path(report_dir).resolve()
    if report_dir.is_relative_to(merged_root):
        raise ValueError('report_dir must be outside merged_root')
    resolutions = {Path(key).as_posix(): version for key, version in (resolutions or {}).items()}
    files = defaultdict(dict)
    for name, root in sources:
        if not root.is_dir():
            raise ValueError(f'source directory does not exist: {root}')
        if (merged_root.is_relative_to(root) or root.is_relative_to(merged_root)
                or report_dir.is_relative_to(root)):
            raise ValueError('source directories must be separate from merge and report outputs')
        for folder, _, filenames in os.walk(root):
            for filename in filenames:
                path = Path(folder) / filename
                if path.is_file():
                    files[path.relative_to(root)][name] = path.resolve() if path.is_symlink() else path

    presence_fields = [f'present_{name}' for name in names]
    rows, selections, unresolved = [], {}, []
    grouped = defaultdict(Counter)
    for path, versions in sorted(files.items()):
        rel_path = path.as_posix()
        status, reason = _compare(versions)
        requested = {resolutions[key] for key in _resolution_keys(path) if key in resolutions}
        chosen = ''
        if len(requested) > 1:
            reason = 'matching resolutions disagree'
        elif requested:
            version = requested.pop()
            if version in versions:
                chosen, reason = version, f'{reason}; explicit resolution'
            else:
                reason = f'resolved version {version!r} does not contain this file'
        elif status != 'conflict':
            chosen = next(iter(versions))
        group = grouped[path.parts[0] if len(path.parts) > 1 else '.']
        group[status] += 1
        if chosen:
            selections[path] = versions[chosen]
        else:
            unresolved.append(rel_path)
            group['unresolved'] += 1
        rows.append(dict(rel_path=rel_path, **dict(zip(presence_fields, (int(name in versions) for name in names))),
                         status=status, chosen_version=chosen, merged_rel_path=rel_path if chosen else '', reason=reason))

    report_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(report_dir / 'raw_merge.csv',
               ['rel_path', *presence_fields, 'status', 'chosen_version', 'merged_rel_path', 'reason'], rows)
    _write_csv(report_dir / 'raw_merge_summary.csv', ['top_level', 'total', *_STATUSES, 'unresolved'],
               (dict(top_level=top, total=sum(counts[s] for s in _STATUSES),
                     **{s: counts[s] for s in (*_STATUSES, 'unresolved')})
                for top, counts in sorted(grouped.items())))
    if unresolved:
        raise ValueError(f'{len(unresolved)} unresolved raw merge selections; see {report_dir / "raw_merge.csv"}')
    for path in selections:
        if any(parent in selections for parent in path.parents):
            raise ValueError(f'raw merge file/directory collision at {path}')
    if not dry_run:
        if merged_root.exists() and (not merged_root.is_dir() or any(merged_root.iterdir())):
            raise ValueError('merged_root must be new or empty')
        merged_root.mkdir(parents=True, exist_ok=True)
        for rel_path, source in selections.items():
            destination = merged_root / rel_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(source, destination, follow_symlinks=False)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                shutil.copy2(source, destination)
    return rows


def _assignment(text):
    key, sep, value = text.partition('=')
    if not (key and sep and value):
        raise argparse.ArgumentTypeError('expected KEY=VALUE')
    return key, value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=_assignment, action='append', required=True, metavar='NAME=PATH')
    parser.add_argument('--merged-root', required=True)
    parser.add_argument('--report-dir', required=True)
    parser.add_argument('--resolution', type=_assignment, action='append', metavar='REL_PATH=NAME')
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        merge_raw_versions(args.source, args.merged_root, args.report_dir,
                           resolutions=dict(args.resolution or ()), dry_run=args.dry_run)
    except (ValueError, OSError) as exc:
        parser.exit(1, f'{parser.prog}: {exc}\n')


if __name__ == '__main__':
    main()
