#include "internal.h"

static int compare_double(const void *a, const void *b) {
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

int af_fill(const double *x, size_t n, unsigned method, int qabba,
            double *out, double *scratch, size_t *observed) {
    int reduce = method == 1 || method == 2;
    int masked_mean = qabba && method == 1;
    if (!x || !out || !observed || !n || n > AF_MAX || method > 4 || (reduce && !scratch)) return -1;
    size_t count = 0;
    for (size_t j = 0; j < n; ++j) {
        if (isinf(x[j])) return -1;
        if (!isnan(x[j])) {
            if (reduce) scratch[masked_mean ? j : count] = x[j];
            ++count;
        } else if (masked_mean) {
            scratch[j] = 0.0;
        }
    }
    double value = 0.0;
    if (count < n && reduce) {
        if (!count) return -1;
        if (method == 1) value = af_sum(scratch, masked_mean ? n : count) / count;
        else {
            qsort(scratch, count, sizeof(*scratch), compare_double);
            value = count % 2 ? scratch[count / 2] :
                (scratch[count / 2 - 1] + scratch[count / 2]) / 2.0;
        }
        if (value == 0.0) value = 0.0;
    }
    for (size_t i = 0; i < n; ++i) {
        size_t j = method == 4 ? n - i - 1 : i;
        if (isnan(x[j])) out[j] = value;
        else {
            out[j] = x[j];
            if (method == 3 || method == 4) value = x[j];
        }
    }
    *observed = count;
    return 0;
}
