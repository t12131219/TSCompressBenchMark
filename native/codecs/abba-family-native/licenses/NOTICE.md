# Source provenance and licenses

| Algorithm | Repository | Commit | Upstream license |
|---|---|---|---|
| ABBA | https://github.com/nla-group/ABBA | 614d56841cd2f1c2925cea4d2c2648a7b2ac791d | MIT |
| fABBA | https://github.com/nla-group/fABBA | d8727ecffd6232308898d7bcb2415187ab456c57 | BSD-3-Clause |
| QABBA | https://github.com/inEXASCALE/qabba | abfd22739b8a2d625f1538a7de9abe3a55f04471 | MIT |

The algorithm licenses are in `upstream/`. The native partitioning implementation
uses prefix sums and monotone dynamic programming.

The indexed ordering and summation in `src/common.c` and the sampling and
partitioning in `src/qabba_kmeans.c` follow NumPy 1.24.3 (BSD-3-Clause,
`NUMPY-LICENSE.txt`). The QABBA KMeans++ initialization and Lloyd iterations
follow scikit-learn 1.3.0 (BSD-3-Clause, `SCIKIT-LEARN-LICENSE.txt`).

ABBA’s k-means++ initialization and Elkan iterations follow scikit-learn
0.21.3 (BSD-3-Clause, `SCIKIT-LEARN-0.21.3-LICENSE.txt`).

QABBA's zlib and gzip symbol modes use zlib 1.2.13. Its license is in
`vendor/zlib/LICENSE`.
