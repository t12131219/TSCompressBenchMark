"""Sweep one synthetic feature at a time across representative codecs."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from analysis.synthetic import generate_ablation_series
from .run_corpus import _run_cases, build_v_case_matrix


DEFAULT_SWEEPS = {
    "acf1": (0, 0.5, 0.9),
    "smoothness_mnd": (0, 0.1, 1),
    "variance": (0.1, 1, 10),
    "decimal_precision_beta": (0, 2, 6),
    "sparsity": (0, 0.5, 0.9),
    "exponent_jump": (0, 0.1, 0.5),
}
DEFAULT_SELECTIONS = ("1", "9", "35", "43", "49", "53", "63")


def run_ablation(output_dir: Path, *, sweeps=None, selections=DEFAULT_SELECTIONS, length=2048,
                 seed=42, scale=1.0, error_bounds=(), workers: int = 1) -> pd.DataFrame:
    """Generate one CSV per feature setting and export its codec observations."""
    sweeps = DEFAULT_SWEEPS if sweeps is None else sweeps
    selections, error_bounds = tuple(selections), tuple(error_bounds)
    with TemporaryDirectory(prefix="tsbench-ablation-") as temporary:
        cases = []
        for feature, values in sweeps.items():
            for value in values:
                series = generate_ablation_series(feature, float(value), length=length, seed=seed, scale=scale)
                name = f"{feature}-{float(value):g}"
                path = Path(temporary) / f"{len(cases)}.csv"
                np.savetxt(path, series, delimiter=",", header="value", comments="")
                labels = {"dataset_id": name, "ablation_feature": feature, "ablation_value": float(value),
                          "ablation_seed": seed, "ablation_scale": scale}
                for case in build_v_case_matrix(selections, [path], max_rows=length, error_bounds=error_bounds):
                    cases.append((case, labels))
        return _run_cases(cases, output_dir, "ablation_wide", workers=workers)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", choices=DEFAULT_SWEEPS, nargs="+", default=list(DEFAULT_SWEEPS))
    parser.add_argument("--selections", nargs="+", default=DEFAULT_SELECTIONS)
    parser.add_argument("--length", type=int, default=2048)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args(argv)
    run_ablation(args.output_dir, sweeps={feature: DEFAULT_SWEEPS[feature] for feature in args.features},
                 selections=args.selections, length=args.length, seed=args.seed, scale=args.scale, workers=args.workers)


if __name__ == "__main__":
    main()
