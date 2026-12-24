#include "elf_adapter.h"
#include "selfstar.h"
#ifdef TSCB_INSTRUMENT
#include "elf_instrument.h"
#endif
#include <string.h>
#include <time.h>

static uint64_t clock_ns(clockid_t id) {
    struct timespec t;
    if (clock_gettime(id, &t) != 0) return 0;
    return (uint64_t)t.tv_sec * 1000000000ull + (uint64_t)t.tv_nsec;
}

static sf_status encode_incremental(sf_c *ctx, const unsigned char *input, size_t width,
                                    size_t count, uint8_t *out, size_t capacity, size_t *bits) {
    sf_status status = sf_c_begin(ctx, out, capacity);
    for (size_t i = 0; i < count && status == SF_OK; ++i)
        status = sf_c_add(ctx, input + i * width, 1);
    return status == SF_OK ? sf_c_finish(ctx, bits) : status;
}

static sf_status decode_incremental(sf_c *ctx, const uint8_t *wire, size_t bytes, size_t bits,
                                    unsigned char *output, size_t width, size_t count) {
    sf_status status = sf_c_read_begin(ctx, wire, bytes, bits, count);
    for (size_t i = 0; i < count && status == SF_OK; ++i) {
        int has_value;
        status = sf_c_next(ctx, output + i * width, &has_value);
        if (status == SF_OK && !has_value) return SF_CORRUPT;
    }
    if (status != SF_OK) return status;
    union { double f64; float f32; } unused;
    int has_value;
    status = sf_c_next(ctx, &unused, &has_value);
    return status == SF_OK && has_value ? SF_CORRUPT : status;
}

int bb_elf_encode(int mode, int dtype, int lifecycle, const void *input, size_t count, size_t block_values,
                  uint8_t *wire, size_t wire_capacity, size_t *wire_size,
                  size_t *bit_lengths, size_t bit_capacity, uint64_t *wall_ns, uint64_t *cpu_ns) {
    if (!input || !wire || !wire_size || !bit_lengths || !wall_ns || !cpu_ns || !block_values ||
        block_values > sf_block_values_max(mode, dtype) || mode < 0 || mode > 3 || (dtype != SF_F32 && dtype != SF_F64)) return 1;
    size_t blocks = count ? (count + block_values - 1) / block_values : 1;
    if (bit_capacity < blocks) return 1;
    sf_c *ctx = sf_c_create((sf_algorithm)mode, (sf_dtype)dtype);
    if (!ctx) return 2;
#ifdef TSCB_INSTRUMENT
    bb_elf_counters instrument = {0};
#endif
    size_t offset = 0;
    int rc = 0;
    uint64_t wall_start = clock_ns(CLOCK_MONOTONIC), cpu_start = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    for (size_t b = 0; b < blocks; ++b) {
        size_t start = b * block_values;
        size_t n = count - start < block_values ? count - start : block_values;
        size_t bits = 0, capacity = wire_capacity - offset;
        if (mode != SF_SELF_STAR && sf_c_reset(ctx) != SF_OK) { rc = 3; break; }
#ifdef TSCB_INSTRUMENT
        bb_elf_set_instrument(ctx, &instrument);
#endif
        size_t width = (size_t)(dtype / 8);
        const unsigned char *src = (const unsigned char *)input + start * width;
        sf_status status = lifecycle ? encode_incremental(ctx, src, width, n, wire + offset, capacity, &bits)
                                     : sf_c_encode(ctx, src, n, wire + offset, capacity, &bits);
        if (status != SF_OK || bits == 0) { rc = 4; break; }
        size_t bytes = (bits + 7) / 8;
        bit_lengths[b] = bits;
        offset += bytes;
    }
    uint64_t wall_end = clock_ns(CLOCK_MONOTONIC), cpu_end = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    sf_c_destroy(ctx);
    if (rc == 0) {
#ifdef TSCB_INSTRUMENT
        bb_elf_publish_instrument(instrument);
#endif
        *wire_size = offset;
        *wall_ns = wall_end - wall_start;
        *cpu_ns = cpu_end - cpu_start;
    }
    return rc;
}

