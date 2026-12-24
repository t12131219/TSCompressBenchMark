"""Export feature tables for a canonical dataset or manifest."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
import csv
from pathlib import Path
import sys
import time

from tscb.inputs.published_dataset import published_datasets, resolve_published

from ._io import csv_row
from .catalog import TABLE_COLUMNS
from .extractor import extract_from_file


def _extract_worker(task):
    dataset, max_sample_rows = task
    ratio = None
    if (max_sample_rows is not None
            and dataset.layout in {"1d_values", "2d_values", "structured_tv"}):
        shape = dataset.entry.get("shape") or []
        length = int(dataset.entry.get("row_count") or (shape[0] if shape else 0) or 0)
        if length > max_sample_rows:
            ratio = max_sample_rows / length
    return extract_from_file(dataset.dataset_path, block_sample_ratio=ratio, published=dataset)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m analysis.features")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dataset", type=Path)
    source.add_argument("--manifest", type=Path)
    parser.add_argument("--view")
    parser.add_argument("--size-tier")
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    parser.add_argument("--out-prefix", type=Path, help="prefix for the CSV filenames")
    parser.add_argument("--workers", type=int, default=1, help="parallel worker processes (default: 1)")
    parser.add_argument("--progress-every", type=int, default=0, help="log progress to stderr every N datasets")
    parser.add_argument("--max-sample-rows", type=int, default=None,
                        help="cap sampled rows via deterministic block sampling for ultra-long time series")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.exit(1, f"{parser.prog}: --workers must be >= 1\n")
    if args.max_sample_rows is not None and args.max_sample_rows < 1024:
        parser.exit(1, f"{parser.prog}: --max-sample-rows must be >= 1024\n")
    try:
        if args.dataset is None:
            datasets = list(published_datasets(args.manifest, view=args.view, size_tier=args.size_tier))
        else:
            dataset = resolve_published(args.dataset)
            if ((args.view is not None and dataset.view != args.view) or
                    (args.size_tier is not None and dataset.entry["size_tier"] != args.size_tier)):
                raise ValueError("the dataset does not match the requested view or size tier")
            datasets = [dataset]
        prefix = args.output_dir / args.out_prefix if args.out_prefix is not None else args.output_dir
        directory = prefix.parent if args.out_prefix is not None else prefix
        directory.mkdir(parents=True, exist_ok=True)
        total = len(datasets)
        tasks = [(ds, args.max_sample_rows) for ds in datasets]
        t0 = time.monotonic()
        with ExitStack() as stack:
            writers = {}
            for table, columns in TABLE_COLUMNS.items():
                name = f"{prefix.name}_{table}" if args.out_prefix is not None else table
                stream = stack.enter_context((directory / f"{name}.csv").open("w", encoding="utf-8", newline=""))
                writer = writers[table] = csv.DictWriter(stream, fieldnames=columns)
                writer.writeheader()
            if args.workers == 1 or total <= 1:
                results = (_extract_worker(task) for task in tasks)
            else:
                pool = stack.enter_context(ProcessPoolExecutor(max_workers=args.workers))
                chunksize = max(1, min(4, total // (args.workers * 8) or 1))
                results = pool.map(_extract_worker, tasks, chunksize=chunksize)
            for idx, tables in enumerate(results, 1):
                writers["univariate"].writerows(map(csv_row, tables["univariate"]))
                for table in ("multivariate", "spatial", "temporal_tensor"):
                    if tables.get(table) is not None:
                        writers[table].writerow(csv_row(tables[table]))
                if args.progress_every > 0 and (idx % args.progress_every == 0 or idx == total):
                    elapsed = time.monotonic() - t0
                    rate = idx / elapsed if elapsed > 0 else 0.0
                    eta = (total - idx) / rate if rate > 0 else 0.0
                    print(f"[features] {idx}/{total} ({idx/total*100:.1f}%) elapsed={elapsed:.1f}s rate={rate:.2f}/s eta={eta:.0f}s",
                          file=sys.stderr, flush=True)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
