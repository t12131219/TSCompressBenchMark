"""Compare joint and separate delivery on the same multi-column inputs."""

from tscb.runner.execute import NATIVE_MULTICOLUMN

from analysis.instrumentation import select_physical_cores
from ._special_tracks import (NATIVE_BUILD, case_identity, export_track, metric_index,
                              ratio, require_serial_timing, track_parser)
from .run_corpus import _run_cases, build_v_case_matrix

_SELECTIONS = tuple(sorted(NATIVE_MULTICOLUMN, key=int))


def run_multivariate_compare(datasets, output_dir, *, selections=_SELECTIONS, max_rows=2048,
                             repetitions=5, workers: int = 1, cr_only=False):
    """Report complete-delivery compression ratios and Layer J input features."""
    if not cr_only:
        require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    if set(selections) - set(_SELECTIONS):
        raise ValueError("multivariate comparison requires a native multi-column selection")
    datasets = tuple(datasets)
    cases = []
    for delivery in ("joint", "separate"):
        configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(),
                                      delivery_columns=delivery, repetitions=repetitions)
        cases.extend((config, {}) for config in configs if "columns" in config["delivery"])
    if not cases:
        raise ValueError("multivariate comparison requires a multi-column dataset")
    stem = "multivariate_compare"
    rows = _run_cases(cases, output_dir, stem, workers=workers, build_dir=NATIVE_BUILD, export=False,
                      enrich=(lambda row: {"timing_valid": False}) if cr_only else None,
                      cpu_affinity=select_physical_cores(1) if not cr_only or workers == 1 else None).to_dict("records")
    index = metric_index(rows, "delivery_columns")
    for row in rows:
        key = case_identity(row)
        joint, separate = (index.get((*key, mode), {}).get("compression_ratio_complete_delivery")
                           for mode in ("joint", "separate"))
        row.update(cr_joint=joint, cr_separate=separate, cr_gain=ratio(joint, separate))
    return export_track(rows, output_dir, stem)


def main(argv=None):
    parser = track_parser(__doc__, _SELECTIONS)
    parser.add_argument("--cr-only", action="store_true")
    return run_multivariate_compare(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
