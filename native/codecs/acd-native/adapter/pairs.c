#include "acd.h"
#include <string.h>

/* The Go 754 entry saturates out-of-range values before interleaving the low 32 bits. */
static float morton754_lane(float value) {
    uint32_t bits;
    if (value > 0x1p63f) bits = UINT32_MAX;
    else if (value < -0x1p63f) bits = 0;
    else return value;
    memcpy(&value, &bits, 4);
    return value;
}

void bb_acd_pack_pairs(int layout, unsigned bits, const unsigned char *from, size_t rows, uint64_t *to) {
    for (size_t i = 0; i < rows; ++i) {
        if (layout == 2) {
            uint32_t x, y;
            memcpy(&x, from + 8*i, 4);
            memcpy(&y, from + 8*i + 4, 4);
            to[i] = (bits == 64 ? 0 : (uint64_t)x << bits) | y;
            continue;
        }
        float x, y;
        memcpy(&x, from + 8*i, 4);
        memcpy(&y, from + 8*i + 4, 4);
        if (layout == 3) {
            x = morton754_lane(x);
            y = morton754_lane(y);
        }
        uint64_t word = layout == 0 ? acd_pack_pair(x, y) : acd_morton_pair(x, y);
        to[i] = layout != 0 && bits < 32 ? word & ((UINT64_C(1) << (2 * bits)) - 1) : word;
    }
}
void bb_acd_unpack_pairs(int layout, unsigned bits, const uint64_t *from, size_t rows, unsigned char *to) {
    for (size_t i = 0; i < rows; ++i) {
        if (layout == 2) {
            uint32_t x = bits == 64 ? 0 : (uint32_t)(from[i] >> bits);
            uint32_t y = (uint32_t)(from[i] & (UINT64_MAX >> (64 - bits)));
            memcpy(to + 8*i, &x, 4);
            memcpy(to + 8*i + 4, &y, 4);
            continue;
        }
        float x, y;
        if (layout == 0) {
            /* IEEEDecodeFloat restores only the exponent and mantissa. */
            acd_unpack_pair(from[i] & (UINT64_MAX >> 2), &x, &y);
        } else {
            uint64_t word = from[i];
            if (bits < 32) word &= (UINT64_C(1) << (2 * bits)) - 1;
            acd_unmorton_pair(word, &x, &y);
        }
        memcpy(to + 8*i, &x, 4);
        memcpy(to + 8*i + 4, &y, 4);
    }
}

static uint64_t shift_right_signed(uint64_t value, unsigned bits) {
    if (value >> 63) return bits == 64 ? UINT64_MAX : ~(~value >> bits);
    return bits == 64 ? 0 : value >> bits;
}

void bb_acd_pack_int_pairs(int morton, unsigned bits, const unsigned char *from,
                           size_t rows, uint64_t *to) {
    for (size_t i = 0; i < rows; ++i) {
        uint64_t x, y;
        memcpy(&x, from + 16*i, 8);
        memcpy(&y, from + 16*i + 8, 8);
        if (!morton) {
            to[i] = (bits == 64 ? 0 : x << bits) | y;
            continue;
        }
        uint64_t z = 0;
        for (unsigned j = 0; j < bits && j < 32; ++j) {
            z |= ((x >> j) & 1) << (2*j);
            z |= ((y >> j) & 1) << (2*j + 1);
        }
        to[i] = z;
    }
}

void bb_acd_unpack_int_pairs(int morton, unsigned bits, const uint64_t *from,
                             size_t rows, unsigned char *to) {
    for (size_t i = 0; i < rows; ++i) {
        uint64_t z = from[i], x = 0, y = 0;
        if (morton) {
            for (unsigned j = 0; j < bits && j < 32; ++j) {
                x |= ((z >> (2*j)) & 1) << j;
                y |= shift_right_signed(z & (UINT64_C(1) << (2*j + 1)), j + 1);
            }
        } else {
            x = shift_right_signed(z, bits);
            y = z & (UINT64_MAX >> (64 - bits));
        }
        memcpy(to + 16*i, &x, 8);
        memcpy(to + 16*i + 8, &y, 8);
    }
}
