#include "splineop.h"
#include <Eigen/QR>
#include <cmath>

extern "C" int sp_estimate_initial_speeds(const double *centers, size_t rows, size_t columns,
                                          const int *windows, size_t count,
                                          double *scratch, size_t capacity,
                                          double *speeds) {
    if (!centers || !windows || !scratch || !speeds || count == 0 || columns == 0)
        return -1;
    using namespace Eigen;
    for (size_t w = 0; w < count; ++w) {
        int n = windows[w];
        if (n < 3 || static_cast<size_t>(n) > rows || static_cast<size_t>(n) > capacity / 4)
            return -1;
        Map<MatrixXd> design(scratch, n, 3);
        Map<VectorXd> rhs(scratch + 3 * n, n);
        for (size_t d = 0; d < columns; ++d) {
            for (int i = 0; i < n; ++i) {
                const double x = i;
                design(i, 0) = x * x;
                design(i, 1) = x;
                design(i, 2) = 1.;
                rhs(i) = centers[i * columns + d];
            }
            Vector3d coefficients;
            RowVector3d temporary;
            internal::householder_qr_inplace_unblocked(design, coefficients, temporary.data());
            Matrix<double, 1, 1> workspace;
            householderSequence(design, coefficients).adjoint().applyThisOnTheLeft(rhs, workspace);
            design.topLeftCorner(3, 3).triangularView<Upper>().solveInPlace(rhs.head(3));
            if (!std::isfinite(rhs(1)))
                return -1;
            speeds[w * columns + d] = rhs(1);
        }
    }
    return 0;
}
