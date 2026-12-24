"""Common arguments and comparisons for controlled experiments."""

import argparse
from pathlib import Path

import pandas as pd

from analysis import pipeline


NATIVE_BUILD = pipeline.ROOT / "build"


def track_parser(description, selections=None):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--datasets", type=Path, nargs="+", required=True)
    parser.add_argument("--selections", nargs="+", required=selections is None, default=selections)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-rows", type=int, default=2048)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--repetitions", type=int, default=5)
    return parser


def require_serial_timing(workers, repetitions):
    if workers != 1:
        raise ValueError("controlled timing requires --workers 1")
    if repetitions < 5:
        raise ValueError("controlled timing requires at least five repetitions")


def case_identity(row):
    return row["dataset_path"], row["selection"], row["column"]


def metric_index(rows, setting):
    return {(*case_identity(row), row[setting]): row for row in rows if row["status"] == "passed"}


def ratio(numerator, denominator):
    return numerator / denominator if numerator is not None and denominator else None


def export_track(rows, output_dir, stem):
    pipeline.export_wide_table(rows, Path(output_dir) / f"{stem}.csv")
    return pd.DataFrame(rows)
