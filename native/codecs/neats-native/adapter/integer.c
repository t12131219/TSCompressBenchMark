#include <stddef.h>
#include <stdint.h>

int nts_shift_integers(const int64_t *values, size_t count, unsigned bpc,
                       int64_t *shifted, uint64_t *offset) {
    if (!count || bpc < 2 || bpc > 32) return 1;
    int64_t minimum = 0, maximum = values[0];
    for (size_t i = 0; i < count; ++i) {
        if (values[i] < minimum) minimum = values[i];
        if (values[i] > maximum) maximum = values[i];
    }
    __int128 shift = ((__int128)1 << (bpc - 1)) - minimum;
    if ((__int128)maximum + shift > INT64_MAX) return 1;
    *offset = (uint64_t)shift;
    if (shifted) {
        for (size_t i = 0; i < count; ++i)
            shifted[i] = (int64_t)((__int128)values[i] + shift);
    }
    return 0;
}

int nts_unshift_integers(int64_t *values, size_t count, uint64_t offset) {
    for (size_t i = 0; i < count; ++i) {
        __int128 value = (__int128)values[i] - offset;
        if (value < INT64_MIN) return 1;
        values[i] = (int64_t)value;
    }
    return 0;
}
