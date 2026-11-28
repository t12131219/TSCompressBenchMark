#include "mixsim.h"

#include <math.h>

int ms_prepare_epsilon(const double *values, size_t count, double absolute, double ratio, double *epsilon) {
    if (!count) return -1;
    double lo = values[0], hi = values[0];
    for (size_t i = 0; i < count; ++i) {
        double x = values[i];
        if (!isfinite((float)x)) return -1;
        if (x < lo) lo = x;
        if (x > hi) hi = x;
    }
    double e = absolute > 0 ? absolute : (hi - lo) * ratio;
    if (!isfinite((float)e) || (float)e <= 0) return -1;
    for (size_t i = 0; i < count; ++i)
        if (fabs(values[i] / e) > 2147483000.0) return -1;
    *epsilon = e;
    return 0;
}

int ms_restore_axis(int64_t *out, size_t n, int64_t origin, uint64_t step) {
    if (!n || !step || (__int128)origin + (__int128)(n - 1) * step > INT64_MAX) return -1;
    for (size_t i = 0; i < n; ++i) out[i] = (int64_t)((__int128)origin + (__int128)i * step);
    return 0;
}
