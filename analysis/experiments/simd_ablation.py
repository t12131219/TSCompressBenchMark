"""Compare scalar and SIMD decoding on one physical core."""

from analysis.instrumentation import select_physical_cores
from ._special_tracks import (NATIVE_BUILD, case_identity, export_track, metric_index, ratio,
                              require_serial_timing, track_parser)
from .run_corpus import _backend_for, _run_cases, build_v_case_matrix

_SIMD_BACKENDS = {"9": "falp-avx2", "10": "falp-avx2", "14": "simd", "15": "simd"}


def run_simd_ablation(datasets, output_dir, *, selections=tuple(_SIMD_BACKENDS), max_rows=2048,
                      repetitions=5, workers: int = 1):
    """Run both decode policies and report SIMD throughput relative to scalar."""
    require_serial_timing(workers, repetitions)
    selections = tuple(map(str, selections))
    if set(selections) - _SIMD_BACKENDS.keys():
        raise ValueError("SIMD ablation supports selections 9, 10, 14 and 15")
    cases = []
    for config in build_v_case_matrix(selections, datasets, max_rows=max_rows, error_bounds=(),
                                      repetitions=repetitions):
        selection = config["selection"]
        for variant, backend in (("scalar", _backend_for(selection, "scalar")),
                                 ("simd", _SIMD_BACKENDS[selection])):
            execution = {**config["execution"], "backend": backend}
            cases.append(({**config, "execution": execution}, {"variant": variant, "requested_backend": backend}))
    stem = "simd_ablation"
    rows = _run_cases(cases, output_dir, stem, workers=workers, cpu_affinity=select_physical_cores(1),
                      build_dir=NATIVE_BUILD, export=False).to_dict("records")
    index = metric_index(rows, "variant")
    for row in rows:
        key = case_identity(row)
        scalar, simd = index.get((*key, "scalar"), {}), index.get((*key, "simd"), {})
        scalar_cr, simd_cr = (result.get("compression_ratio_payload") for result in (scalar, simd))
        row.update(decode_speedup=ratio(simd.get("decode_bytes_per_second"), scalar.get("decode_bytes_per_second")),
                   cr_delta=simd_cr - scalar_cr if scalar_cr is not None and simd_cr is not None else None)
    return export_track(rows, output_dir, stem)


def main(argv=None):
    args = track_parser(__doc__, tuple(_SIMD_BACKENDS)).parse_args(argv)
    return run_simd_ablation(**vars(args))


if __name__ == "__main__":
    main()
