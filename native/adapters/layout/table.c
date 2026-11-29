#include <stddef.h>
#include <stdint.h>
#include <string.h>

void bb_transpose(const void *source, void *target, size_t rows,
                  size_t columns, size_t width) {
    const unsigned char *input = source;
    unsigned char *output = target;
    for (size_t row = 0; row < rows; ++row) {
        for (size_t col = 0; col < columns; ++col) {
            memcpy(output + (col * rows + row) * width,
                   input + (row * columns + col) * width, width);
        }
    }
}

void bb_piecewise_coordinates(const int64_t *timestamps, size_t rows, double *x, int64_t origin) {
    for (size_t i = 0; i < rows; ++i) {
        x[i] = timestamps ? (double)(timestamps[i] / 1000 - origin) : (double)(i + 1) / (double)rows;
    }
}

void bb_piecewise_timestamps(const double *x, size_t rows, int64_t *timestamps, int64_t origin) {
    for (size_t i = 0; i < rows; ++i) {
        timestamps[i] = ((int64_t)x[i] + origin) * 1000;
    }
}

#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__))
#include <immintrin.h>
#define BB_AVX2 __attribute__((target("avx2")))
int bb_layout_avx2(void) { return !!__builtin_cpu_supports("avx2"); }

static BB_AVX2 size_t avx2_copy(const unsigned char *in, unsigned char *out, size_t bytes) {
    size_t i = 0;
    for (; bytes - i >= 32; i += 32)
        _mm256_storeu_si256((__m256i *)(out + i), _mm256_loadu_si256((const __m256i *)(in + i)));
    return i;
}

static BB_AVX2 size_t avx2_column(const unsigned char *in, unsigned char *out,
                                 size_t rows, size_t stride, size_t width) {
    size_t i = 0;
    if (stride > INT32_MAX / 7) return 0;
    if (width == 1 || width == 2) {
        int s = (int)stride;
        __m256i index = _mm256_setr_epi32(0, s, 2*s, 3*s, 4*s, 5*s, 6*s, 7*s);
        __m128i select = width == 1
            ? _mm_setr_epi8(0, 4, 8, 12, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1, -1)
            : _mm_setr_epi8(0, 1, 4, 5, 8, 9, 12, 13, -1, -1, -1, -1, -1, -1, -1, -1);
        /* Each gather lane reads four bytes. Leave enough rows for the last load. */
        size_t tail = (4 - width + stride - 1) / stride;
        for (; rows - i >= 8 + tail; i += 8) {
            __m256i words = _mm256_i32gather_epi32((const int *)(in + i * stride), index, 1);
            __m128i lo = _mm_shuffle_epi8(_mm256_castsi256_si128(words), select);
            __m128i hi = _mm_shuffle_epi8(_mm256_extracti128_si256(words, 1), select);
            if (width == 1)
                _mm_storel_epi64((__m128i *)(out + i), _mm_unpacklo_epi32(lo, hi));
            else
                _mm_storeu_si128((__m128i *)(out + i * 2), _mm_unpacklo_epi64(lo, hi));
        }
    } else if (width == 4) {
        int s = (int)stride;
        __m256i index = _mm256_setr_epi32(0, s, 2*s, 3*s, 4*s, 5*s, 6*s, 7*s);
        for (; rows - i >= 8; i += 8)
            _mm256_storeu_si256((__m256i *)(out + i * 4),
                               _mm256_i32gather_epi32((const int *)(in + i * stride), index, 1));
    } else if (width == 8) {
        int s = (int)stride;
        __m128i index = _mm_setr_epi32(0, s, 2*s, 3*s);
        for (; rows - i >= 4; i += 4)
            _mm256_storeu_si256((__m256i *)(out + i * 8),
                               _mm256_i32gather_epi64((const long long *)(in + i * stride), index, 1));
    }
    return i;
}
static BB_AVX2 size_t avx2_pair(const unsigned char *a, const unsigned char *b,
                               unsigned char *out, size_t rows, size_t stride, size_t width) {
    if (width != 1 && width != 2 && width != 4 && width != 8) return 0;
    size_t i = 0, block = 32 / width;
    for (; rows - i >= block; i += block) {
        __m256i x = _mm256_loadu_si256((const __m256i *)(a + i * width));
        __m256i y = _mm256_loadu_si256((const __m256i *)(b + i * width));
        __m256i lo, hi;
        switch (width) {
        case 1: lo = _mm256_unpacklo_epi8(x, y); hi = _mm256_unpackhi_epi8(x, y); break;
        case 2: lo = _mm256_unpacklo_epi16(x, y); hi = _mm256_unpackhi_epi16(x, y); break;
        case 4: lo = _mm256_unpacklo_epi32(x, y); hi = _mm256_unpackhi_epi32(x, y); break;
        default: lo = _mm256_unpacklo_epi64(x, y); hi = _mm256_unpackhi_epi64(x, y); break;
        }
        __m256i first = _mm256_permute2x128_si256(lo, hi, 0x20);
        __m256i second = _mm256_permute2x128_si256(lo, hi, 0x31);
        unsigned char *dest = out + i * stride;
        if (stride == 2 * width) {
            _mm256_storeu_si256((__m256i *)dest, first);
            _mm256_storeu_si256((__m256i *)(dest + 32), second);
        } else {
            unsigned char pairs[64];
            _mm256_storeu_si256((__m256i *)pairs, first);
            _mm256_storeu_si256((__m256i *)(pairs + 32), second);
            for (size_t j = 0; j < block; ++j)
                memcpy(dest + j * stride, pairs + j * 2 * width, 2 * width);
        }
    }
    return i;
}

#else
int bb_layout_avx2(void) { return 0; }
#endif

size_t bb_layout_copy(const unsigned char *in, unsigned char *out, size_t bytes, int simd) {
    size_t i = 0;
#ifdef BB_AVX2
    if (simd) i = avx2_copy(in, out, bytes);
#endif
    /* Keep the explicit scalar backend byte-wise without compiler vectorization. */
    for (size_t j = i; j < bytes; ++j)
        ((volatile unsigned char *)out)[j] = in[j];
    return i;
}

size_t bb_layout_column(const unsigned char *in, unsigned char *out, size_t rows,
                        size_t stride, size_t width, int simd) {
    size_t i = 0;
#ifdef BB_AVX2
    if (simd) i = avx2_column(in, out, rows, stride, width);
#endif
    for (size_t j = i; j < rows; ++j)
        memcpy(out + j * width, in + j * stride, width);
    return i * width;
}

void bb_layout_insert(const unsigned char *in, unsigned char *out, size_t rows, size_t stride, size_t width) {
    for (size_t j = 0; j < rows; ++j)
        memcpy(out + j * stride, in + j * width, width);
}

size_t bb_layout_pair(const unsigned char *a, const unsigned char *b, unsigned char *out,
                      size_t rows, size_t stride, size_t width, int simd) {
    size_t i = 0;
#ifdef BB_AVX2
    if (simd) i = avx2_pair(a, b, out, rows, stride, width);
#endif
    for (size_t j = i; j < rows; ++j) {
        memcpy(out + j * stride, a + j * width, width);
        memcpy(out + j * stride + width, b + j * width, width);
    }
    return i * 2 * width;
}
