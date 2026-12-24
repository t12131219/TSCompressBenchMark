#include <math.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include "sz.h"

#define EXPORT __attribute__((visibility("default")))

/* The upstream API uses process-wide compression and decompression state. */
static pthread_mutex_t state = PTHREAD_MUTEX_INITIALIZER;
static const size_t widths[] = {4, 8, 1, 1, 2, 2, 4, 4, 8, 8};

static size_t data_size(int type, size_t r3, size_t r2, size_t r1) {
    if (!r1 || (r3 && !r2))
        return 0;
    r2 = r2 ? r2 : 1;
    r3 = r3 ? r3 : 1;
    if (type < SZ_FLOAT || type > SZ_INT64 ||
        r1 > SIZE_MAX / r2 / r3 / widths[type])
        return 0;
    return r1 * r2 * r3 * widths[type];
}

static void collapse_unit_axes(size_t *r3, size_t *r2, size_t *r1) {
    size_t dims[] = {*r3, *r2, *r1};
    *r3 = *r2 = *r1 = 0;
    for (int i = 0; i < 3; ++i) {
        if (dims[i] > 1) {
            *r3 = *r2;
            *r2 = *r1;
            *r1 = dims[i];
        }
    }
    if (!*r1) *r1 = 1;
}

EXPORT int sz2_encode(const void *data, size_t size, int type, size_t r3, size_t r2, size_t r1,
                     int mode, double abs, double rel, double special,
                     void **out, size_t *used) {
    if (!data || !size || size != data_size(type, r3, r2, r1) || !out || !used ||
        !isfinite(abs) || !isfinite(rel) || !isfinite(special) ||
        ((mode == ABS || mode == ABS_AND_REL || mode == ABS_OR_REL) && abs <= 0) ||
        ((mode == REL || mode == ABS_AND_REL || mode == ABS_OR_REL) && rel <= 0) ||
        ((mode == PSNR || mode == PW_REL) && special <= 0) ||
        (mode == PW_REL ? type > SZ_DOUBLE : mode < ABS || mode > PSNR))
        return 1;
    *out = NULL;
    *used = 0;
    collapse_unit_axes(&r3, &r2, &r1);
    pthread_mutex_lock(&state);
    if (SZ_Init(NULL) == SZ_SCES) {
        if (mode == PSNR)
            confparams_cpr->psnr = special;
        *out = SZ_compress_args(type, (void *)data, used, mode, abs, rel, special,
                                0, 0, r3, r2, r1);
    }
    SZ_Finalize();
    pthread_mutex_unlock(&state);
    return !*out || !*used;
}

EXPORT int sz2_decode(const void *payload, size_t size, int type, size_t r3, size_t r2, size_t r1,
                     void **out, size_t *used) {
    size_t expected = data_size(type, r3, r2, r1);
    if (!payload || size < 4 || !expected || !out || !used)
        return 1;
    *out = NULL;
    *used = 0;
    if (type <= SZ_DOUBLE && expected / widths[type] <= MIN_NUM_OF_ELEMENTS) {
        /* SZ_compress_args stores short floating-point arrays verbatim. */
        if (size != expected || !(*out = malloc(expected)))
            return 1;
        memcpy(*out, payload, expected);
        *used = expected;
        return 0;
    }
    const unsigned char *bytes = payload;
    if (is_lossless_compressed_data((unsigned char *)bytes, size) == -1 &&
        (size < 4 + (type == SZ_DOUBLE ? MetaDataByteLength_double : MetaDataByteLength)
         || bytes[0] != SZ_VER_MAJOR || bytes[1] != SZ_VER_MINOR))
        return 1;
    collapse_unit_axes(&r3, &r2, &r1);
    pthread_mutex_lock(&state);
    if (SZ_Init(NULL) == SZ_SCES)
        *out = SZ_decompress(type, (unsigned char *)payload, size, 0, 0, r3, r2, r1);
    SZ_Finalize();
    pthread_mutex_unlock(&state);
    if (!*out)
        return 1;
    *used = expected;
    return 0;
}

EXPORT void sz2_free(void *ptr) { free(ptr); }
