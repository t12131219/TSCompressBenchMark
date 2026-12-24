# Patched codec comparisons

The suite builds separate `orig` and patched shared libraries from the local
native sources. Original libraries use the sources directly; patched libraries
use copies under `build/sources/` with the unified diffs applied. All build
outputs, including the vendored GMP and MPFR builds, are local to this suite.

| Codec | Change |
| --- | --- |
| `optimal-plr-patched` | Use `long double` for hull geometry and line coefficients. Fit with a small rounding allowance, check the decoded binary64 line against gamma, and store exact singleton segments where needed. The implicit-axis payload layout is unchanged. |
| `neats-patched`, `leats-patched` | Fit, store and evaluate coefficients in `long double`; form and restore residuals with `__int128`. Wide models use scalar decode. The `NTI3` frame stores the original integers if a rounded model exceeds its residual width. |
| `mixpiece-patched`, `simpiece-patched` | Store epsilon and slopes in binary64 and reconstruct quantized intercepts in binary64. Check the fitted lines against epsilon and use quantized constants where a line cannot be retained. Each widened scalar adds four bytes before Zstandard compression. |
| `pmcmr-patched`, `swing-patched` | Use binary64 for values, endpoints and line calculations. Check reconstructed models and store exact singletons where needed. PMC-MR adds four bytes per segment constant; Swing already stores both coefficients in binary64. |
| `camel-safe-reject` | Return `CAMEL_DECIMAL_RANGE` (6) for values the three-decimal representation would alter, including a fractional carry to zero. Accepted values use the original format. This variant only changes validation. |
| `camel-ext` | Store each block's first value as binary64 and use a one-bit selector before each delta to allow raw binary64 escapes for values or deltas the decimal format cannot represent. |

## Build and run

Requires Linux x86-64, GCC/G++ with C++20 support, `make`,
`patch`, Python and NumPy. Run from the repository root:

```sh
python3 analysis/patched_codecs/build_all.py
python3 analysis/patched_codecs/run_paired.py --fixtures-only
python3 analysis/patched_codecs/run_paired.py --dataset-dir datasets/codec-input-fixtures-v2 \
    --datasets float64-1var-clean-05mb.npy --eps 0.01 --format json --output /tmp/paired.json
pytest tests/analysis/test_patched_codecs.py -q
```

The runner builds missing libraries. Re-run `build_all.py` after changing the
sources or patches. Without `--datasets`, the runner reads all `.npy` files
under `--dataset-dir`. Dataset files must contain one numeric column. The suite
uses implicit row indices; timestamped and streaming APIs are outside the
comparison. Integer codecs require integral values that fit in `int64_t`;
NeaTS uses its native positive input domain (`y >= 2^31` at 32 residual bits).
Camel retains the original absolute value limit of `INT32_MAX`. Pair each payload
with the decoder from the same variant.

`input_bytes` counts the values passed to the codec after lossless conversion to
binary64 or `int64_t`. `payload_bytes` counts the complete native payload.
`cr` is input bytes divided by payload bytes; `cr_delta_pct` is the relative
change in this ratio. Timing is the median of five calls by default, including
native allocation and frame construction or loading, excluding file I/O and the
error calculation. Speed ratios above 1 indicate faster patched execution. Time
ratios for rejected operations are omitted. `exact` compares all bits; the
absolute error for integers is computed without converting them to binary64.
For floating-point inputs, `bound_met` uses the exact comparison at a rounding
tie, even if `max_abs_error` displays the same binary64 value as `eps_requested`.
