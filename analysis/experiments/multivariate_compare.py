"""Compare joint and separate delivery on the same multi-column inputs."""

from pathlib import Path

from tscb.bench.planner import _load_corad_models
from tscb.runner.execute import NATIVE_MULTICOLUMN

from analysis.instrumentation import select_physical_cores
from ._special_tracks import (NATIVE_BUILD, case_identity, export_track, metric_index,
                              ratio, require_serial_timing, track_parser)
from .run_corpus import _run_cases, build_v_case_matrix

_SELECTIONS = tuple(sorted(NATIVE_MULTICOLUMN, key=int))


def run_multivariate_compare(datasets, output_dir, *, selections=_SELECTIONS, max_rows=2048,
                             repetitions=5, workers: int = 1, cr_only=False, model=None):
    """Report payload and complete-delivery compression ratios and Layer J input features."""
    if not cr_only:
        require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    if set(selections) - set(_SELECTIONS):
        raise ValueError("multivariate comparison requires a native multi-column selection")
    datasets = tuple(datasets)
    models = _load_corad_models(model) if "80" in selections else {}
    cases = []
    for delivery in ("joint", "separate"):
        configs = build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(),
                                      delivery_columns=delivery, repetitions=repetitions)
        for config in configs:
            if "columns" not in config["delivery"]:
                continue
            labels = {}
            if config["selection"] == "80":
                source = config["input"]["source"]
                count = len(source["columns"]) if delivery == "joint" else 1
                match = models.get(count)
                if match is None:
                    first_column = source["columns"][0]
                    if isinstance(first_column, int):
                        first_column = f"value_{first_column + 1}"
                    reason = f"no CORAD model for {count} columns" if model else "requires --model"
                    labels.update(status="skipped", error=reason, dataset_path=source["path"],
                                  column=first_column, delivery_columns=delivery)
                else:
                    config["params"] = {**config["params"], "model": str(match[0])}
            cases.append((config, labels))
    if not cases:
        raise ValueError("multivariate comparison requires a multi-column dataset")
    stem = "multivariate_compare"
    rows = _run_cases(cases, output_dir, stem, workers=workers, build_dir=NATIVE_BUILD, export=False,
                      enrich=(lambda row: {"timing_valid": False}) if cr_only else None,
                      cpu_affinity=select_physical_cores(1) if not cr_only or workers == 1 else None).to_dict("records")
    index = metric_index(rows, "delivery_columns")
    for row in rows:
        key = case_identity(row)
        for kind, metric in (("payload", "compression_ratio_payload"),
                             ("complete", "compression_ratio_complete_delivery")):
            joint, separate = (index.get((*key, mode), {}).get(metric) for mode in ("joint", "separate"))
            row.update({f"cr_{kind}_joint": joint, f"cr_{kind}_separate": separate,
                        f"cr_{kind}_gain": ratio(joint, separate)})
        row.update(cr_joint=row["cr_complete_joint"], cr_separate=row["cr_complete_separate"],
                   cr_gain=row["cr_complete_gain"])
    return export_track(rows, output_dir, stem)


def main(argv=None):
    parser = track_parser(__doc__, _SELECTIONS)
    parser.add_argument("--model", type=Path)
    parser.add_argument("--cr-only", action="store_true")
    return run_multivariate_compare(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
