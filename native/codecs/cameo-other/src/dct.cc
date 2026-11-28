#include "cameo_other.h"
#include "dct.h"
#include "pocketfft_hdronly.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <new>
#include <vector>

namespace {
constexpr size_t header = 32;
constexpr uint8_t binary64_mode = 3, binary32_mode = 4;
static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__ && sizeof(float) == 4 && sizeof(double) == 8);

template<class T> int transform(const T *input, size_t rows, bool inverse, T *output) {
    try {
        const pocketfft::shape_t shape{rows}, axes{0};
        const pocketfft::stride_t stride{sizeof(T)};
        const T scale = 1.L / std::sqrt(2.L * rows);
        pocketfft::dct(shape, stride, stride, axes, inverse ? 3 : 2, input, output, scale, true);
        return 0;
    } catch (const std::bad_alloc&) {
        return -3;
    }
}

template<class T> size_t bound(size_t rows) {
    return rows && rows <= UINT32_MAX && rows <= (SIZE_MAX - header) / sizeof(T)
        ? header + rows * sizeof(T) : 0;
}

template<class T> bool finite(const T* input, size_t rows) {
    return std::all_of(input, input + rows, [](T v){ return std::isfinite(v); });
}

bool valid_fraction(double fraction) { return fraction >= 0 && fraction <= 1; }

template<class T> int forward(const T *x, size_t rows, double fraction, T *coeff, size_t *stored) {
    if (!x || !coeff || !stored || !bound<T>(rows) || !valid_fraction(fraction) || !finite(x, rows)) return -1;
    // A zero drop count means an empty retained prefix in the Source slicing rule.
    const size_t drop = size_t(rows * fraction);
    const size_t kept = drop ? rows - drop : 0;
    int rc = transform(x, rows, false, coeff);
    if (rc) return rc;
    if (!finite(coeff, kept)) return -1;
    *stored = kept;
    return 0;
}

template<class T> size_t frame_header(uint8_t *out, size_t rows, size_t kept, double fraction, uint8_t mode) {
    const uint32_t n = rows, m = kept;
    std::memset(out, 0, header);
    std::memcpy(out, "COF1", 4);
    out[4] = CO_DCT;
    out[5] = mode;
    std::memcpy(out + 8, &n, sizeof(n));
    std::memcpy(out + 12, &m, sizeof(m));
    std::memcpy(out + 16, &fraction, sizeof(fraction));
    return header + kept * sizeof(T);
}

template<class T> int encode(const T *x, size_t rows, double fraction, uint8_t mode,
                             uint8_t *out, size_t cap, size_t *written) {
    if (written) *written = 0;
    const size_t capacity = bound<T>(rows);
    if (!x || !out || !written || !capacity || !valid_fraction(fraction)) return -1;
    if (cap < capacity) return -2;
    try {
        T local[512];
        std::vector<T> buffer;
        if (rows > 512) buffer.resize(rows);
        T *coeff = buffer.empty() ? local : buffer.data();
        size_t kept;
        const int rc = forward(x, rows, fraction, coeff, &kept);
        if (rc) return rc;
        *written = frame_header<T>(out, rows, kept, fraction, mode);
        std::memcpy(out + header, coeff, kept * sizeof(T));
        return 0;
    } catch (const std::bad_alloc&) {
        return -3;
    }
}

template<class T> int prepare_inverse(const uint8_t *coeff, size_t stored, size_t rows, T *out) {
    std::memcpy(out, coeff, stored * sizeof(T));
    if (!finite(out, stored)) return -1;
    std::fill(out + stored, out + rows, T(0));
    return 0;
}

template<class T> int inverse(T *coeff, size_t rows) {
    if (!coeff || !bound<T>(rows)) return -1;
    int rc = transform(coeff, rows, true, coeff);
    return rc ? rc : finite(coeff, rows) ? 0 : -1;
}

template<class T> int unpack(const uint8_t *data, size_t size, uint8_t mode, T *out, size_t cap, size_t *count) {
    if (count) *count = 0;
    if (!data || !out || !count || size < header || std::memcmp(data, "COF1", 4)
        || data[4] != CO_DCT || (data[5] != mode && !(mode == binary64_mode && data[5] == 0))
        || data[6] || data[7]) return -1;
    uint32_t n, stored;
    uint64_t reserved;
    double fraction;
    std::memcpy(&n, data + 8, sizeof(n));
    std::memcpy(&stored, data + 12, sizeof(stored));
    std::memcpy(&fraction, data + 16, sizeof(fraction));
    std::memcpy(&reserved, data + 24, sizeof(reserved));
    if (!bound<T>(n) || stored > n || !valid_fraction(fraction) || reserved
        || size != header + sizeof(T) * stored || (data[5] == 0 && stored != n)) return -1;
    if (cap < n) return -2;
    if (data[5] == 0) {
        std::memcpy(out, data + header, n * sizeof(T));
    } else {
        int rc = prepare_inverse(data + header, stored, n, out);
        if (rc) return rc;
    }
    *count = n;
    return 0;
}
}

extern "C" int co_dct_transform(const double *input, size_t rows, int inverse, double *output) {
    return transform(input, rows, inverse, output);
}
extern "C" size_t co_dct_bound(size_t rows) { return bound<double>(rows); }
extern "C" size_t co_dct_bound_f32(size_t rows) { return bound<float>(rows); }
extern "C" int co_dct_encode_f64(const double *x, size_t rows, double fraction,
                                   uint8_t *out, size_t cap, size_t *written) {
    return encode(x, rows, fraction, binary64_mode, out, cap, written);
}
extern "C" int co_dct_encode_f32(const float *x, size_t rows, double fraction,
                                   uint8_t *out, size_t cap, size_t *written) {
    return encode(x, rows, fraction, binary32_mode, out, cap, written);
}
extern "C" int co_dct_restore_f64(const uint8_t *coeff, size_t stored, size_t rows, double *out) {
    int rc = prepare_inverse(coeff, stored, rows, out);
    return rc ? rc : inverse(out, rows);
}
extern "C" int co_dct_decode_f32(const uint8_t *data, size_t size, float *out, size_t cap, size_t *count) {
    int rc = unpack(data, size, binary32_mode, out, cap, count);
    if (!rc) rc = inverse(out, *count);
    if (rc && count) *count = 0;
    return rc;
}

extern "C" int co_dct_forward_f32(const float *x, size_t n, double fraction, float *coeff, size_t *kept) {
    return forward(x, n, fraction, coeff, kept);
}
extern "C" int co_dct_forward_f64(const double *x, size_t n, double fraction, double *coeff, size_t *kept) {
    return forward(x, n, fraction, coeff, kept);
}
extern "C" size_t co_dct_frame_header(uint8_t *out, size_t rows, size_t kept, double fraction, int binary32) {
    return binary32 ? frame_header<float>(out, rows, kept, fraction, binary32_mode)
                    : frame_header<double>(out, rows, kept, fraction, binary64_mode);
}
extern "C" int co_dct_unpack_f32(const uint8_t *data, size_t size, float *out, size_t cap, size_t *count) {
    return unpack(data, size, binary32_mode, out, cap, count);
}
extern "C" int co_dct_unpack_f64(const uint8_t *data, size_t size, double *out, size_t cap, size_t *count) {
    return unpack(data, size, binary64_mode, out, cap, count);
}
extern "C" int co_dct_inverse_f32(float *coeff, size_t rows) { return inverse(coeff, rows); }
extern "C" int co_dct_inverse_f64(double *coeff, size_t rows) { return inverse(coeff, rows); }
