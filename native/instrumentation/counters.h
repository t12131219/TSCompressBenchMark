#ifndef TSCB_COUNTERS_H
#define TSCB_COUNTERS_H

#ifdef TSCB_INSTRUMENT
#include <stddef.h>
#include <stdint.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#ifdef __cplusplus
#define BB_INSTRUMENT_TLS thread_local
#define BB_INSTRUMENT_EXPORT extern "C"
#else
#define BB_INSTRUMENT_TLS _Thread_local
#define BB_INSTRUMENT_EXPORT
#endif

/* Each encoder publishes its current counters in the existing field order.
 * Recording a completed encode adds its snapshot to the calling thread's totals. */
#define BB_INSTRUMENT_FIELD(name) "\"" #name "\":"

static inline int bb_instrument_json(char *buf, size_t cap, size_t *written,
                                     const char *fields, const uint64_t *values, size_t count,
                                     uint64_t records) {
    if (!written) return 1;
    size_t used = 0;
    int has_blocks = strstr(fields, "\"block_count\":") != NULL;
    for (size_t i = 0; i < count; ++i) {
        const char *end = strchr(fields, ':') + 1;
        int n = snprintf(buf && cap > used ? buf + used : NULL, buf && cap > used ? cap - used : 0,
                         "%.*s%" PRIu64, (int)(end - fields), fields, values[i]);
        if (n < 0) return 1;
        used += (size_t)n;
        fields = end;
    }
    if (!has_blocks) {
        int n = snprintf(buf && cap > used ? buf + used : NULL, buf && cap > used ? cap - used : 0,
                         ",\"block_count\":%" PRIu64, records);
        if (n < 0) return 1;
        used += (size_t)n;
    }
    if (buf && cap > used + 1) { buf[used] = '}'; buf[used + 1] = '\0'; }
    *written = used + 1;
    return !buf || cap <= *written;
}

#define BB_INSTRUMENT_COUNT_IMPL(_1,_2,_3,_4,_5,_6,_7,_8,_9,_10,_11,_12,_13,_14,_15,_16,N,...) N
#define BB_INSTRUMENT_COUNT(...) BB_INSTRUMENT_COUNT_IMPL(__VA_ARGS__,16,15,14,13,12,11,10,9,8,7,6,5,4,3,2,1,0)

#define BB_INSTRUMENT_GETTER(fields, ...) \
    static BB_INSTRUMENT_TLS uint64_t bb_instrument_totals[ \
        BB_INSTRUMENT_COUNT(__VA_ARGS__)]; \
    static BB_INSTRUMENT_TLS uint64_t bb_instrument_records; \
    BB_INSTRUMENT_EXPORT void tscb_reset_instrument(void) { \
        memset(&last_instrument, 0, sizeof(last_instrument)); \
        memset(bb_instrument_totals, 0, sizeof(bb_instrument_totals)); \
        bb_instrument_records = 0; \
    } \
    BB_INSTRUMENT_EXPORT void tscb_record_instrument(uint64_t blocks) { \
        const uint64_t current[] = {__VA_ARGS__}; \
        const char *key = (fields) + 1; \
        for (size_t i = 0; i < sizeof(current) / sizeof(current[0]); ++i) { \
            if (!strncmp(key, "\"mode", 5)) bb_instrument_totals[i] = current[i]; \
            else if (!strncmp(key, "\"alphabet_size\":", 16)) { \
                if (current[i] > bb_instrument_totals[i]) bb_instrument_totals[i] = current[i]; \
            } else bb_instrument_totals[i] += current[i]; \
            key = strchr(key, ':') + 2; \
        } \
        bb_instrument_records += blocks; \
    } \
    BB_INSTRUMENT_EXPORT int tscb_get_last_instrument(char *buf, size_t cap, size_t *written) { \
        const uint64_t current[] = {__VA_ARGS__}; \
        return bb_instrument_json(buf, cap, written, fields, \
                                 bb_instrument_records ? bb_instrument_totals : current, \
                                 sizeof(current) / sizeof(current[0]), bb_instrument_records); \
    }

typedef struct {
    uint64_t total_values, leading_zeros_sum, trailing_zeros_sum, xor_zero_count;
} bb_xor_counters;

/* Zero XORs have their own count. The sums include only nonzero XORs. */
static inline void bb_instrument_xor(bb_xor_counters *c, uint64_t x, unsigned width) {
    if (x) {
        c->leading_zeros_sum += __builtin_clzll(x) - (64 - width);
        c->trailing_zeros_sum += __builtin_ctzll(x);
    } else {
        ++c->xor_zero_count;
    }
}
#endif
#endif