int bb_elf_decode(int mode, int dtype, int lifecycle, const uint8_t *wire, size_t wire_size, size_t count,
                  size_t block_values, const size_t *bit_lengths, size_t bit_count,
                  void *output, size_t output_capacity, uint64_t *wall_ns, uint64_t *cpu_ns) {
    if (!wire || !bit_lengths || !output || !wall_ns || !cpu_ns || !block_values || block_values > sf_block_values_max(mode, dtype) ||
        mode < 0 || mode > 3 || (dtype != SF_F32 && dtype != SF_F64) || output_capacity < count) return 1;
    size_t blocks = count ? (count + block_values - 1) / block_values : 1;
    if (bit_count != blocks) return 1;
    sf_c *ctx = sf_c_create((sf_algorithm)mode, (sf_dtype)dtype);
    if (!ctx) return 2;
    size_t offset = 0;
    int rc = 0;
    uint64_t wall_start = clock_ns(CLOCK_MONOTONIC), cpu_start = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    for (size_t b = 0; b < blocks; ++b) {
        size_t start = b * block_values;
        size_t n = count - start < block_values ? count - start : block_values;
        size_t bits = bit_lengths[b], bytes = (bits + 7) / 8;
        if (!bits || bytes > wire_size - offset || (mode != SF_SELF_STAR && sf_c_reset(ctx) != SF_OK)) { rc = 3; break; }
        size_t width = (size_t)(dtype / 8);
        unsigned char *dst = (unsigned char *)output + start * width;
        sf_status status = lifecycle ? decode_incremental(ctx, wire + offset, bytes, bits, dst, width, n)
                                     : sf_c_decode(ctx, wire + offset, bytes, bits, dst, n);
        if (status != SF_OK) { rc = 3; break; }
        offset += bytes;
    }
    if (rc == 0 && offset != wire_size) rc = 4;
    uint64_t wall_end = clock_ns(CLOCK_MONOTONIC), cpu_end = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    sf_c_destroy(ctx);
    if (rc == 0) { *wall_ns = wall_end - wall_start; *cpu_ns = cpu_end - cpu_start; }
    return rc;
}

int bb_elf_transport_encode(int mode, const double *input, size_t count, size_t block,
                            uint8_t *wire, size_t capacity, size_t *used, uint16_t *lengths,
                            uint64_t *wall, uint64_t *cpu, uint64_t *first) {
    if (mode != SF_ELF && mode != SF_ELF_PLUS && mode != SF_SELF_STAR) return SF_INVALID;
    sf_c *state = sf_c_create((sf_algorithm)mode, SF_F64);
    if (!state) return SF_MEMORY;
    sf_status status = sf_c_transmit_reset(state);
#ifdef TSCB_INSTRUMENT
    bb_elf_counters instrument = {0};
    bb_elf_set_instrument(state, &instrument);
#endif
    size_t at = 0;
    uint64_t w0 = clock_ns(CLOCK_MONOTONIC), c0 = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    for (size_t i = 0; i < count && !status; ++i) {
        const int finish = (i + 1) % block == 0 || i + 1 == count;
        const size_t available = capacity - at;
        const size_t limit = available < 256 ? available : 256;
        size_t bytes = 0;
        status = sf_c_transmit(state, input + i, wire + at, limit, &bytes, finish);
        if (status) break;
        if (i == 0) *first = clock_ns(CLOCK_MONOTONIC) - w0;
        lengths[i] = (uint16_t)bytes;
        at += bytes;
    }
    *cpu = clock_ns(CLOCK_THREAD_CPUTIME_ID) - c0;
    *wall = clock_ns(CLOCK_MONOTONIC) - w0;
#ifdef TSCB_INSTRUMENT
    if (status == SF_OK) bb_elf_publish_instrument(instrument);
#endif
    *used = at;
    sf_c_destroy(state);
    return status;
}

int bb_elf_transport_decode(int mode, const uint8_t *wire, size_t size, size_t count,
                            size_t block, const uint16_t *lengths, double *output,
                            uint64_t *wall, uint64_t *cpu) {
    if (mode != SF_ELF && mode != SF_ELF_PLUS && mode != SF_SELF_STAR) return SF_INVALID;
    sf_c *state = sf_c_create((sf_algorithm)mode, SF_F64);
    if (!state) return SF_MEMORY;
    sf_status status = sf_c_transmit_reset(state);
    size_t at = 0;
    uint64_t w0 = clock_ns(CLOCK_MONOTONIC), c0 = clock_ns(CLOCK_THREAD_CPUTIME_ID);
    for (size_t i = 0; i < count && !status; ++i) {
        size_t bytes = lengths[i];
        if (bytes < 2 || bytes > size - at || wire[at] != 0) {
            status = SF_CORRUPT;
            break;
        }
        const int finish = (i + 1) % block == 0 || i + 1 == count;
        status = sf_c_transmit_decode(state, wire + at + 1, bytes - 1, output + i, finish);
        at += bytes;
    }
    *cpu = clock_ns(CLOCK_THREAD_CPUTIME_ID) - c0;
    *wall = clock_ns(CLOCK_MONOTONIC) - w0;
    sf_c_destroy(state);
    return status ? status : at == size ? SF_OK : SF_CORRUPT;
}
