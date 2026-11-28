# SplineOP

The C11 fit implements the penalized, pruned, iterated, and constrained
recurrences from SplineOP commit `197b5fbe98277722761244173d9ba0b1c0d51f8a`.
The MIT copyright and license are in `upstream/LICENSE.md`.

The C++ preparation uses seeded candidate states in the original input units
and performs Householder QR for each selected initial-speed window and each
value column. The Eigen 3.4.0 headers used by QR are built with
`EIGEN_MPL2_ONLY`; their notices are in `third_party/eigen/`.

BaseBench stores the fitted coefficients and shared breakpoints as `SPO1`
for one column or `SPO2` for multiple columns. A one-row or two-row input is
represented by a constant or line, respectively.
