# Attribution / changes

Upstream: Daniel Lemire, PiecewiseLinearTimeSeriesApproximation,
https://github.com/lemire/PiecewiseLinearTimeSeriesApproximation
commit 238bfd47f63d7e74937f469a13953f730cdb58bd.
Original multidegree header: January 2006, Daniel Lemire. CLI identifies
(c) 2006 Daniel Lemire; accompanying documentation December 3rd 2007.
Paper: A Better Alternative to Piecewise Linear Time Series Segmentation,
SIAM Data Mining 2007, https://arxiv.org/abs/cs/0605103 .

Upstream root LICENSE is Apache License 2.0 and is preserved verbatim.
No upstream NOTICE file exists in this frozen tree. All original files,
including the historical non-runtime Mac dSYM artifact, are archived in
upstream/ and enumerated in source-manifest.json; none of the dSYM is run.

Modified / new work (2026-11-03): C11 algorithm translation, safe public
C/C++ APIs, common model serialization/reconstruction, bounded decoding,
C++ native port with memoized SSE, one no-linear-candidate iterator fix,
CMake build, independent tests, benchmarks, report and release tools.
These changes are distributed under the same Apache-2.0 license. Generated
modified headers prominently identify modifications; generation and complete
diffs are in tools/prepare_port.py and patches/. The strict upstream snapshot
is never patched in place.

Runtime dependencies: system libc/libm, plus libstdc++ for C++ and upstream
comparison libraries. Development/evidence-only tools: CMake, compilers,
Python 3, NumPy. No bundled third-party numerical solver or codec is linked.
